"""Opt-in SEC HTML transfer diagnostics. Discard originals without importing them."""

import argparse
import json
import os
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from time import monotonic

from redis import Redis
from redis.exceptions import RedisError

from investment_research.infrastructure.sec import SecAdmissionError, SecHttpClient, open_sec_redis
from investment_research.infrastructure.sec_download import SecOriginalDownloader
from investment_research.infrastructure.sec_issuer_cache import RedisIssuerCache
from investment_research.modules.sec import (
    SecAccessError,
    SecHttpError,
    SecMetadataReader,
    SecRateLimitedError,
)
from investment_research.modules.sec.contracts import SecResolvedDocument
from investment_research.modules.sec.downloads import SecTransferBudget
from investment_research.settings import load_scheduler_settings, load_sec_client_settings
from investment_research.settings_models import SecClientSettings

MAX_BYTES = 20 * 1024 * 1024
MAX_INDEXES = 3


@dataclass(frozen=True)
class Case:
    name: str
    cik: str
    form: str
    kind: str
    preferred: str | None = None


CASES = (
    Case("NVDA-10-Q", "0001045810", "10-Q", "10-Q"),
    Case("NBIS-6-K-EX-99.2", "0001513845", "6-K", "EX-99.2", "0001104659-26-126238"),
)


class FreshMetadata(SecHttpClient):
    def __init__(self, settings: SecClientSettings, redis: Redis) -> None:
        super().__init__(settings, redis=redis)
        # Keep shared Redis admission, bypass both reads and writes of issuer metadata.
        self._issuers = RedisIssuerCache(None)


def select(reader: SecMetadataReader, case: Case) -> SecResolvedDocument | None:
    recent = reader.submissions(case.cik).recent
    candidates = sorted(
        (f for f in recent if f.form == case.form and f.is_selectable),
        key=lambda f: (f.accession_number == case.preferred, f.filing_date, f.accession_number),
        reverse=True,
    )
    for filing in candidates[:MAX_INDEXES]:
        matches = [
            doc
            for doc in reader.filing_documents(filing)
            if doc.document_type == case.kind
            and doc.is_selectable
            and doc.filename.lower().endswith((".htm", ".html"))
        ]
        if len(matches) == 1:
            return SecResolvedDocument(filing=filing, document=matches[0])
        reason = "ambiguous_target" if matches else "no_matching_html"
        print(json.dumps({"case": case.name, "skipped": filing.accession_number, "reason": reason}))
    return None


def run(settings: SecClientSettings, redis: Redis, *, inspect_size: bool = False) -> int:
    settings = settings.model_copy(update={"max_retries": 0})
    metadata = FreshMetadata(settings, redis)
    downloader = SecOriginalDownloader(settings, redis=redis)
    failed = False
    for case in CASES:
        start = monotonic()
        budget = SecTransferBudget(
            reserved_bytes=MAX_BYTES, upload_limit=MAX_BYTES, parser_limit=MAX_BYTES
        )
        report: dict[str, object] = {"case": case.name, "stage": "metadata", "status": "failed"}
        try:
            with metadata.operation() as reader:
                candidate = case
                if inspect_size and case.name == "NVDA-10-Q":
                    candidate = replace(case, preferred="0001045810-26-000101")
                target = select(reader, candidate)
            if target is None:
                report.update(status="pending", reason="no_verified_candidate")
                failed = True
                continue
            report.update(
                stage="transfer",
                accession=target.filing.accession_number,
                sequence=target.document.sequence,
                index_bytes=target.document.size_bytes,
            )
            status = "ok"
            if inspect_size:
                metrics, evidence = downloader.diagnose_html_size(
                    target, budget=budget, execution_deadline=start + 40
                )
                expected = target.document.size_bytes
                assert expected is not None
                delta = metrics.size_bytes - expected
                unique = evidence.script_markers == 1 and evidence.suffix_script_bytes > 0
                adjusted = metrics.size_bytes - evidence.suffix_script_bytes if unique else None
                report.update(
                    **asdict(evidence),
                    delta_bytes=delta,
                    adjusted_bytes=adjusted,
                    adjusted_size_matches=adjusted == expected,
                )
                if adjusted == expected:
                    status = "explained"
                elif delta or evidence.script_markers:
                    status = "unexplained"
                    failed = True
            else:
                metrics = downloader.diagnose_html(
                    target, budget=budget, execution_deadline=start + 40
                )
            report.update(
                status=status,
                http_status=metrics.status,
                media_type=metrics.media_type,
                body_bytes=metrics.size_bytes,
                transfer_ms=round(metrics.elapsed_seconds * 1000, 3),
            )
        except (SecAccessError, RedisError, OSError) as exc:
            failed = True
            report["reason"] = type(exc).__name__
            if isinstance(exc, SecHttpError):
                report["http_status"] = exc.status
            if isinstance(exc, (SecAdmissionError, SecRateLimitedError, RedisError, OSError)) or (
                isinstance(exc, SecHttpError) and exc.status in (403, 429)
            ):
                report["status"] = "stopped"
                return 2
        finally:
            report.update(
                charged_bytes=budget.charged_bytes,
                elapsed_ms=round((monotonic() - start) * 1000, 3),
            )
            print(json.dumps(report), flush=True)
    return int(failed)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument(
        "--inspect-size", action="store_true", help="Measure the HTML suffix and index size delta"
    )
    args = parser.parse_args(argv)
    if os.environ.get("CI"):
        parser.error("Live SEC diagnostics are disabled in CI")
    try:
        settings = load_sec_client_settings(env_file=None)
        with open_sec_redis(load_scheduler_settings()) as redis:
            return run(settings, redis, inspect_size=args.inspect_size)
    except OSError, ValueError, RuntimeError, RedisError:
        print("SEC transfer diagnostics unavailable. Check contact and Redis.")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
