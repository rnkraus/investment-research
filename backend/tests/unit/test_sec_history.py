"""Offline historical discovery through the shared SEC adapter."""

import json
from datetime import date
from unittest.mock import Mock

import pytest

from investment_research.infrastructure.sec_cache import SecMetadataCache
from investment_research.modules.sec import SecAccessError, SecHttpError, SecMetadataReader
from investment_research.modules.sec.contracts import SecFilingQuery, SecHistoryFile
from investment_research.modules.sec.filings import iter_filing_batches
from investment_research.modules.sec.submissions import parse_submissions
from tests.unit.test_sec_http import respond
from tests.unit.test_sec_retries import Scenario, reply

CIK = "0000000042"
QUERY = SecFilingQuery(cik=CIK)
DAY = date(2024, 3, 1)
FILE = SecHistoryFile(cik=CIK, number=1, filing_from=DAY, filing_to=DAY, filing_count=1)
ENTRY = {
    "name": "CIK0000000042-submissions-001.json",
    "filingFrom": "2024-03-01",
    "filingTo": "2024-03-01",
    "filingCount": 1,
}


def columns(index: int, year: int = 2024) -> dict[str, object]:
    return {
        "form": ["6-K"],
        "filingDate": [f"{year}-03-01"],
        "accessionNumber": [f"0000000077-24-{index:06d}"],
        "primaryDocument": ["report.htm"],
    }


def snapshot(*entries: object) -> dict[str, object]:
    return {"cik": CIK, "filings": {"recent": columns(1), "files": list(entries)}}


def connection(payload: object) -> Mock:
    conn = Mock()
    respond(conn, json.dumps(payload).encode(), b"Content-Type: application/json\r\n")
    return conn


def test_lazy_newest_first_and_deduplication_across_overlapping_files() -> None:
    reader = Mock(spec=SecMetadataReader)
    older = {
        **ENTRY,
        "name": "CIK0000000042-submissions-002.json",
        "filingFrom": "2023-01-01",
        "filingTo": "2024-02-29",
    }
    overlap = {
        **ENTRY,
        "name": "CIK0000000042-submissions-003.json",
        "filingFrom": "2023-01-01",
        "filingTo": "2024-04-01",
    }
    reader.submissions.return_value = snapshot(older, ENTRY, overlap, ENTRY)
    reader.historical_submissions.side_effect = [columns(2), columns(2), columns(3, 2023)]
    batches = iter_filing_batches(reader, QUERY)
    reader.submissions.assert_not_called()
    assert next(batches)[0].accession_number.endswith("000001")
    reader.historical_submissions.assert_not_called()
    assert next(batches)[0].accession_number.endswith("000002")
    assert reader.historical_submissions.call_count == 1
    assert next(batches) == ()
    assert next(batches)[0].filing_date.year == 2023
    assert list(batches) == []
    assert [c.args[0].number for c in reader.historical_submissions.call_args_list] == [3, 1, 2]


@pytest.mark.parametrize(
    ("start", "end", "loads"),
    [(DAY, DAY, 1), (date(2024, 3, 2), None, 0), (None, date(2024, 2, 29), 0)],
)
def test_inclusive_file_pruning(start: date | None, end: date | None, loads: int) -> None:
    reader = Mock(spec=SecMetadataReader)
    reader.submissions.return_value = snapshot(ENTRY)
    reader.historical_submissions.return_value = columns(1)
    query = SecFilingQuery(cik=CIK, filed_from=start, filed_to=end)
    batches = list(iter_filing_batches(reader, query))
    assert len(batches) == 1 + loads
    assert sum(map(len, batches)) == 1
    assert reader.historical_submissions.call_count == loads


@pytest.mark.parametrize(
    "bad",
    [
        {"name": "CIK0000000043-submissions-001.json"},
        {"name": "../CIK0000000042-submissions-001.json"},
        {"name": "CIK0000000042-submissions-001.json?x"},
        {"name": "CIK0000000042-submissions-000.json"},
        {"name": "https://example.org/a.json"},
        {"filingFrom": "2024-03-02"},
        {"filingCount": True},
        {"filingCount": 0},
        {"filingTo": None},
    ],
)
def test_bad_manifest_rejected_before_cache_or_history_request(
    monkeypatch: pytest.MonkeyPatch, bad: dict[str, object]
) -> None:
    case = Scenario(monkeypatch)
    case.factory.return_value = connection(snapshot({**ENTRY, **bad}))
    with pytest.raises(SecAccessError):
        list(iter_filing_batches(case.client, QUERY))
    case.factory.assert_called_once()
    case.redis.setex.assert_not_called()


def test_conflicting_manifest_or_filing_is_an_error() -> None:
    with pytest.raises(SecAccessError, match="Conflicting"):
        parse_submissions(snapshot(ENTRY, {**ENTRY, "filingCount": 2}), CIK)
    reader = Mock(spec=SecMetadataReader)
    reader.submissions.return_value = snapshot(ENTRY)
    reader.historical_submissions.return_value = {**columns(1), "form": ["10-Q"]}
    with pytest.raises(SecAccessError, match="Conflicting"):
        list(iter_filing_batches(reader, QUERY))


@pytest.mark.parametrize(
    "bad",
    [
        columns(1, 2023),
        {**columns(1), "form": []},
        {**columns(1), "primaryDocument": ["../report.htm"]},
        {key: [] for key in columns(1)},
    ],
)
def test_invalid_history_not_cached(
    monkeypatch: pytest.MonkeyPatch, bad: dict[str, object]
) -> None:
    case = Scenario(monkeypatch)
    case.factory.return_value = connection(bad)
    with pytest.raises(SecAccessError):
        case.client.historical_submissions(FILE)
    case.redis.setex.assert_not_called()


def test_history_retry_target_and_cache_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    case = Scenario(monkeypatch)
    conn = connection(columns(2))
    case.factory.side_effect = [reply(503), conn]
    assert case.client.historical_submissions(FILE) == columns(2)
    assert case.redis.set.call_count == 2
    assert case.waits == [1]
    assert case.factory.call_args.args[0] == "data.sec.gov"
    assert conn.request.call_args.args == ("GET", "/submissions/CIK0000000042-submissions-001.json")
    key, ttl, raw = case.redis.setex.call_args.args
    assert ttl == 900
    case.redis.getrange.return_value = raw
    assert case.client.historical_submissions(FILE) == columns(2)
    assert case.factory.call_count == 2
    for changes in ({"number": 17}, {"cik": "58"}, {"filing_from": date(2024, 1, 1)}):
        other = SecHistoryFile.model_validate({**FILE.model_dump(), **changes})
        cache = SecMetadataCache(case.redis, other.cik, other)
        assert cache.key == key
        assert cache.read() is None
    current = SecMetadataCache(case.redis, "0000000043")
    assert current.key == key
    assert current.read() is None


def test_failed_history_does_not_signal_end_of_results(monkeypatch: pytest.MonkeyPatch) -> None:
    case = Scenario(monkeypatch)
    case.factory.side_effect = [connection(snapshot(ENTRY)), reply(404)]
    batches = iter_filing_batches(case.client, QUERY)
    assert len(next(batches)) == 1
    with pytest.raises(SecHttpError) as error:
        next(batches)
    assert error.value.status == 404
    case.redis.setex.assert_called_once()
