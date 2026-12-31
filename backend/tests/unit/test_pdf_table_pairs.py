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
    TablePart,
    closes_table,
    ends_with_open_table,
    has_table_row,
    lines_above_row,
    match_table,
    names_columns,
    read_table_pair,
)
from investment_research.modules.processing.pdf_table_values import read_rows
from investment_research.modules.processing.persistence import StructureBlockRow
from investment_research.modules.processing.value_positions import value_ends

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

    rows = [row for row in read_rows(text, 2) if not row.values]
    assert [text[row.start : row.end] for row in rows] == [
        "Page 5",
        "Interest income 7",
        "Fees 1 2 3",
    ]


def test_a_forecast_range_is_no_row_of_an_earlier_table() -> None:
    heading = "Per share data Q1'31 Q4'30 Q1'30\nDiluted earnings $ 0.44 $ 0.45 $ 0.03"
    outlook = "Outlook\nRevenue: $3.4B - $3.8B\nDiluted earnings: $1.85 - $2.25"

    assert match_table([(4, heading)], 5, "Basic earnings $ 0.49 $ 0.51 $ 0.03") is not None
    assert match_table([(4, heading)], 5, outlook) is None
    assert not has_table_row(outlook)
    match = match_table([(4, heading), (5, outlook)], 5, "Basic earnings $ 0.49 $ 0.51 $ 0.03")
    assert match is not None
    assert "Diluted earnings: $1.85 - $2.25" in match.lines_between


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

    assert lines_above_row(text, text.index("Rent")) == "Page 5\nExpenses:"
    assert lines_above_row(text, 0) == ""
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


HEAD = f"Statements of Operations\n(in millions)\n{LABELS}"
UNIT = "(in millions)"


def part(page: int, *rows: tuple[str, tuple[int, ...]]) -> TablePart:
    text = "\n".join(line for line, _ in rows)
    edges = tuple(edge for _, each in rows for edge in each)
    assert len(edges) == len(value_ends(text))
    return TablePart(UUID(int=page), page, text, edges)


def heading_part(edges: tuple[int, int] = (6_000, 8_000), head: str = HEAD) -> TablePart:
    return part(4, (head, (0,) * len(value_ends(head))), ("Gross sales 910 820", edges))


OWN = part(5, ("Operating costs 432 401", (6_000, 8_000)), ("Taxes \u2014 7", (6_010, 8_000)))


def test_columns_that_stand_below_each_other_make_a_checked_pair_with_its_unit() -> None:
    middle = part(
        4,
        ("Halden Works Inc.", ()),
        ("Impairment \u2014 (30)", (6_000, 8_000)),
        ("\u2014% 3%", (6_000, 8_000)),
    )
    heading = heading_part()
    pair = read_table_pair([heading, middle], OWN)

    assert pair is not None and pair.checked_columns
    assert pair.unit_start is not None
    assert heading.text[pair.unit_start : pair.unit_end] == UNIT
    # Lines whose values stand in the columns are rows, also with one amount or without a label.
    assert pair.lines_between == "Halden Works Inc."
    assert [(row.label, row.values) for row in pair.rows] == [
        ("Operating costs", ("432", "401")),
        ("Taxes", ("\u2014", "7")),
    ]


def test_other_columns_on_the_earlier_page_refuse_the_pair() -> None:
    shifted = heading_part((6_500, 8_500))

    assert read_table_pair([shifted], OWN) is None
    # Without known positions the text rule alone decides, as before, and there is no unit.
    unknown = read_table_pair([shifted._replace(edges=None)], OWN)
    assert unknown is not None and not unknown.checked_columns
    assert unknown.unit_start is None


def words(own: TablePart, *placed: tuple[str, int, int]) -> TablePart:
    return own._replace(words=tuple((own.text.index(text), a, b) for text, a, b in placed))


ROW = ("Operating costs 432 401", (6_000, 8_000))
NEXT = ("Rent 21 19", (6_000, 8_000))
NAMES = (("Group", 5_500, 6_000), ("Parent", 7_400, 8_000))


def test_other_column_names_above_the_first_row_refuse_the_pair() -> None:
    own = part(5, ("Results by entity", ()), ("Group Parent", ()), ROW)

    assert read_table_pair([heading_part()], words(own, *NAMES)) is None
    # Without the printed position of the words, only a later check can see the other table.
    assert read_table_pair([heading_part()], own) is not None


def test_other_column_names_on_two_lines_or_beside_a_label_count_too() -> None:
    lines = part(5, ("Group", ()), ("Parent", ()), ROW)
    label = part(5, ("Entity Group Parent", ()), ROW)

    assert read_table_pair([heading_part()], words(lines, *NAMES)) is None
    assert read_table_pair([heading_part()], words(label, *NAMES)) is None


