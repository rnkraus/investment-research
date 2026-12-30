"""Check with synthetic tables which earlier column labels may belong to a row."""

from time import perf_counter
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock
from uuid import UUID

import pytest
from pydantic import ValidationError

from investment_research.infrastructure.evidence.postgresql import (
    PostgresCanonicalEvidenceSourceReader,
)
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.processing.pdf_table_pairs import (
    PdfTablePair,
    TableMatch,
    closes_table,
    ends_with_open_table,
    has_table_row,
    lines_before_quote,
    match_table,
    names_columns,
    unclear_rows,
)
from investment_research.modules.processing.persistence import StructureBlockRow

LABELS = "Three Months Ended June 30,\n2031 2030"
HEADING = f"Statements of Operations\n{LABELS}\nGross sales 910 820\nOperating costs 432 401"
ROWS = "Net other items (12) 35\nTotal hours 77 78"
PROSE = "Orders grew because of new customers."


def label_text(chunk: str, match: TableMatch | None) -> str:
    assert match is not None
    return chunk[match.label_start : match.label_end]


@pytest.mark.parametrize("page", [4, 5, 6])
def test_rows_find_the_labels_from_the_same_page_or_two_pages_back(page: int) -> None:
    match = match_table([(3, PROSE), (4, HEADING)], page, ROWS)

    assert match is not None
    assert match.position == 1
    assert label_text(HEADING, match) == f"{LABELS}\n"
    assert match.rows_end == len(ROWS)
    assert match.lines_between == ""


def test_labels_more_than_two_pages_back_or_on_a_later_page_are_refused() -> None:
    assert match_table([(4, HEADING)], 7, ROWS) is None
    assert match_table([(4, HEADING)], 3, ROWS) is None


def test_text_and_rows_in_between_do_not_hide_the_labels() -> None:
    middle = f"Halden Works Inc.\n{ROWS}"
    match = match_table([(4, HEADING), (5, middle), (5, PROSE)], 6, f"Expenses:\n{ROWS}")

    assert match is not None
    assert match.position == 0
    # The lines above the row in its own chunk depend on the later quote.
    assert match.lines_between == f"Halden Works Inc.\n{PROSE}"


def test_the_nearest_heading_wins() -> None:
    later = HEADING.replace("June 30", "September 30")
    match = match_table([(4, HEADING), (5, later)], 5, ROWS)

    assert match is not None
    assert match.position == 1


def test_the_last_heading_of_a_chunk_wins() -> None:
    chunk = f"{HEADING}\nBalance Sheets\nJune 30, 2031 December 31, 2030\nCash 41 39"
    match = match_table([(4, chunk)], 5, ROWS)

    assert label_text(chunk, match) == "June 30, 2031 December 31, 2030\n"


def test_labels_of_a_narrow_column_are_kept_together() -> None:
    chunk = (
        "Statements of Operations\nThree Months Ended\nJune 30,\nSix Months Ended\nJune 30,\n"
        "2031 2030 2031 2030\nGross sales 910 820 1,790 1,640"
    )
    match = match_table([(4, chunk)], 5, "Net other items (12) 35 (20) 61")

    assert label_text(chunk, match) == chunk[chunk.index("Three") : chunk.index("Gross")]


@pytest.mark.parametrize(
    "earlier",
    [
        pytest.param([], id="nothing"),
        pytest.param([(4, PROSE)], id="no-heading"),
        pytest.param([(4, "Gross sales 910 820")], id="rows-without-heading"),
        pytest.param([(4, HEADING), (5, "Balance at December 31, 2030")], id="other-period"),
        pytest.param([(4, f"{HEADING}\nAs of December 31, 2030")], id="other-period-same-chunk"),
        pytest.param([(4, HEADING), (5, f"{PROSE}\n" * 60)], id="long-text"),
        pytest.param(
            [(4, HEADING.replace("910 820", "910 820 5").replace("432 401", "432 401 2"))],
            id="other-columns",
        ),
    ],
)
def test_a_doubtful_heading_is_refused(earlier: list[tuple[int, str]]) -> None:
    assert match_table(earlier, 5, ROWS) is None


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(PROSE, id="no-row"),
        pytest.param(f"{LABELS}\n{ROWS}", id="own-heading"),
        pytest.param(f"As of September 30, 2031\n\n\n\n\n\n{ROWS}", id="own-period"),
        pytest.param("Net other items (12) 35 7", id="other-columns"),
    ],
)
def test_a_chunk_without_continued_rows_is_refused(text: str) -> None:
    assert match_table([(4, HEADING)], 5, text) is None


