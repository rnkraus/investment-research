"""Offline checkpoint replay against the actual filing service and Redis adapter."""

from contextlib import nullcontext
from dataclasses import replace
from datetime import date
from unittest.mock import Mock, patch

import pytest
from pydantic import ValidationError
from redis import Redis
from redis.exceptions import RedisError

from investment_research.infrastructure.sec import open_sec_filing_service
from investment_research.infrastructure.sec_cache import (
    CONTINUATION_BYTES,
    CONTINUATION_SLOTS,
    ISSUER_BYTES,
    ISSUER_SLOTS,
)
from investment_research.infrastructure.sec_continuations import RedisSecContinuations
from investment_research.modules.sec import (
    SecAccessError,
    SecContinuationError,
    SecHttpError,
    SecOperationDeadlineError,
    SecRequestLimitError,
)
from investment_research.modules.sec.application import SecFilingService
from investment_research.modules.sec.contracts import SecFilingPage, SecFilingQuery, SecHistoryFile
from investment_research.settings_models import SecClientSettings
from tests.unit.test_sec_filing_pages import numbers, reader_for
from tests.unit.test_sec_history import CIK, ENTRY, columns, connection, snapshot
from tests.unit.test_sec_http import CONTACT
from tests.unit.test_sec_retries import Scenario
from tests.unit.test_sec_runtime import QUEUE

QUERY = SecFilingQuery(cik=CIK, forms=("10-K", "6-K"), limit=3)


class Store:
    def __init__(self) -> None:
        self.redis = Mock(spec=Redis)
        self.redis.incr.side_effect = iter(range(1, 100))
        self.redis.getrange.side_effect = self.read
        self.redis.setex.side_effect = self.write
        self.data: dict[str, bytes] = {}
        self.adapter = RedisSecContinuations(self.redis)

    def read(self, key: str, start: int, end: int) -> bytes:
        return self.data.get(key, b"")[start : end + 1]

    def write(self, key: str, ttl: int, data: bytes) -> bool:
        assert ttl == 900
        self.data[key] = data
        return True


@pytest.fixture
def store() -> Store:
    return Store()


def service(reader: Mock, store: Store) -> SecFilingService:
    reader.operation.side_effect = lambda: nullcontext(reader)
    return SecFilingService(reader, continuations=store.adapter)


def interrupted(store: Store) -> tuple[Mock, str]:
    reader = reader_for([(1, 5, "6-K")], [(2, 4, "10-K")], [(2, 4, "10-K"), (3, 3, "6-K")])
    read = reader.historical_submissions.side_effect

    def stop(file: object, **_: object) -> object:
        if reader.historical_submissions.call_count == 2:
            raise SecRequestLimitError()
        return read(file)

    reader.historical_submissions.side_effect = stop
    page = service(reader, store).list_filings(QUERY)
    assert page.status == "incomplete" and page.incomplete_reason == "request_budget"
    assert numbers(page) == [1]
    assert page.next_cursor is None and page.continuation_cursor
    saved = store.adapter.load(page.continuation_cursor)
    assert [row.filing_date.day for row in saved.candidates] == [4, 3]
    assert page.items[0].accession_number in saved.seen
    assert [c.args[0].number for c in reader.historical_submissions.call_args_list] == [2, 1]
    reader.historical_submissions.side_effect = read
    reader.historical_submissions.reset_mock()
    return reader, page.continuation_cursor


def test_replay_preserves_candidates_and_skips_scanned_history(store: Store) -> None:
    reader, token = interrupted(store)
    query = SecFilingQuery(cik=CIK, forms=("6-K", "10-K"), limit=3, continuation_cursor=token)
    for _ in range(2):
        result = service(reader, store).list_filings(query)
        assert result.status == "complete"
        assert numbers(result) == [2, 3]
    assert [c.args[0].number for c in reader.historical_submissions.call_args_list] == [1, 1]
    store.redis.setex.assert_called_once()
    assert token not in repr(query)


