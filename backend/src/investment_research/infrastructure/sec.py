"""Budgeted HTTPS transport for SEC metadata and verified originals."""

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http.client import HTTPException, HTTPResponse, HTTPSConnection, IncompleteRead
from math import ceil
from socket import socket
from time import monotonic, sleep

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

from investment_research.infrastructure.sec_cache import SecMetadataCache, reject_nonfinite
from investment_research.infrastructure.sec_continuations import RedisSecContinuations
from investment_research.infrastructure.sec_issuer_cache import RedisIssuerCache
from investment_research.modules.sec import (
    SecAccessError,
    SecDeadlineError,
    SecHttpError,
    SecMetadataReader,
    SecOperationDeadlineError,
    SecRateLimitedError,
    SecRequestLimitError,
    SecTransportError,
)
from investment_research.modules.sec.application import SecFilingService
from investment_research.modules.sec.contracts import (
    SecFiling,
    SecFilingDocument,
    SecHistoryBatch,
    SecHistoryFile,
    SecIssuerSubmissions,
    normalize_cik,
)
from investment_research.modules.sec.filing_index import (
    MAX_INDEX_BYTES,
    filing_index_path,
    parse_filing_index,
)
from investment_research.modules.sec.submissions import parse_historical_filings, parse_submissions
from investment_research.settings_models import QueueSettings, SecClientSettings

MAX_METADATA_BYTES = 16 * 1024 * 1024
_ADMISSION_KEY = "investment-research:sec:request-slot:v1"
# Five admissions per second, with one extra millisecond for Redis clock granularity.
_SLOT_MS = 201
_MAX_SLOT_WAIT_MS = 1000

# Only a successful reservation returns zero. An occupied key can have PTTL 0.
_RESERVE_SLOT = """
if redis.call('SET', KEYS[1], '1', 'NX', 'PX', ARGV[1]) then return 0 end
local ttl = redis.call('PTTL', KEYS[1])
if ttl == 0 then return 1 end
return ttl
"""


@contextmanager
def open_sec_filing_service(
    queue: QueueSettings, settings: SecClientSettings
) -> Iterator[SecFilingService]:
    """Share one bounded Redis pool for discovery and short-lived search checkpoints."""
    with open_sec_redis(queue) as redis:
        yield SecFilingService(
            SecHttpClient(settings, redis=redis), continuations=RedisSecContinuations(redis)
        )


@contextmanager
def open_sec_client(
    queue: QueueSettings, settings: SecClientSettings
) -> Iterator[SecMetadataReader]:
    with open_sec_redis(queue) as redis:
        yield SecHttpClient(settings, redis=redis)


@contextmanager
def open_sec_redis(queue: QueueSettings) -> Iterator[Redis]:
    """Own a bounded Redis pool for the lifetime of the metadata reader."""
    with Redis.from_url(
        queue.require_redis_url(),
        socket_connect_timeout=2,
        socket_timeout=2,
        retry=Retry(NoBackoff(), 0),
        max_connections=8,
    ) as redis:
        yield redis


class SecAdmissionError(SecTransportError):
    """The shared gate could not enforce admission or backoff."""


class _SlotBusyError(SecRateLimitedError):
    def __init__(self, milliseconds: int) -> None:
        self.milliseconds = milliseconds
        super().__init__("SEC request slot is occupied")


def _require_admission(redis: Redis | None) -> None:
    """Reserve one slot across endpoints and processes. Never release it early."""
    if redis is None:
        raise SecAdmissionError("SEC request admission is unavailable")
    try:
        remaining: object = redis.eval(_RESERVE_SLOT, 1, _ADMISSION_KEY, str(_SLOT_MS))
    except RedisError, OSError:
        raise SecAdmissionError("SEC request admission is unavailable") from None
    if type(remaining) is not int or remaining < 0:
        raise SecAdmissionError("Invalid SEC admission response")
    if remaining:
        raise _SlotBusyError(remaining)


# Compare and extend atomically so concurrent failures cannot shorten a pause.
_EXTEND_SLOT = """
local ttl = redis.call('PTTL', KEYS[1])
if ttl == -1 then return -1 end
if ttl < tonumber(ARGV[1]) then
    redis.call('SET', KEYS[1], '1', 'PX', ARGV[1])
end
return "OK"
"""


def _pause(redis: Redis | None, seconds: int) -> None:
    if redis is None:
        raise SecAdmissionError("SEC backoff is unavailable")
    try:
        result = redis.eval(_EXTEND_SLOT, 1, _ADMISSION_KEY, str(seconds * 1000))
    except RedisError, OSError:
        raise SecAdmissionError("SEC backoff is unavailable") from None
    if result not in ("OK", b"OK"):
        raise SecAdmissionError("Invalid SEC backoff response")


