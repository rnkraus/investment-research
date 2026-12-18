"""Simulate EDGAR responses, Redis and elapsed time without sockets or real sleeps."""

import json
from datetime import UTC, datetime
from unittest.mock import Mock, call

import pytest
from pydantic import ValidationError
from redis import Redis
from redis.exceptions import RedisError

from investment_research.infrastructure import sec
from investment_research.infrastructure.sec_issuer_cache import _ISSUER
from investment_research.modules.sec import (
    SecAccessError,
    SecDeadlineError,
    SecHttpError,
    SecRateLimitedError,
)
from investment_research.modules.sec.submissions import parse_submissions
from investment_research.settings_models import SecClientSettings
from tests.unit.test_sec_http import CONTACT, DIRECTORY, respond, submissions


class Scenario:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 0.0
        self.waits: list[float] = []
        self.redis = Mock(spec=Redis)
        self.redis.getrange.return_value = b""
        self.reserve = Mock(return_value=0)
        self.extend = Mock(return_value=b"OK")
        self.fields: dict[tuple[str, str], tuple[float, bytes]] = {}
        self.tokens: dict[str, bytes] = {}
        self.issuer = Mock(side_effect=self.issuer_call)
        self.redis.eval.side_effect = self.evaluate
        self.factory = Mock()
        self.client = sec.SecHttpClient(SecClientSettings(contact_email=CONTACT), redis=self.redis)
        monkeypatch.setattr(sec, "HTTPSConnection", self.factory)
        monkeypatch.setattr(sec, "monotonic", lambda: self.now)
        monkeypatch.setattr(sec, "sleep", self.sleep)

    def issuer_call(
        self, op: str, cik: str, expected: str, field: str, limit: str, *args: str
    ) -> list[bytes]:
        # Minimal transport double. Real Lua, eviction and races run in verify_queue_recovery.
        token = self.tokens.get(cik, b"")
        if op == "write":
            raw, new, _ = args
            assert len(raw.encode()) <= int(limit)
            if field == "recent":
                token = self.tokens[cik] = new.encode()
            self.fields[cik, field] = (
                self.now + (900 if field == "recent" else 86400),
                raw.encode(),
            )
            return [token, b""]
        expiry, data = self.fields.get((cik, field), (0, b""))
        return [token, data if expiry > self.now else b""]

    def evaluate(self, script: str, *args: object) -> object:
        if script == _ISSUER:
            count = args[0]
            assert isinstance(count, int)
            return self.issuer(*args[count + 1 :])
        if script == sec._RESERVE_SLOT:
            return self.reserve(script, *args)
        assert script == sec._EXTEND_SLOT
        return self.extend(script, *args)

    def sleep(self, delay: float) -> None:
        self.waits.append(delay)
        self.now += delay


@pytest.fixture
def case(monkeypatch: pytest.MonkeyPatch) -> Scenario:
    return Scenario(monkeypatch)


def reply(status: int, headers: bytes = b"", *, cik: str | None = None) -> Mock:
    conn = Mock()
    payload = DIRECTORY if cik is None else submissions(cik)
    respond(
        conn, json.dumps(payload).encode(), b"Content-Type: application/json\r\n" + headers, status
    )
    return conn


@pytest.mark.parametrize("status", [408, 500, 502, 503, 504])
def test_bounded_retries(case: Scenario, status: int) -> None:
    connections = [reply(status) for _ in range(3)]
    case.factory.side_effect = connections
    with pytest.raises(SecHttpError) as error:
        case.client.company_tickers()
    assert error.value.status == status
    assert case.waits == [1, 2]
    assert case.reserve.call_count == case.factory.call_count == 3
    assert case.extend.call_args_list == [
        call(sec._EXTEND_SLOT, 1, sec._ADMISSION_KEY, delay) for delay in ("1000", "2000", "4000")
    ]
    for conn in connections:
        conn.close.assert_called_once()


@pytest.mark.parametrize("status", [301, 400, 403, 404, 501])
def test_permanent_failure(case: Scenario, status: int) -> None:
    case.factory.return_value = reply(status)
    with pytest.raises(SecHttpError) as error:
        case.client.company_tickers()
    assert error.value.status == status
    assert not case.waits
    case.extend.assert_not_called()
    case.factory.assert_called_once()