def test_empty_scan_can_resume_after_time_limit(store: Store) -> None:
    reader = reader_for([], [(1, 2, "10-K")])
    read = reader.historical_submissions.side_effect
    reader.historical_submissions.side_effect = SecOperationDeadlineError()
    page = service(reader, store).list_filings(QUERY)
    assert page.incomplete_reason == "time_budget" and page.continuation_cursor
    resumed = QUERY.model_copy(update={"continuation_cursor": page.continuation_cursor})
    with pytest.raises(SecOperationDeadlineError):
        service(reader, store).list_filings(resumed)
    store.redis.setex.assert_called_once()
    reader.historical_submissions.side_effect = read
    assert numbers(service(reader, store).list_filings(resumed)) == [1]


@pytest.mark.parametrize(
    "changes", [{"cik": "43"}, {"forms": ()}, {"limit": 1}, {"filed_to": date(2026, 3, 1)}]
)
def test_query_mismatch_before_provider_access(store: Store, changes: dict[str, object]) -> None:
    reader, token = interrupted(store)
    reader.submissions.reset_mock()
    query = SecFilingQuery.model_validate(
        {**QUERY.model_dump(), "continuation_cursor": token, **changes}
    )
    with pytest.raises(SecContinuationError):
        service(reader, store).list_filings(query)
    reader.submissions.assert_not_called()


@pytest.mark.parametrize("recent", [True, False])
def test_changed_snapshot_requires_restart(store: Store, recent: bool) -> None:
    reader, token = interrupted(store)
    issuer = reader.submissions.return_value
    if recent:
        row = issuer.recent[0].model_copy(update={"primary_document": "changed.htm"})
        reader.submissions.return_value = replace(issuer, recent=(row, *issuer.recent[1:]))
    else:
        file = issuer.history_files[0]
        changed = file.model_copy(update={"filing_count": file.filing_count + 1})
        reader.submissions.return_value = replace(
            issuer, history_files=(changed, *issuer.history_files[1:])
        )
    with pytest.raises(SecContinuationError):
        service(reader, store).list_filings(QUERY.model_copy(update={"continuation_cursor": token}))
    reader.historical_submissions.assert_not_called()


def test_conflicting_duplicate_after_resume_rejects_search(store: Store) -> None:
    reader, token = interrupted(store)
    reader.historical_submissions.side_effect = reader_for(
        [], [(2, 4, "6-K")]
    ).historical_submissions.side_effect
    with pytest.raises(SecAccessError, match="Conflicting"):
        service(reader, store).list_filings(QUERY.model_copy(update={"continuation_cursor": token}))


def test_page_boundary_is_restored_and_cursors_are_exclusive(store: Store) -> None:
    reader = reader_for([(1, 5, "6-K"), (2, 4, "10-K")], [(3, 3, "10-K")])
    svc = service(reader, store)
    page = svc.list_filings(SecFilingQuery(cik=CIK, limit=1))
    assert page.status == "more_available" and page.next_cursor
    read = reader.historical_submissions.side_effect
    reader.historical_submissions.side_effect = SecRequestLimitError()
    paused = svc.list_filings(SecFilingQuery(cik=CIK, after=page.next_cursor))
    assert numbers(paused) == [2]
    assert paused.continuation_cursor
    with pytest.raises(ValidationError):
        SecFilingQuery(
            cik=CIK, after=page.next_cursor, continuation_cursor=paused.continuation_cursor
        )
    reader.historical_submissions.side_effect = read
    result = svc.list_filings(
        SecFilingQuery(cik=CIK, continuation_cursor=paused.continuation_cursor)
    )
    assert numbers(result) == [3]


@pytest.mark.parametrize(
    "value", [b"", b"corrupted", b"x" * (CONTINUATION_BYTES + 1)], ids=["empty", "bad", "large"]
)
def test_missing_changed_or_oversized_state(store: Store, value: bytes) -> None:
    _, token = interrupted(store)
    store.data[next(iter(store.data))] = value
    with pytest.raises(SecContinuationError):
        store.adapter.load(token)


def test_ring_overwrite_invalidates_old_token(store: Store) -> None:
    _, token = interrupted(store)
    state = store.adapter.load(token)
    for _ in range(CONTINUATION_SLOTS):
        new = store.adapter.save(state)
    assert len(store.data) == CONTINUATION_SLOTS
    assert new != token and store.adapter.load(new) == state
    with pytest.raises(SecContinuationError):
        store.adapter.load(token)
    assert ISSUER_SLOTS * ISSUER_BYTES + CONTINUATION_BYTES * CONTINUATION_SLOTS == 16 * 1024**2


