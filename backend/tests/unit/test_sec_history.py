"""Offline historical discovery through the shared SEC adapter."""

import json
from datetime import date
from unittest.mock import Mock

import pytest

from investment_research.infrastructure.sec_issuer_cache import RedisIssuerCache
from investment_research.modules.sec import SecAccessError, SecHttpError, SecMetadataReader
from investment_research.modules.sec.contracts import (
    SecFilingQuery,
    SecHistoryBatch,
    SecHistoryFile,
)
from investment_research.modules.sec.filings import iter_filing_batches
from investment_research.modules.sec.submissions import parse_historical_filings, parse_submissions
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


LEGACY_FILE = SecHistoryFile(
    cik=CIK, number=1, filing_from=date(1999, 3, 1), filing_to=date(2000, 3, 1), filing_count=2
)


def legacy_columns(primary: object) -> dict[str, object]:
    """Synthetic mixed history matching the NVDA and ES empty filename cases."""
    return {
        "form": ["10-K", "10-K"],
        "filingDate": ["2000-03-01", "1999-03-01"],
        "accessionNumber": ["0000000077-00-000002", "0000000077-99-000001"],
        "primaryDocument": ["annual.htm", primary],
    }


def test_empty_historical_filename_preserves_both_filings() -> None:
    rows = parse_historical_filings(legacy_columns(""), LEGACY_FILE)
    assert [(row.accession_number, row.primary_document) for row in rows] == [
        ("0000000077-00-000002", "annual.htm"),
        ("0000000077-99-000001", None),
    ]


def test_missing_historical_filename_blocks_direct_index_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = Scenario(monkeypatch)
    available, missing = parse_historical_filings(legacy_columns(""), LEGACY_FILE)
    assert available.is_selectable
    assert not missing.is_selectable
    with pytest.raises(SecAccessError, match="without a primary document"):
        case.client.filing_documents(missing)
    case.factory.assert_not_called()
    case.reserve.assert_not_called()


@pytest.mark.parametrize("invalid", [None, " ", "../annual.htm", "folder/annual.htm"])
def test_invalid_historical_filename_still_rejects_batch(invalid: object) -> None:
    with pytest.raises(SecAccessError):
        parse_historical_filings(legacy_columns(invalid), LEGACY_FILE)


def columns(index: int, year: int = 2024) -> dict[str, object]:
    return {
        "form": ["6-K"],
        "filingDate": [f"{year}-03-01"],
        "accessionNumber": [f"0000000077-24-{index:06d}"],
        "primaryDocument": ["report.htm"],
    }


def snapshot(*entries: object) -> dict[str, object]:
    return {"cik": CIK, "filings": {"recent": columns(1), "files": list(entries)}}


def batch(data: dict[str, object], file: SecHistoryFile = FILE) -> SecHistoryBatch:
    return SecHistoryBatch(file, parse_historical_filings(data, file))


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
    reader.submissions.return_value = parse_submissions(snapshot(older, ENTRY, overlap, ENTRY), CIK)
    reader.historical_submissions.side_effect = [
        batch(data, file)
        for data, file in zip(
            [columns(2), columns(2), columns(3, 2023)],
            reader.submissions.return_value.history_files,
            strict=True,
        )
    ]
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
    reader.submissions.return_value = parse_submissions(snapshot(ENTRY), CIK)
    reader.historical_submissions.return_value = batch(columns(1))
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
    assert not case.fields


def test_conflicting_manifest_or_filing_is_an_error() -> None:
    with pytest.raises(SecAccessError, match="Conflicting"):
        parse_submissions(snapshot(ENTRY, {**ENTRY, "filingCount": 2}), CIK)
    reader = Mock(spec=SecMetadataReader)
    reader.submissions.return_value = parse_submissions(snapshot(ENTRY), CIK)
    reader.historical_submissions.return_value = batch({**columns(1), "form": ["10-Q"]})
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
    assert not case.fields


def test_history_retry_target_and_cache_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    case = Scenario(monkeypatch)
    conn = connection(columns(2))
    case.factory.side_effect = [connection(snapshot(ENTRY)), reply(503), conn]
    generation = case.client.submissions(CIK).generation
    assert generation
    assert case.client.historical_submissions(FILE, generation=generation) == batch(columns(2))
    assert case.reserve.call_count == 3
    assert case.waits == [1]
    assert case.factory.call_args.args[0] == "data.sec.gov"
    assert conn.request.call_args.args == ("GET", "/submissions/CIK0000000042-submissions-001.json")
    cache = RedisIssuerCache(case.redis)
    assert case.client.historical_submissions(FILE, generation=generation) == batch(columns(2))
    assert case.factory.call_count == 3
    for changes in ({"number": 17}, {"cik": "58"}, {"filing_from": date(2024, 1, 1)}):
        other = SecHistoryFile.model_validate({**FILE.model_dump(), **changes})
        assert cache.read(other.cik, other, generation)[1] is None
    assert cache.read("0000000043")[1] is None


def test_failed_history_does_not_signal_end_of_results(monkeypatch: pytest.MonkeyPatch) -> None:
    case = Scenario(monkeypatch)
    case.factory.side_effect = [connection(snapshot(ENTRY)), reply(404)]
    batches = iter_filing_batches(case.client, QUERY)
    assert len(next(batches)) == 1
    with pytest.raises(SecHttpError) as error:
        next(batches)
    assert error.value.status == 404
    assert list(case.fields) == [(CIK, "recent")]
