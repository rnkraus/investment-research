"""Private binary pipe for the fixed, bounded SEC sample. No archive access."""

import json
import os
import signal
import sys
from http.client import HTTPResponse
from time import monotonic

from investment_research.infrastructure.sec import SecAdmissionError, SecHttpClient, open_sec_redis
from investment_research.infrastructure.sec_download import SecOriginalDownloader, _SuffixProbe
from investment_research.infrastructure.sec_issuer_cache import RedisIssuerCache
from investment_research.modules.sec import (
    SecAccessError,
    SecHttpError,
    SecMetadataReader,
    SecRateLimitedError,
)
from investment_research.modules.sec.contracts import SecResolvedDocument, normalize_cik
from investment_research.modules.sec.downloads import SecTransferBudget
from investment_research.modules.sec.filing_index import original_path
from investment_research.modules.sec.html_transfer import MAX_HTML
from investment_research.settings import load_scheduler_settings, load_sec_client_settings

# One recent submissions request and at most two indexes per form. No history.
SAMPLE = {
    "NVDA": (1045810, ("10-Q", "10-K", "8-K")),
    "NBIS": (1513845, ("6-K",)),
    "IREN": (1878848, ("10-Q", "8-K")),
    "AAPL": (320193, ("10-K", "10-Q")),
    "MSFT": (789019, ("10-Q", "8-K")),
    "TSLA": (1318605, ("10-Q", "8-K")),
    "AMD": (2488, ("10-Q", "8-K")),
    "ASML": (937966, ("20-F", "6-K")),
    "TSM": (1046179, ("20-F", "6-K")),
    "GOOGL": (1652044, ("10-K", "10-Q")),
    "AMZN": (1018724, ("10-K", "10-Q")),
    "BA": (12927, ("10-K", "10-Q")),
    "ES": (72741, ("10-K", "10-Q")),
}
PINNED = {
    ("NBIS", "6-K"): "0001104659-26-126238",
    ("IREN", "8-K"): "0001878848-26-000014",
    ("NVDA", "10-Q"): "0001045810-26-000101",
}
MAX_FILES = 25
EXPANDED_FILES = 50
# One document per accession, independent of the original calibration sample.
EXPANDED = {
    ticker: (cik, ("10-Q", "8-K", "10-K"))
    for ticker, cik in {
        "META": 1326801,
        "NFLX": 1065280,
        "INTC": 50863,
        "QCOM": 804328,
        "MU": 723125,
        "ORCL": 1341439,
        "CRM": 1108524,
        "ADBE": 796343,
        "CSCO": 858877,
        "IBM": 51143,
        "TXN": 97476,
        "AVGO": 1730168,
        "WMT": 104169,
        "HD": 354950,
        "DIS": 1744489,
        "KO": 21344,
        "PEP": 77476,
        "NKE": 320187,
        "MCD": 63908,
        "PG": 80424,
        "COST": 909832,
        "CAT": 18230,
        "GE": 40545,
        "F": 37996,
        "GM": 1467858,
        "PFE": 78003,
        "JNJ": 200406,
        "CVX": 93410,
        "XOM": 34088,
        "JPM": 19617,
    }.items()
}


HOLDOUT = ("MCD", "PG", "COST", "CAT", "GE", "F", "GM", "PFE", "JNJ", "CVX")
HOLDOUT_FILES = 20


def choose(
    reader: SecMetadataReader, ticker: str, *, expanded: bool = False, holdout: bool = False
) -> tuple[list[SecResolvedDocument], int]:
    number, forms = (EXPANDED if expanded else SAMPLE)[ticker]
    if holdout:
        if not expanded or ticker not in HOLDOUT:
            raise ValueError("Invalid holdout issuer")
        forms = ("10-Q", "8-K")
    recent = reader.submissions(normalize_cik(number)).recent
    chosen = []
    oversized = 0
    for form in forms:
        preferred = PINNED.get((ticker, form))
        filings = sorted(
            (f for f in recent if f.form == form and f.is_selectable),
            key=lambda f: (f.accession_number == preferred, f.filing_date, f.accession_number),
            reverse=True,
        )
        cover = None
        for filing in filings[:2]:
            try:
                documents = reader.filing_documents(filing)
            except SecAccessError as error:
                if type(error) is not SecAccessError:
                    raise
                continue
            eligible = []
            for doc in documents:
                if (
                    not doc.is_selectable
                    or not doc.filename.lower().endswith((".htm", ".html"))
                    or not doc.size_bytes
                ):
                    continue
                if not doc.is_primary and (
                    form not in {"6-K", "8-K"} or doc.document_type not in {"EX-99.1", "EX-99.2"}
                ):
                    continue
                if doc.size_bytes > MAX_HTML:
                    oversized += 1
                else:
                    eligible.append(SecResolvedDocument(filing=filing, document=doc))
            if (
                holdout
                and form == "8-K"
                and eligible
                and all(d.document.is_primary for d in eligible)
            ):
                cover = cover or eligible[0]
                continue
            if eligible:
                # Prefer releases over the short cover, and retain distinct form types.
                chosen.extend(
                    sorted(eligible, key=lambda d: (d.document.is_primary, d.document.sequence))[
                        : 1 if expanded else 2
                    ]
                )
                break
        else:
            if cover:
                chosen.append(cover)
    return chosen, oversized