def _retry_after(value: str | None) -> int | None:
    if not value:
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        # Bound untrusted delays to one day, including oversized decimal inputs.
        return min(int((value.lstrip("0") or "0")[:6]), 86400)
    try:
        target = parsedate_to_datetime(value)
        if target.tzinfo is None:
            target = target.replace(tzinfo=UTC)
        return min(86400, max(0, ceil((target - datetime.now(UTC)).total_seconds())))
    except ValueError, OverflowError, TypeError:
        return None


def _remaining(deadline: float) -> float:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise SecDeadlineError("SEC request deadline exceeded")
    return remaining


class _TransientTransportError(SecTransportError):
    """Retryable failure of a read-only request."""


def _read_body(
    response: HTTPResponse, sock: socket, deadline: float, read_timeout: int, accept: str
) -> bytes:
    if response.headers.get_content_type() != accept:
        if accept == "text/html":
            raise SecAccessError("Expected SEC HTML filing index")
        raise SecAccessError("Expected SEC JSON metadata")
    limit = MAX_INDEX_BYTES if accept == "text/html" else MAX_METADATA_BYTES
    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
        raise SecAccessError("Unsupported SEC response encoding")
    if response.length is not None and response.length > limit:
        raise SecAccessError("SEC metadata exceeds size limit")
    expected = response.length
    data = bytearray()
    while len(data) <= limit and not response.isclosed():
        sock.settimeout(min(read_timeout, _remaining(deadline)))
        block = response.read1(min(65536, limit + 1 - len(data)))
        if not block:
            break
        data.extend(block)
    if len(data) > limit:
        raise SecAccessError("SEC metadata exceeds size limit")
    if expected is not None and len(data) != expected:
        raise SecTransportError("Incomplete SEC metadata")
    _remaining(deadline)
    return bytes(data)


def _json_metadata(data: bytes) -> dict[str, object]:
    try:
        payload = json.loads(data.decode("utf-8"), parse_constant=reject_nonfinite)
    except ValueError, RecursionError:
        raise SecAccessError("Invalid SEC JSON metadata") from None
    if not isinstance(payload, dict):
        raise SecAccessError("Expected a SEC metadata object")
    return payload


@dataclass(slots=True)
class SecOperationBudget:
    deadline: float
    remaining_requests: int

    def check_time(self) -> None:
        if monotonic() >= self.deadline:
            raise SecOperationDeadlineError("SEC operation deadline exceeded")


class _SecTransport:
    """Shared admission, bounded retries and one HTTPS exchange per attempt."""

    def __init__(self, settings: SecClientSettings, *, redis: Redis | None = None) -> None:
        self._settings = settings
        self._redis = redis
        self._budget: SecOperationBudget | None = None

    def _retry_until[T](self, fetch: Callable[[float], T], deadline: float) -> T:
        retries = self._settings.max_retries
        attempt = 0
        wait_started: float | None = None
        waited_ms = 0
        while True:
            _remaining(deadline)
            if wait_started is not None and monotonic() - wait_started >= _MAX_SLOT_WAIT_MS / 1000:
                raise SecRateLimitedError("SEC request slot wait exhausted")
            delay = 2**attempt
            try:
                result = fetch(deadline)
                _remaining(deadline)
                return result
            except _SlotBusyError as busy:
                if wait_started is None:
                    wait_started = monotonic()
                waited_ms += busy.milliseconds
                if busy.milliseconds > _SLOT_MS or waited_ms >= _MAX_SLOT_WAIT_MS:
                    raise
                pause = busy.milliseconds / 1000
                if pause >= _remaining(deadline):
                    raise SecDeadlineError("SEC admission exceeds request deadline") from None
                if monotonic() - wait_started + pause >= _MAX_SLOT_WAIT_MS / 1000:
                    raise
                self._wait(pause)
                continue
            except (SecHttpError, _TransientTransportError) as error:
                if isinstance(error, SecHttpError):
                    if error.status not in {408, 429, 500, 502, 503, 504}:
                        raise
                    delay = max(delay, error.retry_after_seconds or 0)
                    if error.status == 429:
                        delay = max(delay, 600)
                    _pause(self._redis, delay)
                # Preserve the actual failure when there is no time for another attempt.
                if attempt == retries or self._out_of_requests() or monotonic() + delay >= deadline:
                    raise
                self._wait(delay)
                if monotonic() >= deadline:
                    raise
            attempt += 1
            wait_started = None
            waited_ms = 0

    def _out_of_requests(self) -> bool:
        return self._budget is not None and self._budget.remaining_requests <= 0

    def _wait(self, delay: float) -> None:
        sleep(delay)

    def _admit(self, deadline: float) -> None:
        if self._out_of_requests():
            raise SecRequestLimitError("SEC operation request limit reached")
        _require_admission(self._redis)
        _remaining(deadline)
        if self._budget is not None:
            self._budget.remaining_requests -= 1

    def _exchange[T](
        self,
        host: str,
        path: str,
        deadline: float,
        accept: str,
        consume: Callable[[HTTPResponse, socket, float, int, str], T],
    ) -> T:
        settings = self._settings
        connection = HTTPSConnection(
            host, timeout=min(settings.connect_timeout_seconds, _remaining(deadline))
        )
        try:
            connection.connect()
            if connection.sock is None:
                raise SecAccessError("SEC connection unavailable")
            sock = connection.sock
            sock.settimeout(min(settings.read_timeout_seconds, _remaining(deadline)))
            connection.request(
                "GET",
                path,
                headers={
                    "User-Agent": f"Investment Research {settings.contact_email}",
                    "Accept": accept,
                    "Accept-Encoding": "identity",
                },
            )
            sock.settimeout(min(settings.read_timeout_seconds, _remaining(deadline)))
            with connection.getresponse() as response:
                if response.status != 200:
                    raise SecHttpError(
                        response.status,
                        retry_after_seconds=_retry_after(response.headers.get("Retry-After")),
                    )
                return consume(response, sock, deadline, settings.read_timeout_seconds, accept)
        except TimeoutError, ConnectionError, IncompleteRead:
            raise _TransientTransportError("SEC transport failed") from None
        except HTTPException, OSError:
            raise SecTransportError("SEC transport failed") from None
        finally:
            connection.close()