def test_redis_faults_and_capacity_never_issue_unusable_tokens(store: Store) -> None:
    _, token = interrupted(store)
    state = store.adapter.load(token)
    store.redis.setex.side_effect = RedisError()
    with pytest.raises(SecAccessError, match="unavailable"):
        store.adapter.save(state)
    store.redis.getrange.side_effect = RedisError()
    with pytest.raises(SecAccessError, match="unavailable"):
        store.adapter.load(token)
    large = {f"0000000001-26-{i:06d}": "a" * 64 for i in range(3200)}
    with pytest.raises(SecAccessError, match="too large"):
        store.adapter.save(state.model_copy(update={"seen": large}))


def test_invalid_token_and_inconsistent_page_rejected(store: Store) -> None:
    with pytest.raises(SecContinuationError):
        store.adapter.load("../not-a-key")
    store.redis.getrange.assert_not_called()
    with pytest.raises(ValidationError):
        SecFilingQuery(cik=CIK, continuation_cursor="../not-a-key")
    with pytest.raises(ValidationError):
        SecFilingPage(items=(), status="incomplete")
    with pytest.raises(ValidationError):
        SecFilingPage(items=(), continuation_cursor="1" * 65)


def test_http_error_does_not_create_checkpoint(store: Store) -> None:
    reader = reader_for([], [(1, 2, "10-K")])
    reader.historical_submissions.side_effect = SecHttpError(429)
    with pytest.raises(SecHttpError):
        service(reader, store).list_filings(QUERY)
    store.redis.setex.assert_not_called()


