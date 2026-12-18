"""End-to-end filing search with synthetic EDGAR bodies, Redis slots and virtual time."""

from datetime import date, timedelta
from unittest.mock import Mock

import pytest
from redis.exceptions import RedisError

from investment_research.infrastructure.sec import SecHttpClient
from investment_research.infrastructure.sec_continuations import RedisSecContinuations
from investment_research.modules.sec import SecAccessError, SecHttpError, SecRateLimitedError
from investment_research.modules.sec.application import SecFilingService
from investment_research.modules.sec.contracts import SecFilingQuery
from investment_research.settings_models import SecClientSettings
from tests.unit.test_sec_admission import SlotStore
from tests.unit.test_sec_continuations import Store
from tests.unit.test_sec_filing_pages import numbers
from tests.unit.test_sec_history import CIK, ENTRY, columns, connection, snapshot
from tests.unit.test_sec_http import CONTACT
from tests.unit.test_sec_retries import Scenario, reply

RECENT = f"/submissions/CIK{CIK}.json"


def history_path(number: int) -> str:
    return f"/submissions/CIK{CIK}-submissions-{number:03d}.json"


class Search:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, settings: SecClientSettings) -> None:
        self.case = Scenario(monkeypatch)
        self.store = Store()
        self.slots = SlotStore()
        self.starts: list[int] = []
        self.paths: list[str] = []
        self.settings = settings
        self.case.redis.getrange.side_effect = self.store.read
        self.case.redis.setex.side_effect = self.store.write
        self.case.redis.incr.side_effect = self.store.redis.incr.side_effect
        self.case.reserve.side_effect = self.reserve

    def reserve(self, script: str, count: int, key: str, px: str) -> int:
        self.slots.now_ms = round(self.case.now * 1000)
        ttl = self.slots.reserve(script, count, key, px)
        if ttl == 0:
            self.starts.append(self.slots.now_ms)
        return ttl

    def service(self) -> SecFilingService:
        return SecFilingService(
            SecHttpClient(self.settings, redis=self.case.redis),
            continuations=RedisSecContinuations(self.case.redis),
        )


@pytest.mark.parametrize("matches", [(), (21, 43, 73)], ids=["no-match", "sparse"])
def test_large_issuer_through_transport_cache_and_budget(
    monkeypatch: pytest.MonkeyPatch, matches: tuple[int, ...]
) -> None:
    search = Search(monkeypatch, SecClientSettings(contact_email=CONTACT))
    dates = [(date(2025, 1, 1) - timedelta(days=i)).isoformat() for i in range(74)]
    files = [
        {
            "name": history_path(i).split("/")[-1],
            "filingFrom": dates[i],
            "filingTo": dates[i],
            "filingCount": 2000,
        }
        for i in range(1, 74)
    ]
    # Oversized recent metadata forces a real adapter read on every continuation.
    recent = {**snapshot(*files), "padding": "x" * 4_600_000}

    def open_connection(host: str, *, timeout: float) -> Mock:
        assert host == "data.sec.gov" and 0 < timeout <= 5
        index = len(search.paths)
        if index % 20 == 0:
            expected, conn = RECENT, connection(recent)
        else:
            number = index - index // 20
            expected = history_path(number)
            conn = connection(
                {
                    "form": ["10-K" if number in matches else "8-K"] + ["424B2"] * 1999,
                    "filingDate": [dates[number]] * 2000,
                    "accessionNumber": [f"0000000077-25-{number:06d}"] + [""] * 1999,
                    "primaryDocument": ["report.htm"] + [""] * 1999,
                }
            )

        def record(method: str, path: str, **kwargs: object) -> None:
            assert method == "GET" and path == expected
            search.paths.append(path)

        conn.request.side_effect = record
        return conn

    search.case.factory.side_effect = open_connection
    query = SecFilingQuery(cik=CIK, forms=("10-K",))
    found: list[int] = []
    for attempt in range(4):
        before = len(search.starts)
        page = search.service().list_filings(query)
        found.extend(numbers(page))
        if attempt < 3:
            assert page.status == "incomplete" and page.incomplete_reason == "request_budget"
            assert page.continuation_cursor and len(search.starts) - before == 20
            assert found == [n for n in matches if n <= 19 * (attempt + 1)]
            query = query.model_copy(update={"continuation_cursor": page.continuation_cursor})
        else:
            assert page.status == "complete" and len(search.starts) - before == 17
    assert found == list(matches)
    assert [p for p in search.paths if p != RECENT] == [history_path(i) for i in range(1, 74)]
    assert search.starts == [201 * i for i in range(77)]
    assert all(b - a >= 1000 for a, b in zip(search.starts, search.starts[5:], strict=False))


def test_deadline_during_slot_wait_resumes_before_first_unread_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    search = Search(
        monkeypatch, SecClientSettings(contact_email=CONTACT, operation_timeout_seconds=1)
    )
    files = [{**ENTRY, "name": history_path(i).split("/")[-1]} for i in range(1, 7)]
    search.case.factory.side_effect = [connection(snapshot(*files))] + [
        connection(columns(i)) for i in range(2, 8)
    ]
    query = SecFilingQuery(cik=CIK)
    page = search.service().list_filings(query)
    assert page.status == "incomplete" and page.incomplete_reason == "time_budget"
    assert not page.items and page.continuation_cursor
    assert search.starts == [0, 201, 402, 603, 804]
    assert search.store.adapter.load(page.continuation_cursor).next_file == 4
    resumed = query.model_copy(update={"continuation_cursor": page.continuation_cursor})
    assert numbers(search.service().list_filings(resumed)) == [7, 6, 5, 4, 3, 2, 1]
    assert search.starts[-2:] == [1005, 1206]
    assert search.case.factory.call_count == 7


def test_replay_survives_redis_outage_and_provider_cooldown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    search = Search(monkeypatch, SecClientSettings(contact_email=CONTACT, max_operation_requests=1))
    search.case.factory.side_effect = [
        connection(snapshot(ENTRY)),
        reply(429),
        connection(columns(2)),
    ]
    query = SecFilingQuery(cik=CIK)
    page = search.service().list_filings(query)
    assert page.continuation_cursor
    resumed = query.model_copy(update={"continuation_cursor": page.continuation_cursor})
    search.case.redis.getrange.side_effect = RedisError()
    with pytest.raises(SecAccessError, match="storage unavailable"):
        search.service().list_filings(resumed)
    search.case.factory.assert_called_once()
    search.case.redis.getrange.side_effect = search.store.read
    with pytest.raises(SecHttpError) as error:
        search.service().list_filings(resumed)
    assert error.value.status == 429
    _, _, key, delay = search.case.extend.call_args.args
    assert int(delay) == 600000
    search.slots.expires[key] = search.starts[-1] + int(delay)
    with pytest.raises(SecRateLimitedError):
        search.service().list_filings(resumed)
    assert search.case.factory.call_count == 2
    search.case.now += 600
    for _ in range(2):
        result = search.service().list_filings(resumed)
        assert result.status == "complete" and numbers(result) == [2, 1]
    assert search.case.factory.call_count == 3
