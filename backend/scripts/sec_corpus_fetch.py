"""Private binary pipe for the fixed, bounded SEC sample. No archive access."""

import json
import os
import signal
import sys
from time import monotonic

from investment_research.infrastructure.sec import SecAdmissionError, SecHttpClient, open_sec_redis
from investment_research.infrastructure.sec_download import SecOriginalDownloader
from investment_research.infrastructure.sec_issuer_cache import RedisIssuerCache
from investment_research.modules.sec import (
    SecAccessError,
    SecHttpError,
    SecMetadataReader,
    SecRateLimitedError,
)
from investment_research.modules.sec.contracts import SecResolvedDocument, normalize_cik
from investment_research.modules.sec.downloads import SecTransferBudget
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


def choose(reader: SecMetadataReader, ticker: str) -> tuple[list[SecResolvedDocument], int]:
    number, forms = SAMPLE[ticker]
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
            if eligible:
                # Prefer releases over the short cover, and retain distinct form types.
                chosen.extend(
                    sorted(eligible, key=lambda d: (d.document.is_primary, d.document.sequence))[:2]
                )
                break
    return chosen, oversized


def send(data: dict[str, object], body: bytes = b"") -> None:
    header = json.dumps({**data, "length": len(body)}, separators=(",", ":")).encode()
    sys.stdout.buffer.write(header + b"\n" + body)
    sys.stdout.buffer.flush()


def main() -> None:
    if os.environ.get("CI") or sys.stdout.isatty() or sys.stdin.isatty():
        raise SystemExit(2)
    signal.alarm(300)
    if sys.stdin.buffer.readline(40) != b"collect-sec-corpus-v1\n":
        raise SystemExit(2)
    settings = load_sec_client_settings(env_file=None).model_copy(update={"max_retries": 0})
    with open_sec_redis(load_scheduler_settings()) as redis:
        client = SecHttpClient(settings, redis=redis)
        client._issuers = RedisIssuerCache(None)
        download = SecOriginalDownloader(settings, redis=redis)
        seen: set[tuple[str, str]] = set()
        for ticker in SAMPLE:
            with client.operation() as reader:
                selected, oversized = choose(reader, ticker)
            send({"ticker": ticker, "oversized": oversized})
            for target in selected:
                key = target.filing.accession_number, target.document.filename
                if key in seen:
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
                if len(seen) >= MAX_FILES:
                    return


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        send({"stop": type(exc).__name__})
        sys.exit(1)
