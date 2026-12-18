"""Synthetic EDGAR submissions, including mixed forms and invalid cache entries."""

import json
from datetime import UTC, date, datetime
from unittest.mock import Mock

import pytest
from redis import Redis

from investment_research.infrastructure.sec_cache import SecMetadataCache
from investment_research.modules.sec import SecAccessError
from investment_research.modules.sec.submissions import parse_recent_filings

CIK = "0000000042"


def snapshot(*forms: str, **overrides: object) -> dict[str, object]:
    rows = range(1, len(forms) + 1)
    columns = {
        "form": list(forms),
        "accessionNumber": [f"0000000077-26-{i:06d}" for i in rows],
        "filingDate": [f"2026-03-{i:02d}" for i in rows],
        "primaryDocument": [f"report{i}.htm" for i in rows],
        **overrides,
    }
    return {"cik": CIK, "filings": {"recent": columns}}


def test_mixed_forms_preserve_source_indices_and_order() -> None:
    data = snapshot("6-K", "4", "10-Q", "6-K/A", "10-K", "8-K", "20-F", extra=list(range(7)))
    filings = parse_recent_filings(data, "42")
    assert [row.form for row in filings] == ["6-K", "10-Q", "10-K", "8-K", "20-F"]
    for row, index in zip(filings, (1, 3, 5, 6, 7), strict=True):
        assert row.cik == CIK
        assert row.accession_number == f"0000000077-26-{index:06d}"
        assert row.primary_document == f"report{index}.htm"
        assert row.filing_date == date(2026, 3, index)
        assert row.report_date is None
        assert row.acceptance_datetime is None
        assert row.primary_document_description is None


def test_optional_columns_are_independent() -> None:
    data = snapshot(
        "6-K",
        "20-F",
        "8-K",
        reportDate=["", "2025-12-31", None],
        acceptanceDateTime=[None, "2026-03-02T13:45:00.123Z", "2026-03-03T08:45:00-05:00"],
        primaryDocDescription=["", "Annual report", None],
    )
    first, second, third = parse_recent_filings(data, CIK)
    assert first.report_date is None
    assert first.acceptance_datetime is None
    assert first.primary_document_description is None
    assert second.report_date == date(2025, 12, 31)
    assert second.acceptance_datetime == datetime(2026, 3, 2, 13, 45, 0, 123000, tzinfo=UTC)
    assert second.primary_document_description == "Annual report"
    assert third.report_date is None
    assert third.primary_document_description is None
    assert third.acceptance_datetime == datetime(2026, 3, 3, 13, 45, tzinfo=UTC)


def test_empty_or_out_of_scope() -> None:
    assert parse_recent_filings(snapshot(), CIK) == ()
    assert parse_recent_filings(snapshot("10-K/A", "S-1"), CIK) == ()


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"cik": CIK},
        {"cik": CIK, "filings": {"recent": []}},
        {**snapshot("6-K"), "cik": "0000000043"},
    ],
)
def test_invalid_envelope(data: dict[str, object]) -> None:
    with pytest.raises(SecAccessError):
        parse_recent_filings(data, CIK)


@pytest.mark.parametrize(
    "invalid",
    [
        {"form": "6-K"},
        {"form": ["6-K", None]},
        {"form": ["6-K", " 6-K"]},
        {"extra": [1]},
        {"reportDate": []},
        {"primaryDocument": None},
        {"primaryDocument": ["report.htm", ""]},
        {"primaryDocument": ["report.htm", None]},
        {"accessionNumber": ["0000000077-26-000001", "invalid"]},
        {"filingDate": ["2026-03-01", "2026-02-29"]},
        {"filingDate": ["2026-03-01", "20260302"]},
        {"reportDate": [None, False]},
        {"acceptanceDateTime": ["", "2026-03-01T10:00:00"]},
        {"acceptanceDateTime": ["", "2026-03-01T10:00:00+05:70"]},
        {"primaryDocDescription": [None, 42]},
        {"primaryDocument": ["report.htm", "../invalid.htm"]},
    ],
)
def test_bad_row_or_column_rejects_snapshot(invalid: dict[str, object]) -> None:
    with pytest.raises(SecAccessError):
        parse_recent_filings(snapshot("6-K", "10-Q", **invalid), CIK)


def test_invalid_filing_is_neither_cached_nor_reused() -> None:
    redis = Mock(spec=Redis)
    cache = SecMetadataCache(redis, CIK)
    bad = snapshot("6-K", primaryDocument=["../invalid.htm"])
    redis.getrange.return_value = json.dumps(bad).encode()
    assert cache.read() is None
    with pytest.raises(SecAccessError) as error:
        cache.write(bad)
    assert "invalid.htm" not in str(error.value)
    redis.setex.assert_not_called()
    valid = snapshot("6-K")
    cache.write(valid)
    redis.getrange.return_value = redis.setex.call_args.args[2]
    assert cache.read() == valid


@pytest.mark.parametrize("value", ["0000320193", "320193", 320193])
def test_equivalent_issuer_formats_survive_cache_round_trip(value: object) -> None:
    data = {**snapshot("10-Q"), "cik": value}
    redis = Mock(spec=Redis)
    cache = SecMetadataCache(redis, "0000320193")
    (filing,) = parse_recent_filings(data, "320193")
    assert filing.cik == "0000320193"
    cache.write(data)
    redis.getrange.return_value = redis.setex.call_args.args[2]
    assert cache.read() == data


@pytest.mark.parametrize(
    "issuer",
    [{}, {"cik": "320194"}, {"cik": None}, {"cik": "abc"}, {"cik": True}, {"cik": 0}],
)
def test_invalid_or_foreign_issuer_is_not_cached(issuer: dict[str, object]) -> None:
    data = {"filings": snapshot("10-Q")["filings"], **issuer}
    redis = Mock(spec=Redis)
    cache = SecMetadataCache(redis, "0000320193")
    with pytest.raises(SecAccessError):
        parse_recent_filings(data, "320193")
    with pytest.raises(SecAccessError):
        cache.write(data)
    redis.setex.assert_not_called()
    redis.getrange.return_value = json.dumps(data).encode()
    assert cache.read() is None
