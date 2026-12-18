"""Public SEC metadata caching with no external requests or wall-clock sleeps."""

import json
from unittest.mock import Mock

import pytest
from redis.exceptions import RedisError

from investment_research.infrastructure import sec, sec_cache
from investment_research.modules.sec import SecAccessError, SecDeadlineError, SecHttpError
from investment_research.settings_models import SecClientSettings
from tests.unit.test_sec_http import DIRECTORY, respond, submissions
from tests.unit.test_sec_retries import Scenario, reply


@pytest.fixture
def case(monkeypatch: pytest.MonkeyPatch) -> Scenario:
    scenario = Scenario(monkeypatch)
    entries: dict[str, tuple[float, bytes]] = {}

    def read(key: str, start: int, end: int) -> bytes:
        expires, data = entries.get(key, (0, b""))
        return data[start : end + 1] if expires > scenario.now else b""

    def write(key: str, ttl: int, data: bytes) -> bool:
        entries[key] = (scenario.now + ttl, data)
        return True

    scenario.redis.getrange.side_effect = read
    scenario.redis.setex.side_effect = write
    return scenario


@pytest.mark.parametrize(("cik", "ttl"), [(None, 86400), ("42", 900)])
def test_shared_hit_no_http_or_admission_and_no_ttl_refresh(
    case: Scenario, cik: str | None, ttl: int
) -> None:
    other = sec.SecHttpClient(
        SecClientSettings(contact_email="other@example.test"), redis=case.redis
    )
    case.factory.side_effect = [reply(200, cik=cik), reply(200, cik=cik)]
    if cik is None:
        first = case.client.company_tickers()
        fetch = other.company_tickers
        expected = DIRECTORY
    else:
        first = case.client.submissions(cik)

        def fetch() -> dict[str, object]:
            return other.submissions("0000000042")

        expected = submissions(cik)
    first.clear()
    case.now = ttl - 1
    assert fetch() == expected
    assert case.redis.set.call_count == case.factory.call_count == case.redis.setex.call_count == 1
    case.now = ttl
    assert fetch() == expected
    assert case.redis.set.call_count == case.factory.call_count == case.redis.setex.call_count == 2


def test_collision_and_directory_isolation(case: Scenario) -> None:
    identifiers = ["42", "58", "42"]
    case.factory.side_effect = [reply(200), *(reply(200, cik=cik) for cik in identifiers)]
    case.client.company_tickers()
    for cik in identifiers:
        assert case.client.submissions(cik) == submissions(cik)
    assert case.client.company_tickers() == DIRECTORY
    assert case.factory.call_count == 4
    keys = [args.args[0] for args in case.redis.setex.call_args_list]
    assert keys[0] != keys[1] == keys[2] == keys[3]


@pytest.mark.parametrize(
    "raw", [b"{", b"[]", b"{}", b"\xff", b"x" * (1024 * 1024 + 1), RedisError()]
)
def test_cache_miss_still_requires_admission(case: Scenario, raw: object) -> None:
    case.redis.getrange.side_effect = [raw]
    case.redis.set.side_effect = RedisError()
    with pytest.raises(SecAccessError, match="admission"):
        case.client.submissions("42")
    case.factory.assert_not_called()


def test_retry_rechecks_cache_before_next_admission(case: Scenario) -> None:
    case.redis.getrange.side_effect = [b"", json.dumps(DIRECTORY)]
    case.redis.set.return_value = None
    assert case.client.company_tickers() == DIRECTORY
    assert case.waits == [1]
    case.redis.set.assert_called_once()
    case.factory.assert_not_called()


def test_write_failure_returns_valid_response(case: Scenario) -> None:
    case.redis.setex.side_effect = RedisError()
    case.factory.return_value = reply(200)
    assert case.client.company_tickers() == DIRECTORY
    case.redis.setex.assert_called_once()


def test_oversized_valid_payload_is_uncached(
    case: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sec_cache, "_MIB", 8)
    case.factory.return_value = reply(200)
    assert case.client.company_tickers() == DIRECTORY
    case.redis.setex.assert_not_called()


@pytest.mark.parametrize(
    "body",
    [
        submissions("43"),
        {"cik": "0000000042", "filings": {"recent": {"accessionNumber": []}}},
        {
            "cik": "0000000042",
            "filings": {
                "recent": {
                    "accessionNumber": [],
                    "form": ["6-K"],
                    "filingDate": [],
                    "primaryDocument": [],
                }
            },
        },
    ],
)
def test_bad_filing_metadata_never_cached(case: Scenario, body: object) -> None:
    conn = Mock()
    respond(conn, json.dumps(body).encode(), b"Content-Type: application/json\r\n")
    case.factory.return_value = conn
    with pytest.raises(SecAccessError, match="structure"):
        case.client.submissions("42")
    case.redis.setex.assert_not_called()
    case.factory.assert_called_once()


def test_no_negative_cache(case: Scenario) -> None:
    case.factory.side_effect = [reply(404), reply(200)]
    with pytest.raises(SecHttpError):
        case.client.company_tickers()
    case.redis.setex.assert_not_called()
    assert case.client.company_tickers() == DIRECTORY


def test_expired_deadline_during_cache_lookup(case: Scenario) -> None:
    def delayed(*args: object) -> bytes:
        case.now = 46
        return json.dumps(DIRECTORY).encode()

    case.redis.getrange.side_effect = delayed
    with pytest.raises(SecDeadlineError):
        case.client.company_tickers()
    case.factory.assert_not_called()


def test_corrupt_json_is_replaced_only_after_admission(case: Scenario) -> None:
    case.redis.getrange.side_effect = [json.dumps({**DIRECTORY, "extra": float("nan")})]
    case.factory.return_value = reply(200)
    assert case.client.company_tickers() == DIRECTORY
    case.redis.set.assert_called_once()
    case.redis.setex.assert_called_once()