@pytest.mark.parametrize(
    ("labels", "columns"),
    [
        pytest.param(
            "Three Months Ended\nJune\n30,\n2031\nMarch\n31,\n2031",
            ("Three Months Ended June 30, 2031", "Three Months Ended March 31, 2031"),
            id="one-word-per-line",
        ),
        pytest.param("June 30, December 31,\n2031 2030", None, id="last-lines-of-the-page"),
    ],
)
def test_labels_at_the_end_of_a_page_belong_to_the_rows_on_the_next_one(
    labels: str, columns: tuple[str, ...] | None
) -> None:
    chunk = f"{HEADING}\nBalance Sheets\n{labels}\n7 of 9"
    match = match_table([(4, chunk)], 5, ROWS)

    assert match is not None
    assert label_text(chunk, match).split() == labels.split()
    assert match.columns == (columns or ("June 30, 2031", "December 31, 2030"))
    assert match.lines_between == "7 of 9"


def test_labels_on_many_short_lines_reach_the_first_row() -> None:
    labels = "Three Months Ended\nSales by market\n% of total\nJune\n30,\n2031\nMarch\n31,\n2031\n"
    chunk = f"Balance Sheets\n{labels}Assets\nCurrent assets:\nCash 41 39"
    match = match_table([(4, chunk)], 5, ROWS)

    assert match is not None
    # Titles below the labels need no citation, but the evidence check sees them.
    assert label_text(chunk, match) == labels
    assert match.lines_between == "Assets\nCurrent assets:"
    assert match.columns == (
        "Three Months Ended June 30, 2031",
        "Three Months Ended March 31, 2031",
    )


def test_a_row_label_that_names_a_date_is_no_heading() -> None:
    label = "and outstanding 144 shares (as of March 31, 2031 issued 149 shares and"
    chunk = f"{HEADING}\n{label}\noutstanding 144 shares) 7 6"
    match = match_table([(4, chunk)], 5, f"{ROWS}\n{label}\nmore 1 2")

    assert match is not None
    assert label_text(chunk, match) == f"{LABELS}\n"
    assert match.rows_end > len(ROWS) + len(label)


@pytest.mark.parametrize(
    "heading",
    [
        pytest.param("June 30, 2031\nGross sales 910 820", id="one-label-for-two-columns"),
        pytest.param("2031 2030 2029\nGross sales 910 820", id="three-labels-for-two-columns"),
        pytest.param(
            "Sales grew in the three months ended June 30, 2031.\nGross sales 910 820", id="prose"
        ),
        pytest.param("June 30, 2031 and\nJune 30, 2031\nGross sales 910 820", id="same-twice"),
    ],
)
def test_labels_that_do_not_name_every_column_are_refused(heading: str) -> None:
    assert match_table([(4, heading)], 5, ROWS) is None


@pytest.mark.parametrize(
    ("text", "is_open", "closes", "names"),
    [
        (HEADING, True, True, True),
        (ROWS, False, False, False),
        (PROSE, False, False, False),
        ("Sales grew in the three months ended June 30, 2031.", False, True, False),
    ],
)
def test_a_chunk_shows_whether_its_labels_can_reach_later_rows(
    text: str, is_open: bool, closes: bool, names: bool
) -> None:
    assert ends_with_open_table(text) is is_open
    assert closes_table(text) is closes
    assert names_columns(text) is names


def test_rows_with_an_empty_cell_have_unclear_columns() -> None:
    text = f"Page 5\n{ROWS}\nInterest income 7\nMargin 4% \u2014%\nFees 1 2 3\nJune 30, 2031"

    assert unclear_rows(text, 2) == ("Page 5", "Interest income 7", "Fees 1 2 3")