class SecHttpClient(_SecTransport, SecMetadataReader):
    def __init__(self, settings: SecClientSettings, *, redis: Redis | None = None) -> None:
        super().__init__(settings, redis=redis)
        self._issuers = RedisIssuerCache(redis)

    @contextmanager
    def operation(self) -> Iterator[SecMetadataReader]:
        # Share the Redis pool, never the counter of an independent service call.
        reader = self
        budget = self._budget
        if budget is None:
            reader = copy(self)
            budget = SecOperationBudget(
                deadline=monotonic() + self._settings.operation_timeout_seconds,
                remaining_requests=self._settings.max_operation_requests,
            )
            reader._budget = budget
        budget.check_time()
        yield reader
        # Include service-side parsing, sorting and validation in elapsed time.
        budget.check_time()

    def submissions(self, cik: str) -> SecIssuerSubmissions:
        padded = normalize_cik(cik)

        def fetch(deadline: float) -> SecIssuerSubmissions:
            observed, cached = self._issuers.read(padded)
            _remaining(deadline)
            if isinstance(cached, SecIssuerSubmissions):
                return replace(cached, generation=observed)
            data = self._attempt(
                "data.sec.gov", f"/submissions/CIK{padded}.json", deadline, "application/json"
            )
            issuer = parse_submissions(_json_metadata(data), padded)
            _remaining(deadline)
            return replace(issuer, generation=self._issuers.publish(issuer, observed))

        return self._retry(fetch)

    def historical_submissions(
        self, file: SecHistoryFile, *, generation: str | None = None
    ) -> SecHistoryBatch:
        def fetch(deadline: float) -> SecHistoryBatch:
            _, cached = self._issuers.read(file.cik, file, generation)
            _remaining(deadline)
            if isinstance(cached, SecHistoryBatch):
                return cached
            data = self._attempt(
                "data.sec.gov", f"/submissions/{file.filename}", deadline, "application/json"
            )
            batch = SecHistoryBatch(file, parse_historical_filings(_json_metadata(data), file))
            _remaining(deadline)
            self._issuers.publish(batch, generation)
            return batch

        return self._retry(fetch)

    def _cache(self) -> SecMetadataCache:
        return SecMetadataCache(self._redis)

    def company_tickers(self) -> dict[str, object]:
        cache = self._cache()
        host, path = "www.sec.gov", "/files/company_tickers_exchange.json"

        def fetch(deadline: float) -> dict[str, object]:
            cached = cache.read()
            _remaining(deadline)
            if cached is not None:
                return cached
            result = _json_metadata(self._attempt(host, path, deadline, "application/json"))
            _remaining(deadline)
            cache.write(result)
            return result

        return self._retry(fetch)

    def filing_documents(self, filing: SecFiling) -> tuple[SecFilingDocument, ...]:
        def fetch(deadline: float) -> tuple[SecFilingDocument, ...]:
            body = self._attempt("www.sec.gov", filing_index_path(filing), deadline, "text/html")
            return parse_filing_index(filing, body)

        return self._retry(fetch)

    def _retry[T](self, fetch: Callable[[float], T]) -> T:
        deadline = monotonic() + self._settings.total_timeout_seconds
        # Decide before blocking I/O. Both clocks may have expired by the time we return.
        if self._budget is None or deadline <= self._budget.deadline:
            return self._retry_until(fetch, deadline)
        try:
            return self._retry_until(fetch, self._budget.deadline)
        except SecDeadlineError:
            raise SecOperationDeadlineError("SEC operation deadline exceeded") from None

    def _attempt(self, host: str, path: str, deadline: float, accept: str) -> bytes:
        self._admit(deadline)
        return self._request(host, path, deadline, accept)

    def _request(self, host: str, path: str, deadline: float, accept: str) -> bytes:
        return self._exchange(host, path, deadline, accept, _read_body)
