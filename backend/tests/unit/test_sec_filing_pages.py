"""Page through synthetic recent and historical filings without live access."""

from datetime import date
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from investment_research.modules.sec import SecHttpError, SecMetadataReader
from investment_research.modules.sec.contracts import SecFilingPage, SecFilingQuery
from investment_research.modules.sec.filings import list_filings
from investment_research.modules.sec.submissions import parse_submissions
from tests.unit.test_sec_history import CIK, batch

Row = tuple[int, int, str]


def reader_for(recent: list[Row], *history: list[Row]) -> Mock:
    def columns(rows: list[Row]) -> dict[str, object]:
        return {
            "form": [form for _, _, form in rows],
            "accessionNumber": [f"0000000077-26-{number:06d}" for number, _, _ in rows],
            "primaryDocument": ["report.htm"] * len(rows),
            "filingDate": [date(2026, 3, day).isoformat() for _, day, _ in rows],
            "reportDate": ["2025-12-31"] * len(rows),
        }

    files = []
    for index, rows in enumerate(history, 1):
        days = [day for _, day, _ in rows]
        files.append(
            {
                "name": f"CIK{CIK}-submissions-{index:03d}.json",
                "filingCount": len(rows),
                "filingFrom": date(2026, 3, min(days)).isoformat(),
                "filingTo": date(2026, 3, max(days)).isoformat(),
            }
        )
    reader = Mock(spec=SecMetadataReader)
    reader.submissions.return_value = parse_submissions(
        {
            "cik": CIK,
            "filings": {"recent": columns(recent), "files": files},
        },
        CIK,
    )
    reader.historical_submissions.side_effect = lambda file, **_: batch(
        columns(history[file.number - 1]), file
    )
    return reader


def numbers(page: SecFilingPage) -> list[int]:
    return [int(row.accession_number[-6:]) for row in page.items]


def test_inclusive_filing_dates_and_form_union_across_sources() -> None:
    reader = reader_for(
        [(1, 5, "6-K"), (2, 4, "20-F"), (3, 3, "10-Q")],
        [(4, 2, "6-K"), (5, 1, "20-F"), (6, 3, "6-K")],
    )
    query = SecFilingQuery(
        cik=CIK, forms=("6-K", "20-F"), filed_from=date(2026, 3, 2), filed_to=date(2026, 3, 4)
    )
    page = list_filings(reader, query)
    assert numbers(page) == [2, 6, 4]
    assert page.next_cursor is None


@pytest.mark.parametrize("limit", [1, 2, 3, 5, 6, 100])
def test_all_pages_match_global_order_with_ties_and_duplicates(limit: int) -> None:
    reader = reader_for(
        [(1, 4, "10-K"), (2, 5, "6-K"), (3, 3, "8-K")],
        [(4, 4, "20-F"), (1, 4, "10-K"), (5, 2, "10-Q")],
        [(6, 4, "6-K"), (4, 4, "20-F")],
    )
    after = None
    result: list[int] = []
    for _ in range(6):
        page = list_filings(reader, SecFilingQuery(cik=CIK, limit=limit, after=after))
        assert 0 < len(page.items) <= limit
        result.extend(numbers(page))
        after = page.next_cursor
        if after is None:
            break
        assert len(page.items) == limit
        assert after.accession_number == page.items[-1].accession_number
    assert after is None
    assert result == [2, 6, 4, 1, 3, 5]


def test_no_cursor_for_exact_page_even_with_empty_or_excluded_history() -> None:
    reader = reader_for([(1, 4, "6-K")], [(1, 4, "6-K")], [(2, 3, "8-K")])
    page = list_filings(reader, SecFilingQuery(cik=CIK, forms=("6-K",), limit=1))
    assert numbers(page) == [1]
    assert page.next_cursor is None
    assert list_filings(reader, SecFilingQuery(cik=CIK, forms=("10-Q",))) == SecFilingPage(items=())


def test_stop_before_older_files_and_skip_newer_files_on_continuation() -> None:
    reader = reader_for(
        [(1, 6, "6-K"), (2, 5, "6-K")],
        [(3, 4, "6-K")],
        [(4, 3, "6-K"), (5, 2, "6-K")],
        [(6, 1, "6-K")],
    )
    first = list_filings(reader, SecFilingQuery(cik=CIK, limit=1))
    reader.historical_submissions.assert_not_called()
    second = list_filings(reader, SecFilingQuery(cik=CIK, limit=3, after=first.next_cursor))
    assert numbers(second) == [2, 3, 4]
    assert reader.historical_submissions.call_count == 2
    reader.historical_submissions.reset_mock()
    last = list_filings(reader, SecFilingQuery(cik=CIK, after=second.next_cursor))
    assert numbers(last) == [5, 6]
    assert [c.args[0].number for c in reader.historical_submissions.call_args_list] == [2, 3]


def test_cursor_is_filter_bound_and_stable_across_newer_insertions() -> None:
    reader = reader_for([(1, 4, "6-K"), (2, 3, "20-F")])
    query = SecFilingQuery(cik=CIK, forms=("6-K", "20-F"), limit=1)
    first = list_filings(reader, query)
    assert first.next_cursor is not None
    assert SecFilingPage.model_validate_json(first.model_dump_json()) == first
    updated = reader_for([(3, 5, "6-K"), (2, 3, "20-F"), (1, 4, "6-K")])
    next_query = SecFilingQuery(cik="42", forms=("20-F", "6-K"), after=first.next_cursor)
    assert numbers(list_filings(updated, next_query)) == [2]
    for changes in (
        {"cik": "43"},
        {"forms": ("6-K",)},
        {"filed_from": date(2026, 3, 1)},
        {"filed_to": date(2026, 3, 5)},
    ):
        with pytest.raises(ValidationError):
            SecFilingQuery.model_validate(
                {**query.model_dump(), **changes, "after": first.next_cursor}
            )


def test_failure_while_checking_next_match_is_not_exhaustion() -> None:
    reader = reader_for([(1, 4, "6-K")], [(2, 3, "6-K")])
    reader.historical_submissions.side_effect = SecHttpError(503)
    with pytest.raises(SecHttpError):
        list_filings(reader, SecFilingQuery(cik=CIK, limit=1))
