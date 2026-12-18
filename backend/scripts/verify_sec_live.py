"""Opt-in EDGAR metadata diagnostics. Only the CLI can enable external traffic."""

import argparse
import json
import os
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from time import monotonic
from uuid import uuid4

from redis import Redis
from redis.exceptions import RedisError

from investment_research.infrastructure.sec import SecAdmissionError, SecHttpClient, open_sec_redis
from investment_research.infrastructure.sec_cache import SecMetadataCache
from investment_research.infrastructure.sec_codec import encode_metadata
from investment_research.infrastructure.sec_issuer_cache import RedisIssuerCache
from investment_research.modules.sec import SecAccessError, SecHttpError, SecRateLimitedError
from investment_research.modules.sec.contracts import (
    SecFiling,
    SecFilingDocument,
    SecHistoryBatch,
    SecHistoryFile,
    SecIssuerSubmissions,
)
from investment_research.modules.sec.directory import group_listings, parse_company_directory
from investment_research.modules.sec.filing_index import parse_filing_index
from investment_research.settings import load_scheduler_settings, load_sec_client_settings
from investment_research.settings_models import SecClientSettings

MAX_REQUESTS = 30
MAX_SECONDS = 180
ISSUERS = {
    "NVDA": "0001045810",
    "NBIS": "0001513845",
    "IREN": "0001878848",
    "ASML": "0000937966",
    "JPM": "0000019617",
    "ES": "0000072741",
}
# Independent public index controls keep the HTML check useful if submissions fail.
CONTROLS = {
    "NBIS": SecFiling(
        cik=ISSUERS["NBIS"],
        accession_number="0001104659-26-126238",
        filing_date=date(2026, 11, 12),
        form="6-K",
        primary_document="nbis-20261112x6k.htm",
    ),
    "ASML": SecFiling(
        cik=ISSUERS["ASML"],
        accession_number="0001628280-26-011377",
        filing_date=date(2026, 2, 25),
        form="6-K",
        primary_document="form6-kannualreportbasedon.htm",
    ),
    "ES": SecFiling(
        cik=ISSUERS["ES"],
        accession_number="0000072741-16-000063",
        filing_date=date(2016, 2, 26),
        form="10-K",
        primary_document="f2015form10k.htm",
    ),
}


class StopProbeError(Exception):
    """Stop the complete run without exposing configuration or response bodies."""


@dataclass(frozen=True, kw_only=True)
class ProbeCache(SecMetadataCache):
    run_id: str

    @property
    def key(self) -> str:
        return f"sec-probe:{self.run_id}:{super().key}"


@dataclass
class Measurement:
    case: str
    status: str = "ok"
    requests: int = 0
    http_ms: float = 0
    wait_ms: float = 0
    parse_ms: float | None = None
    cold_ms: float = 0
    body_bytes: int = 0
    cache_bytes: int | None = None
    warm_ms: float | None = None
    cache: str = "not_applicable"
    items: int | None = None
    detail: str = ""


def elapsed(start: float) -> float:
    return round((monotonic() - start) * 1000, 3)