def test_production_composition_uses_new_budget_on_resume(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = Scenario(monkeypatch)
    case.redis.getrange.side_effect = store.read
    case.redis.setex.side_effect = store.write
    case.redis.incr.side_effect = store.redis.incr.side_effect
    case.factory.side_effect = [connection(snapshot(ENTRY)), connection(columns(2))]
    settings = SecClientSettings(contact_email=CONTACT, max_operation_requests=1)
    with patch(
        "investment_research.infrastructure.sec.open_sec_redis",
        side_effect=lambda _: nullcontext(case.redis),
    ):
        with open_sec_filing_service(QUEUE, settings) as first:
            page = first.list_filings(QUERY)
        assert page.continuation_cursor and page.incomplete_reason == "request_budget"
        with open_sec_filing_service(QUEUE, settings) as second:
            resumed = QUERY.model_copy(update={"continuation_cursor": page.continuation_cursor})
            assert numbers(second.list_filings(resumed)) == [2, 1]
    assert case.factory.call_count == 2


def test_sparse_search_crosses_three_continuations_without_skips(store: Store) -> None:
    history = [[(i, 3, "10-K" if i in (1, 41) else "8-K")] for i in range(1, 74)]
    reader = reader_for([], *history)
    fetch = reader.historical_submissions.side_effect
    visited: list[int] = []

    def bounded(file: SecHistoryFile, **_: object) -> object:
        # Reserve one of twenty HTTP attempts per operation for fresh submissions.
        if len(visited) - start >= 19:
            raise SecRequestLimitError()
        visited.append(file.number)
        return fetch(file)

    reader.historical_submissions.side_effect = bounded
    svc = service(reader, store)
    query = QUERY
    for _ in range(3):
        start = len(visited)
        page = svc.list_filings(query)
        assert page.status == "incomplete" and page.continuation_cursor
        assert not page.items  # All remaining files can still contribute same-day ties.
        assert len(visited) - start == 19
        query = QUERY.model_copy(update={"continuation_cursor": page.continuation_cursor})
    start = len(visited)
    page = svc.list_filings(query)
    assert page.status == "complete" and numbers(page) == [41, 1]
    assert visited == list(range(73, 0, -1))


@pytest.mark.parametrize("error", [SecOperationDeadlineError, SecRequestLimitError])
def test_safe_prefix_holds_boundary_day_and_preserves_page_limit(
    store: Store, error: type[SecAccessError]
) -> None:
    reader = reader_for(
        [(1, 20, "6-K"), (2, 19, "6-K"), (3, 18, "6-K"), (4, 17, "6-K"), (5, 16, "6-K")],
        [(6, 18, "10-K"), (3, 18, "6-K")],
    )
    svc = service(reader, store)
    read = reader.historical_submissions.side_effect
    reader.historical_submissions.side_effect = error()
    first = svc.list_filings(QUERY)
    assert numbers(first) == [1, 2] and first.continuation_cursor
    reader.historical_submissions.side_effect = read
    resumed = svc.list_filings(
        QUERY.model_copy(update={"continuation_cursor": first.continuation_cursor})
    )
    assert numbers(resumed) == [6] and resumed.status == "more_available"
    assert (
        resumed.next_cursor
        and resumed.next_cursor.accession_number == resumed.items[-1].accession_number
    )
    last = svc.list_filings(QUERY.model_copy(update={"after": resumed.next_cursor}))
    assert numbers(last) == [3, 4, 5] and last.status == "complete"


@pytest.mark.parametrize("limit", [1, 2, 3, 4, 6, 10, 100])
def test_interrupted_and_uninterrupted_scans_return_identical_sequences(
    store: Store, limit: int
) -> None:
    reader = reader_for(
        [(1, 9, "6-K"), (2, 7, "6-K"), (3, 5, "6-K"), (4, 1, "10-K")],
        [(5, 8, "10-K"), (6, 6, "6-K"), (7, 3, "8-K")],
        [(8, 7, "10-K"), (2, 7, "6-K"), (9, 3, "6-K")],
        [(10, 5, "6-K"), (11, 4, "10-K"), (9, 3, "6-K")],
        [(12, 2, "6-K")],
    )
    svc = service(reader, store)
    expected = numbers(svc.list_filings(QUERY.model_copy(update={"limit": 100})))
    assert expected == [1, 5, 8, 2, 6, 10, 3, 11, 9, 12, 4]
    read = reader.historical_submissions.side_effect

    def bounded(file: SecHistoryFile, **_: object) -> object:
        if reader.historical_submissions.call_count > allowance:
            raise SecRequestLimitError()
        return read(file)

    reader.historical_submissions.side_effect = bounded
    base = QUERY.model_copy(update={"limit": limit})
    query = base
    actual: list[int] = []
    for _ in range(50):
        reader.historical_submissions.reset_mock()
        allowance = 1 if query.continuation_cursor else 0
        page = svc.list_filings(query)
        actual.extend(numbers(page))
        assert actual == expected[: len(actual)]
        if page.status == "complete":
            break
        query = base.model_copy(
            update={"continuation_cursor": page.continuation_cursor, "after": page.next_cursor}
        )
    else:
        pytest.fail("Search did not terminate")
    assert actual == expected


@pytest.mark.parametrize("further_match", [True, False])
def test_full_safe_page_does_not_promise_an_unknown_next_match(
    store: Store, further_match: bool
) -> None:
    reader = reader_for([(1, 5, "6-K")], [(2, 4, "10-K" if further_match else "8-K")])
    svc = service(reader, store)
    query = QUERY.model_copy(update={"limit": 1})
    read = reader.historical_submissions.side_effect
    reader.historical_submissions.side_effect = SecOperationDeadlineError()
    first = svc.list_filings(query)
    assert first.status == "incomplete" and numbers(first) == [1]
    assert first.next_cursor is None and first.continuation_cursor
    reader.historical_submissions.side_effect = read
    last = svc.list_filings(
        query.model_copy(update={"continuation_cursor": first.continuation_cursor})
    )
    assert last.status == "complete"
    assert numbers(last) == ([2] if further_match else [])


def test_checkpoint_rejects_impossible_page_counts(store: Store) -> None:
    _, token = interrupted(store)
    saved = store.adapter.load(token)
    assert saved.emitted_in_page == 1
    for emitted in (-1, saved.query.limit):
        with pytest.raises(ValidationError):
            type(saved).model_validate({**saved.model_dump(), "emitted_in_page": emitted})
