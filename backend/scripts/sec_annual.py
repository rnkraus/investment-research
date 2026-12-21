"""One opt-in annual size census. Never persist provider bodies or accept URLs."""

import argparse
import json
import os
import signal
from datetime import UTC, datetime

from redis.exceptions import RedisError

from investment_research.infrastructure.sec import open_sec_redis
from investment_research.modules.sec import SecAccessError, SecMetadataReader
from investment_research.modules.sec.contracts import (
    SecFiling,
    SecFilingDocument,
    SecResolvedDocument,
    normalize_cik,
)
from investment_research.modules.sec.filing_index import (
    _IndexParser,
    filing_index_path,
    parse_filing_index,
)
from investment_research.settings import load_scheduler_settings, load_sec_client_settings
from scripts.verify_sec_transfer import FreshMetadata

# Public issuer identities. The group order also defines deterministic selection.
GROUPS = (
    {"JPM": 19617, "BAC": 70858, "C": 831001, "GS": 886982},
    {"BRK": 1067983, "MET": 1099219, "AIG": 5272},
    {"ASML": 937966, "TSM": 1046179, "SHEL": 1306965},
    {
        "NVDA": 1045810,
        "AAPL": 320193,
        "MSFT": 789019,
        "GOOGL": 1652044,
        "XOM": 34088,
        "CVX": 93410,
        "CAT": 18230,
        "BA": 12927,
        "WMT": 104169,
        "AMZN": 1018724,
    },
)


class _PrimaryIndex(_IndexParser):
    """Measure one primary in isolation. Never use this projection to authorize a download."""

    def _document(self, row: list[str]) -> None:
        if (
            row[3] == self.filing.form
            or row[2].removesuffix(" iXBRL") == self.filing.primary_document
        ):
            super()._document(row)
        elif row[0] == "1":
            raise ValueError("unexpected first document")


class SizeReader(FreshMetadata):
    def filing_documents(self, filing: SecFiling) -> tuple[SecFilingDocument, ...]:
        def fetch(deadline: float) -> tuple[SecFilingDocument, ...]:
            body = self._attempt("www.sec.gov", filing_index_path(filing), deadline, "text/html")
            try:
                return parse_filing_index(filing, body)
            except SecAccessError as error:
                if type(error) is not SecAccessError:
                    raise
                print(
                    json.dumps(
                        {
                            "accession": filing.accession_number,
                            "scope": "primary_only",
                            "reason": str(error)
                            if str(error)
                            in {
                                "Invalid SEC filing index",
                                "SEC document link does not match filing",
                                "Ambiguous SEC document identity",
                                "Missing SEC document link",
                            }
                            else "index_validation",
                        }
                    )
                )
            parser = _PrimaryIndex(filing)
            parser.feed(body.decode())
            parser.close()
            if (
                not parser.complete
                or parser.archive_cik != filing.cik
                or set(parser.documents) != {1}
            ):
                raise ValueError("unverified primary")
            return (parser.documents[1],)

        return self._retry(fetch)


def latest(reader: SecMetadataReader, cik: str, cutoff: datetime) -> SecResolvedDocument:
    issuer = reader.submissions(cik)
    best: SecFiling | None = None

    def consider(rows: tuple[SecFiling, ...]) -> None:
        nonlocal best
        for row in rows:
            if row.form not in ("10-K", "20-F"):
                continue
            stamp = row.acceptance_datetime
            if stamp is None:
                raise ValueError("missing timestamp")
            if stamp <= cutoff and (
                best is None
                or best.acceptance_datetime is None
                or (stamp, row.accession_number) > (best.acceptance_datetime, best.accession_number)
            ):
                best = row

    consider(issuer.recent)
    for file in sorted(issuer.history_files, key=lambda f: f.filing_to, reverse=True):
        if best and file.filing_to < best.filing_date:
            break
        consider(reader.historical_submissions(file).filings)
    if not best or not best.primary_document:
        raise ValueError("no annual primary")
    (doc,) = [
        d
        for d in reader.filing_documents(best)
        if d.document_type == best.form and d.filename == best.primary_document and d.size_bytes
    ]
    return SecResolvedDocument(filing=best, document=doc)


def winners(rows: dict[str, SecResolvedDocument]) -> list[str]:
    if set(rows) != set().union(*GROUPS):
        raise ValueError("incomplete sample")
    return [
        min(
            (
                symbol
                for symbol in group
                if rows[symbol].document.filename.lower().endswith((".htm", ".html"))
            ),
            key=lambda symbol: (
                -(rows[symbol].document.size_bytes or 0),
                rows[symbol].filing.accession_number,
            ),
        )
        for group in GROUPS
    ]


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--live", action="store_true", required=True)
    symbols = [s for group in GROUPS for s in group]
    parser.add_argument("--only", choices=symbols, nargs="+")
    parser.add_argument("--cutoff", type=datetime.fromisoformat)
    args = parser.parse_args()
    if os.environ.get("CI") or bool(args.only) != bool(args.cutoff):
        return 2
    signal.alarm(180)
    cutoff = args.cutoff or datetime.now(UTC)
    if cutoff.tzinfo is None or cutoff > datetime.now(UTC):
        return 2
    remaining = args.only or symbols
    print(json.dumps({"cutoff": cutoff.isoformat()}), flush=True)
    rows: dict[str, SecResolvedDocument] = {}
    try:
        settings = load_sec_client_settings(env_file=None).model_copy(update={"max_retries": 0})
        with open_sec_redis(load_scheduler_settings()) as redis:
            client = SizeReader(settings, redis)
            for group in GROUPS:
                for symbol, number in group.items():
                    if symbol not in remaining:
                        continue
                    try:
                        with client.operation() as reader:
                            item = latest(reader, normalize_cik(number), cutoff)
                    except (SecAccessError, ValueError) as problem:
                        if (
                            isinstance(problem, SecAccessError)
                            and type(problem) is not SecAccessError
                        ):
                            raise
                        print(
                            json.dumps({"symbol": symbol, "failed": type(problem).__name__}),
                            flush=True,
                        )
                        continue
                    rows[symbol] = item
                    f, d = item.filing, item.document
                    print(
                        json.dumps(
                            dict(
                                symbol=symbol,
                                cik=f.cik,
                                form=f.form,
                                accepted=str(f.acceptance_datetime),
                                accession=f.accession_number,
                                sequence=d.sequence,
                                filename=d.filename,
                                size=d.size_bytes,
                            )
                        ),
                        flush=True,
                    )
        if len(rows) != len(remaining):
            return 1
        if not args.only:
            print(json.dumps({"selected": winners(rows)}))
        return 0
    except (SecAccessError, RedisError, OSError, ValueError, RuntimeError) as error:
        print(json.dumps({"completed": len(rows), "failure": type(error).__name__}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