class Probe(SecHttpClient):
    def __init__(self, settings: SecClientSettings, redis: Redis, output: Path) -> None:
        super().__init__(settings, redis=redis)
        self.broker = redis
        self.run_id = uuid4().hex
        self.output = output / self.run_id
        self.output.mkdir(mode=0o700, parents=True)
        self.deadline = monotonic() + MAX_SECONDS
        self.requests = 0
        self._issuers = RedisIssuerCache(redis, f"sec-probe:{self.run_id}:issuer")
        self.keys = set(self._issuers.keys)
        self.current: Measurement
        self.slot: ProbeCache | None = None
        self.results: list[Measurement] = []
        self.index_body = b""

    def _cache(self) -> ProbeCache:
        self.slot = ProbeCache(self.broker, run_id=self.run_id)
        self.keys.add(self.slot.key)
        return self.slot

    def _wait(self, delay: float) -> None:
        start = monotonic()
        if start + delay >= self.deadline:
            raise StopProbeError("run budget exhausted")
        super()._wait(delay)
        self.current.wait_ms += elapsed(start)

    def _attempt(self, host: str, path: str, deadline: float, accept: str) -> bytes:
        if self.requests >= MAX_REQUESTS or monotonic() >= self.deadline:
            raise StopProbeError("run budget exhausted")
        return super()._attempt(host, path, min(deadline, self.deadline), accept)

    def _request(self, host: str, path: str, deadline: float, accept: str) -> bytes:
        self.requests += 1
        self.current.requests += 1
        start = monotonic()
        try:
            body = super()._request(host, path, deadline, accept)
        finally:
            self.current.http_ms += elapsed(start)
        self.current.body_bytes = len(body)
        if self._settings.contact_email.encode() in body:
            raise StopProbeError("contact reflected in response")
        if accept == "text/html":
            self.index_body = body
        # Store bounded 200 responses as inert files, including schema failures.
        (self.output / f"{self.current.case}.bin").write_bytes(body)
        return body

    def _measure[T](self, name: str, fetch: Callable[[], T], parse: Callable[[T], int]) -> None:
        result = self.current = Measurement(name)
        self.slot = None
        start = monotonic()
        try:
            raw = fetch()
            result.cold_ms = elapsed(start)
            parse_start = monotonic()
            result.items = parse(raw)
            result.parse_ms = elapsed(parse_start)
            self._warm(raw)
        except (SecAdmissionError, SecRateLimitedError, StopProbeError, RedisError, OSError) as exc:
            result.status = "stopped"
            result.detail = str(exc) if isinstance(exc, StopProbeError) else type(exc).__name__
            raise StopProbeError(result.detail) from None
        except SecHttpError as exc:
            result.detail = f"HTTP {exc.status}"
            if exc.status in (403, 429):
                result.status = "stopped"
                raise StopProbeError(result.detail) from None
            result.status = "failed"
        except SecAccessError as exc:
            result.status = "failed"
            result.detail = str(exc)
        finally:
            if not result.cold_ms:
                result.cold_ms = elapsed(start)
            self.results.append(result)
            print(json.dumps(asdict(result)), flush=True)

    def _warm(self, value: object) -> None:
        start = monotonic()
        size: object
        if isinstance(value, SecIssuerSubmissions | SecHistoryBatch):
            if isinstance(value, SecIssuerSubmissions):
                _, cached = self._issuers.read(value.cik)
            else:
                _, cached = self._issuers.read(value.file.cik, value.file, self.generation)
            hit = cached == value
            self.current.warm_ms = elapsed(start)
            size = len(encode_metadata(cached)) if cached else 0
        elif self.slot:
            hit = self.slot.read() is not None
            self.current.warm_ms = elapsed(start)
            size = self.broker.strlen(self.slot.key)
        else:
            return
        if not isinstance(size, int):
            raise StopProbeError("cache inspection failed")
        self.current.cache_bytes = size
        self.current.cache = "hit" if hit else "miss"
        if not hit:
            self.current.status = "warning"

    def _issuer(self, symbol: str, cik: str) -> None:
        rows: list[SecFiling] = []
        files: list[SecHistoryFile] = []

        def parse(data: SecIssuerSubmissions) -> int:
            self.generation = data.generation
            rows.extend(data.recent)
            files.extend(data.history_files)
            self.current.detail = f"history_files={len(files)}"
            return len(rows)

        self._measure(symbol + "-recent", lambda: self.submissions(cik), parse)
        for file in files[: 2 if symbol == "JPM" else 1]:
            self._history(symbol, file)

        if symbol == "JPM" and len(files) < 2:
            self.results.append(
                Measurement("JPM-history", status="failed", detail="expected two history files")
            )
        if symbol in CONTROLS:
            self._index(symbol, CONTROLS[symbol])
        if symbol == "ES":
            # Same joint 10-K under Connecticut Light & Power's CIK.
            self._index(
                "CLP", SecFiling.model_validate({**CONTROLS["ES"].model_dump(), "cik": "23426"})
            )
        for form in {"NVDA": ("10-Q", "10-K", "8-K"), "IREN": ("10-Q",), "ASML": ("20-F",)}.get(
            symbol, ()
        ):
            filing = next((item for item in rows if item.form == form), None)
            if filing:
                self._index(symbol, filing)
            else:
                self.results.append(
                    Measurement(symbol + "-" + form, status="failed", detail="missing recent form")
                )

    def _history(self, symbol: str, file: SecHistoryFile) -> None:
        self._measure(
            f"{symbol}-history-{file.number}",
            lambda: self.historical_submissions(file, generation=self.generation),
            lambda data: len(data.filings),
        )

    def _index(self, symbol: str, filing: SecFiling) -> None:
        def inspect(docs: tuple[SecFilingDocument, ...]) -> int:
            if parse_filing_index(filing, self.index_body) != docs:
                raise SecAccessError("Inconsistent index replay")
            types = {doc.document_type for doc in docs if doc.is_selectable}
            if filing.form not in types:
                raise SecAccessError("Primary document not selectable")
            if filing.form == "6-K" and not {"EX-99.1", "EX-99.2"} <= types:
                raise SecAccessError("Missing selectable 6-K exhibits")
            return len(docs)

        self._measure(symbol + "-" + filing.form, lambda: self.filing_documents(filing), inspect)

    def run(self) -> int:
        def directory(data: dict[str, object]) -> int:
            companies = group_listings(parse_company_directory(data))
            pairs = {(c.cik, listing.ticker) for c in companies for listing in c.listings}
            if any((cik, symbol) not in pairs for symbol, cik in ISSUERS.items()):
                raise SecAccessError("Missing expected ticker association")
            return len(companies)

        start = monotonic()
        stopped = False
        try:
            self._measure("directory", self.company_tickers, directory)
            for symbol, cik in ISSUERS.items():
                self._issuer(symbol, cik)
        except StopProbeError:
            stopped = True
        finally:
            if self.keys:
                try:
                    self.broker.unlink(*self.keys)
                except RedisError, OSError:
                    stopped = True
                    self.results.append(
                        Measurement("cleanup", status="stopped", detail="Redis unavailable")
                    )
        failed = any(item.status in ("failed", "stopped") for item in self.results)
        report = {
            "requests": self.requests,
            "elapsed_ms": elapsed(start),
            "stopped": stopped,
            "failed": failed,
            "cases": [asdict(item) for item in self.results],
        }
        (self.output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
        for result in self.results:
            if result.status != "ok":
                print(f"{result.status}: {result.case} {result.detail} cache={result.cache}")
        print(f"SEC report: {self.run_id}/report.json ({self.requests} requests)")
        return 2 if stopped else int(failed)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--live", action="store_true", required=True)
    parser.parse_args(argv)
    if os.environ.get("CI"):
        parser.error("Live SEC diagnostics are disabled in CI")
    try:
        settings = load_sec_client_settings(env_file=None)
        with open_sec_redis(load_scheduler_settings()) as redis:
            return Probe(settings, redis, Path("/results")).run()
    except OSError, ValueError, RuntimeError, RedisError:
        print("SEC diagnostics unavailable. Check contact, Redis and output permissions.")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