def send(data: dict[str, object], body: bytes = b"") -> None:
    header = json.dumps({**data, "length": len(body)}, separators=(",", ":")).encode()
    sys.stdout.buffer.write(header + b"\n" + body)
    sys.stdout.buffer.flush()


LARGE_LIMIT = 25 * 1024 * 1024
ANNUALS = {
    "C": (831001, "0000831001-26-000011", 16150764),
    "MET": (1099219, "0001099219-26-000013", 13958657),
    "ASML": (937966, "0001628280-26-011378", 24864615),
    "MSFT": (789019, "0001193125-26-323660", 8585501),
}


class _AnnualBuffer(_SuffixProbe):
    def reset(self, response: HTTPResponse) -> None:
        if response.headers.get_content_charset() not in (None, "utf-8"):
            raise ValueError("charset")
        self.body = bytearray()

    def observe(self, block: bytes) -> None:
        self.body.extend(block)


def annuals(client: SecHttpClient, download: SecOriginalDownloader) -> None:
    for ticker, (number, accession, size) in ANNUALS.items():
        with client.operation() as reader:
            (filing,) = [
                f
                for f in reader.submissions(normalize_cik(number)).recent
                if f.accession_number == accession
                and f.form in {"10-K", "20-F"}
                and f.is_selectable
            ]
            (doc,) = [
                d
                for d in reader.filing_documents(filing)
                if d.is_primary
                and d.sequence == 1
                and d.filename == filing.primary_document
                and d.size_bytes == size
                and d.is_selectable
                and d.filename.lower().endswith((".htm", ".html"))
            ]
        target = SecResolvedDocument(filing=filing, document=doc)
        budget = SecTransferBudget(
            reserved_bytes=LARGE_LIMIT, upload_limit=LARGE_LIMIT, parser_limit=LARGE_LIMIT
        )
        sink = _AnnualBuffer()
        received, _ = download._transfer(
            original_path(target), None, budget, monotonic() + 30, None, sink
        )
        if received != len(sink.body) or received != budget.charged_bytes:
            raise ValueError("transfer")
        send({"ticker": ticker}, bytes(sink.body))


def main() -> None:
    if os.environ.get("CI") or sys.stdout.isatty() or sys.stdin.isatty():
        raise SystemExit(2)
    signal.alarm(300)
    command = sys.stdin.buffer.readline(40)
    holdout = command == b"collect-sec-holdout-v2\n"
    expanded = holdout or command == b"collect-sec-expanded-v1\n"
    large = command == b"collect-sec-annual-v1\n"
    if not large and not expanded and command != b"collect-sec-corpus-v1\n":
        raise SystemExit(2)
    settings = load_sec_client_settings(env_file=None).model_copy(update={"max_retries": 0})
    with open_sec_redis(load_scheduler_settings()) as redis:
        client = SecHttpClient(settings, redis=redis)
        client._issuers = RedisIssuerCache(None)
        download = SecOriginalDownloader(settings, redis=redis)
        if large:
            annuals(client, download)
            return
        seen: set[tuple[str, str]] = set()
        limit = HOLDOUT_FILES if holdout else EXPANDED_FILES if expanded else MAX_FILES
        for ticker in HOLDOUT if holdout else EXPANDED if expanded else SAMPLE:
            with client.operation() as reader:
                selected, oversized = choose(reader, ticker, expanded=expanded, holdout=holdout)
            send({"ticker": ticker, "oversized": oversized})
            for target in selected:
                key = target.filing.accession_number, target.document.filename
                if key in seen or (expanded and any(old[0] == key[0] for old in seen)):
                    continue
                seen.add(key)
                budget = SecTransferBudget(
                    reserved_bytes=MAX_HTML, upload_limit=MAX_HTML, parser_limit=MAX_HTML
                )
                try:
                    body = download.stage_html(
                        target, budget=budget, execution_deadline=monotonic() + 30
                    )
                except SecAdmissionError, SecRateLimitedError, SecHttpError:
                    raise
                except SecAccessError as error:
                    send({"ticker": ticker, "failure": type(error).__name__})
                else:
                    send({"ticker": ticker, "target": target.model_dump(mode="json")}, body)
                if len(seen) >= limit:
                    return


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        send({"stop": type(exc).__name__})
        sys.exit(1)