def test_rows_above_other_column_names_keep_the_heading() -> None:
    own = words(part(5, ROW, ("Results by entity", ()), ("Group Parent", ()), NEXT), *NAMES)
    pair = read_table_pair([heading_part()], own)

    assert pair is not None and pair.checked_columns
    assert own.text[pair.rows_end :].startswith("Group Parent")
    assert [row.label for row in pair.rows] == ["Operating costs"]


def test_the_columns_of_the_next_table_do_not_hide_the_rows_above_its_names() -> None:
    later = [(f"Rent {letter} 21 19", (5_800, 7_700)) for letter in "abc"]
    own = words(part(5, ROW, ("Group Parent", ()), *later), *NAMES)
    pair = read_table_pair([heading_part()], own)

    assert pair is not None and pair.checked_columns
    assert [row.values for row in pair.rows] == [("432", "401")]


@pytest.mark.parametrize("behind", [True, False])
def test_other_column_names_between_heading_and_rows_refuse_the_pair(behind: bool) -> None:
    names = part(4, ("Group Parent", ()))
    if behind:
        assert read_table_pair([heading_part(), words(names, *NAMES)], part(5, ROW)) is None
    heading = heading_part(head=f"Group Parent\n{HEAD}")
    # Names above the labels belong to an earlier table.
    assert read_table_pair([words(heading, *NAMES)], part(5, ROW)) is not None


@pytest.mark.parametrize(
    ("line", "placed"),
    [
        ("Results by entity", (("Results", 1_000, 2_500),)),
        ("Notes Page", (("Notes", 5_500, 6_000), ("Page", 9_000, 9_400))),
        ("Growth NM n/a", (("NM", 5_700, 6_000), ("n/a", 7_700, 8_000))),
        ("Margin (12) bps 3 bps", (("(12)", 5_400, 6_000), ("3 bps", 7_400, 8_000))),
    ],
)
def test_titles_and_values_in_words_are_no_column_names(
    line: str, placed: tuple[tuple[str, int, int], ...]
) -> None:
    own = part(5, (line, (5_700, 7_700) if "bps" in line else ()), ROW)

    assert read_table_pair([heading_part()], words(own, *placed)) is not None


def test_labels_without_rows_of_their_own_cannot_be_checked() -> None:
    pair = read_table_pair([part(4, (HEAD, (0,) * len(value_ends(HEAD))))], OWN)

    assert pair is not None and not pair.checked_columns and pair.unit_start is None


@pytest.mark.parametrize(
    "head",
    [
        f"Statements of Operations\n{LABELS}",
        f"(in thousands)\n{HEAD}",
        f"{UNIT}\nCash 1 2\nStatements of Operations\n{LABELS}",
        f"{UNIT}\n{'Note\n' * 6}{LABELS}",
        f"Amounts are stated in millions of dollars.\n{LABELS}",
    ],
)
def test_a_unit_that_is_missing_doubled_or_far_away_does_not_count(head: str) -> None:
    pair = read_table_pair([heading_part(head=head)], OWN)

    assert pair is not None and pair.checked_columns and pair.unit_start is None


@pytest.mark.parametrize(("above", "found"), [(True, False), (False, True)])
def test_a_later_unit_replaces_the_one_at_the_head(above: bool, found: bool) -> None:
    unit = ("(in thousands)", ())
    row = ("Operating costs 432 401", (6_000, 8_000))
    # Below the last row, the unit belongs to the next table.
    pair = read_table_pair([heading_part()], part(5, *((unit, row) if above else (row, unit))))

    assert pair is not None and (pair.unit_start is not None) is found


def test_a_pair_needs_complete_rows_and_checked_columns_for_a_unit() -> None:
    values = {
        "heading_block_id": UUID(int=1),
        "label_start": 0,
        "label_end": 1,
        "rows_end": 5,
        "lines_between": "",
        "columns": ("2031",),
    }
    row = {"start": 0, "end": 3, "label": "Cash", "values": ("1", "2")}
    for change in ({"rows": (row,)}, {"unit_start": 0, "unit_end": 3}, {"unit_start": 0}):
        with pytest.raises(ValidationError):
            PdfTablePair.model_validate(values | change)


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
            id=UUID(int=13),
            value_edges=None,
            word_spans=None,
        ),
    )


def test_the_reader_locates_the_labels_in_the_original_blocks() -> None:
    session = Mock()
    session.execute.return_value.tuples.return_value.all.return_value = [
        (UUID(int=10), 3, PROSE, None, None),
        (UUID(int=11), 4, HEADING, None, None),
        (UUID(int=12), 5, "Halden Works Inc.", None, None),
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