@pytest.mark.parametrize("delay", [0, 3, 900])
def test_throttle_persists_beyond_local_budget(case: Scenario, delay: int) -> None:
    case.factory.return_value = reply(429, f"Retry-After: {delay}\r\n".encode())
    with pytest.raises(SecHttpError) as error:
        case.client.submissions("42")
    assert error.value.status == 429
    assert not case.waits
    case.extend.assert_called_once_with(
        sec._EXTEND_SLOT, 1, sec._ADMISSION_KEY, str(max(600, delay) * 1000)
    )
    case.factory.assert_called_once()


def test_http_date_and_retry_after(case: Scenario, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Mock()
    clock.now.return_value = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(sec, "datetime", clock)
    case.factory.side_effect = [
        reply(503, b"Retry-After: Thu, 01 Jan 2026 00:00:04 GMT\r\n"),
        reply(503, b"Retry-After: 6\r\n"),
        reply(200),
    ]
    assert case.client.company_tickers() == DIRECTORY
    assert case.waits == [4, 6]
    assert case.reserve.call_count == 3


def test_bad_header_and_timeout_recover(case: Scenario) -> None:
    timeout = Mock()
    timeout.connect.side_effect = TimeoutError()
    case.factory.side_effect = [
        timeout,
        reply(503, b"Retry-After: invalid\r\n"),
        reply(200, cik="42"),
    ]
    assert case.client.submissions("42") == parse_submissions(submissions("42"), "42")
    assert case.waits == [1, 2]
    timeout.close.assert_called_once()
    assert sec._retry_after("9" * 5000) == 86400


def test_busy_slot_rechecked_without_opening_connection(case: Scenario) -> None:
    case.reserve.return_value = 201
    with pytest.raises(SecRateLimitedError):
        case.client.company_tickers()
    assert case.waits == [0.201] * 4
    assert case.reserve.call_count == 5
    case.factory.assert_not_called()


def test_contention_preserves_all_http_retries(case: Scenario) -> None:
    case.reserve.side_effect = [121, 30, 0, 5, 0, 0]
    case.factory.side_effect = [reply(503), reply(503), reply(200)]
    assert case.client.company_tickers() == DIRECTORY
    assert case.waits == [0.121, 0.03, 1, 0.005, 2]
    assert case.factory.call_count == 3
    assert case.extend.call_count == 2


@pytest.mark.parametrize("ttl", [202, 1000, 600000])
def test_shared_backoff_returns_immediately(case: Scenario, ttl: int) -> None:
    case.reserve.return_value = ttl
    with pytest.raises(SecRateLimitedError):
        case.client.company_tickers()
    assert not case.waits
    case.reserve.assert_called_once()
    case.factory.assert_not_called()


def test_slot_wait_respects_remaining_deadline(case: Scenario) -> None:
    def late(*args: object) -> int:
        case.now = 14.95
        return 121

    case.reserve.side_effect = late
    with pytest.raises(SecDeadlineError):
        case.client.company_tickers()
    assert not case.waits
    case.factory.assert_not_called()


@pytest.mark.parametrize("result", [None, RedisError("internal detail")])
def test_pause_failure_blocks_retry(case: Scenario, result: object) -> None:
    case.extend.side_effect = [result]
    case.factory.return_value = reply(503)
    with pytest.raises(SecAccessError, match="backoff"):
        case.client.company_tickers()
    assert not case.waits
    case.factory.assert_called_once()


def test_deadline_caps_connection_and_read(case: Scenario) -> None:
    first, second = reply(503, b"Retry-After: 13\r\n"), reply(200)
    case.factory.side_effect = [first, second]
    assert case.client.company_tickers() == DIRECTORY
    case.factory.assert_called_with("www.sec.gov", timeout=2)
    second.sock.settimeout.assert_called_with(2)


def test_late_admission_expires_before_connect(case: Scenario) -> None:
    def delayed(*args: object, **kwargs: object) -> int:
        case.now = 15
        return 0

    case.reserve.side_effect = delayed
    with pytest.raises(SecDeadlineError):
        case.client.company_tickers()
    case.factory.assert_not_called()


def test_late_response_rejected(case: Scenario) -> None:
    conn = reply(200)
    case.factory.return_value = conn
    response = conn.getresponse.return_value

    def late() -> object:
        case.now = 16
        return response

    conn.getresponse.side_effect = late
    with pytest.raises(SecDeadlineError):
        case.client.company_tickers()
    conn.close.assert_called_once()
    assert not case.waits


def test_invalid_budgets() -> None:
    with pytest.raises(ValidationError):
        SecClientSettings(contact_email=CONTACT, max_retries=3)
    with pytest.raises(ValidationError):
        SecClientSettings(contact_email=CONTACT, total_timeout_seconds=0)