def test_rows_below_a_following_heading_are_not_covered() -> None:
    text = f"{ROWS}\nAs of September 30, 2031\nCash 41 39"
    match = match_table([(4, HEADING)], 5, text)

    assert match is not None
    assert text[: match.rows_end] == f"{ROWS}\n"


def test_a_wrong_heading_can_pass_the_rule_and_therefore_shows_the_lines_between() -> None:
    """The rule cannot see that a list without a period starts something new."""
    match = match_table([(4, HEADING), (5, "Shares outstanding by class")], 5, ROWS)

    assert match is not None
    assert match.lines_between == "Shares outstanding by class"


def test_lines_before_a_quote_leave_out_rows_and_later_text() -> None:
    text = f"Page 5\n{ROWS}\nExpenses:\nRent 4 5\nNotes"

    assert lines_before_quote(text, text.index("Rent")) == "Page 5\nExpenses:"
    assert lines_before_quote(text, 0) == ""
    assert has_table_row(text)
    assert not has_table_row(PROSE)


def test_offsets_point_into_the_unchanged_text() -> None:
    chunk = f"\r\n  {HEADING.replace(chr(10), chr(13) + chr(10) + '  ')}"
    match = match_table([(4, chunk)], 5, f"\n\n{ROWS}\n\nJune 30, 2031\n")

    assert label_text(chunk, match).split() == LABELS.split()
    assert label_text(chunk, match).startswith("Three Months")


@pytest.mark.parametrize(
    "line", ["1 " * 50_000, "a 1 2 " * 17_000, "June " * 20_000, "$" * 100_000, "\n" * 100_000]
)
def test_hostile_text_stays_fast(line: str) -> None:
    started = perf_counter()
    match_table([(4, HEADING), (4, line)], 5, f"{line}\n{ROWS}")
    match_table([(4, line)] * 5, 5, ROWS)

    assert perf_counter() - started < 5


def test_a_pair_needs_an_ordered_label_range() -> None:
    values = {
        "heading_block_id": UUID(int=1),
        "rows_end": 5,
        "lines_between": "",
        "columns": ("2031",),
    }

    assert PdfTablePair.model_validate({**values, "label_start": 1, "label_end": 2})
    for start, end in ((2, 2), (3, 2), (-1, 2)):
        with pytest.raises(ValidationError):
            PdfTablePair.model_validate({**values, "label_start": start, "label_end": end})


def table_block(text: str, *, page: int | None = 5) -> StructureBlockRow:
    return cast(
        StructureBlockRow,
        SimpleNamespace(
            workspace_id=UUID(int=1),
            document_version_id=UUID(int=2),
            processing_run_id=UUID(int=3),
            source_locator_kind=SourceLocatorKind.PDF_PAGE
            if page
            else SourceLocatorKind.TEXT_PASSAGE,
            page_number=page,
            ordinal=7,
            text=text,
        ),
    )


def test_the_reader_locates_the_labels_in_the_original_blocks() -> None:
    session = Mock()
    session.execute.return_value.tuples.return_value.all.return_value = [
        (UUID(int=10), 3, PROSE),
        (UUID(int=11), 4, HEADING),
        (UUID(int=12), 5, "Halden Works Inc."),
    ]
    pair = PostgresCanonicalEvidenceSourceReader(session)._pdf_table_pair(table_block(ROWS))

    assert pair is not None
    assert pair.heading_block_id == UUID(int=11)
    assert HEADING[pair.label_start : pair.label_end] == f"{LABELS}\n"
    assert pair.lines_between == "Halden Works Inc."
    assert pair.columns == ("Three Months Ended June 30, 2031", "Three Months Ended June 30, 2030")
    session.execute.assert_called_once()


@pytest.mark.parametrize("block", [table_block(PROSE), table_block(ROWS, page=None)])
def test_the_reader_reads_nothing_for_a_block_without_pdf_rows(block: StructureBlockRow) -> None:
    session = Mock()

    assert PostgresCanonicalEvidenceSourceReader(session)._pdf_table_pair(block) is None
    session.execute.assert_not_called()
