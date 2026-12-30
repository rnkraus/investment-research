"""Check with synthetic positions how printed edges decide the column of a value."""

from collections import Counter
from time import perf_counter

import pytest
from pydantic import ValidationError

from investment_research.infrastructure.parsing.media import (
    _split_visible_source,
    _with_positions,
)
from investment_research.infrastructure.parsing.pdfium_text import (
    PageText,
    Region,
    value_edges,
    word_spans,
)
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.processing.contracts import ParsedBlockV2, ParsedPage
from investment_research.modules.processing.value_positions import (
    UNKNOWN_EDGE,
    assign_columns,
    column_edges,
    column_of_words,
    same_columns,
    value_ends,
)

COLUMNS = (5_000, 6_000, 7_000)


def test_every_number_and_every_dash_for_an_empty_cell_has_one_position() -> None:
    text = "Non-GAAP items (1) $ (1,234.5) \u2014 -3 12%, 7."
    ends = value_ends(text)

    assert [text[end - 1] for end in ends] == ["1", "5", "\u2014", "3", "2", "7"]
    assert value_ends("year-end results") == []


def test_columns_need_complete_rows_and_a_clear_distance() -> None:
    rows = [COLUMNS, (5_010, 6_000, 7_000), (4_000, UNKNOWN_EDGE, 7_000)]

    assert column_edges(rows) == COLUMNS
    assert column_edges([]) is None
    assert column_edges([(UNKNOWN_EDGE, 6_000)]) is None
    assert column_edges([(6_000, 6_150)]) is None
    assert column_edges([(7_000, 6_000)]) is None


@pytest.mark.parametrize(
    ("other", "same"),
    [((5_050, 5_990, 7_000), True), ((5_000, 6_101, 7_000), False), ((5_000, 6_000), False)],
)
def test_two_table_parts_must_stand_exactly_below_each_other(
    other: tuple[int, ...], same: bool
) -> None:
    assert same_columns(COLUMNS, other) is same


@pytest.mark.parametrize(
    ("edges", "found"),
    [
        ((5_000, 6_000, 7_000), (0, 1, 2)),
        ((5_000, 7_100), (0, 2)),
        ((6_000,), (1,)),
        ((5_500, 7_000), None),
        ((5_000, 5_020), None),
        ((UNKNOWN_EDGE, 7_000), None),
    ],
)
def test_a_value_needs_one_near_column(
    edges: tuple[int, ...], found: tuple[int, ...] | None
) -> None:
    assert assign_columns(edges, COLUMNS) == found


def test_edges_come_from_the_displayed_character_and_stay_unknown_without_one() -> None:
    text = "A 12 (3)"
    regions = {3: Region(0.4, 0.1, 0.45, 0.2)}
    page = PageText(text, tuple(range(len(text))), regions, 0, 0, Counter())

    assert value_edges(page) == (4_500, UNKNOWN_EDGE)


def placed(*lines: tuple[str, float]) -> PageText:
    """Print every line from a left edge with a fixed width. Spaces have no region."""
    text = "\n".join(line for line, _ in lines)
    regions = {}
    offset = 0
    for line, left in lines:
        for index, letter in enumerate(line):
            if letter != " ":
                start = left + index / 100
                regions[offset + index] = Region(start, 0.1, start + 0.01, 0.2)
        offset += len(line) + 1
    return PageText(text, tuple(range(len(text))), regions, 0, 0, Counter())


def test_only_words_beside_the_left_side_keep_their_position() -> None:
    text = "Sales by large customers"
    page = placed((text, 0.1), ("     Customer A   Customer B   2031", 0.4), ("Rent 12", 0.1))
    first, second = page.text.index("Customer A"), page.text.index("Customer B")

    # Titles, row labels and numbers name no column.
    assert word_spans(page) == ((first, 4_500, 5_500), (second, 5_800, 6_800))
    assert word_spans(PageText(text, (None,) * len(text), {}, 0, 0, Counter())) == ()


def test_a_page_with_more_groups_than_a_table_needs_keeps_none() -> None:
    assert word_spans(placed(("Some usual text", 0.1), ("a   b", 0.4))) == (
        (16, 4_000, 4_100),
        (20, 4_400, 4_500),
    )
    assert word_spans(placed(("Text", 0.1), ("a   b   c   d", 0.4))) == ()


@pytest.mark.parametrize(
    ("left", "right", "column"),
    [
        (4_600, 5_000, 0),
        (5_100, 6_000, 1),
        (6_500, 7_250, 2),
        # A name that is centered over its values.
        (4_700, 5_200, 0),
        # A label or title that starts on the left, and text behind the table.
        (1_000, 6_000, None),
        (8_000, 8_500, None),
        # A title in the middle of the page is wider than a column.
        (4_600, 6_400, None),
    ],
)
def test_words_belong_to_the_column_they_stand_over(
    left: int, right: int, column: int | None
) -> None:
    assert column_of_words(left, right, COLUMNS) == column
    assert column_of_words(left, right, COLUMNS[:1]) is None


def test_blocks_keep_the_positions_of_their_own_numbers_and_words() -> None:
    page = ParsedPage(
        page_number=2,
        text="Cash 1 2\n\nNotes\n\nDebt 3",
        value_edges=(10, 20, 30),
        word_spans=((10, 40, 50), (17, 60, 70)),
    )
    ranges = [(0, 8), (10, 15), (17, 23)]
    blocks = [
        _with_positions(block, page)
        for block in _split_visible_source(
            page.text,
            first_ordinal=0,
            source_locator_kind=SourceLocatorKind.PDF_PAGE,
            page_number=2,
            ranges=lambda text: ranges,
        )
    ]

    assert [block.value_edges for block in blocks] == [(10, 20), None, (30,)]
    assert [block.word_spans for block in blocks] == [None, ((0, 40, 50),), ((0, 60, 70),)]
    # Output of the current parser stays byte for byte the same.
    plain = ParsedPage(page_number=2, text=page.text)
    assert not {"value_edges", "word_spans"} & plain.model_dump().keys()
    assert _with_positions(blocks[1], plain) == blocks[1]
    assert (
        not {"value_edges", "word_spans"}
        & blocks[0].model_copy(update={"value_edges": None}).model_dump(mode="json").keys()
    )


@pytest.mark.parametrize(
    "change",
    [
        {"value_edges": (1,)},
        {"value_edges": (1, 2, 3)},
        {"value_edges": (1, 10_001)},
        {"value_edges": (1, -2)},
        {"word_spans": ((8, 1, 2),)},
        {"word_spans": ((-1, 1, 2),)},
        {"word_spans": ((0, 2, 1),)},
        {"word_spans": ((0, 1, 10_001),)},
        {"word_spans": ((2, 1, 2), (2, 3, 4))},
        {"word_spans": ((0, 1),)},
        {"source_locator_kind": SourceLocatorKind.TEXT_PASSAGE, "page_number": None},
    ],
)
def test_untrusted_positions_must_fit_the_text(change: dict[str, object]) -> None:
    block = {
        "ordinal": 0,
        "source_locator_kind": SourceLocatorKind.PDF_PAGE,
        "page_number": 1,
        "block_type": "PARAGRAPH",
        "text": "Cash 1 2",
        "start_character": 0,
        "end_character": 8,
        "value_edges": (1, UNKNOWN_EDGE),
        "word_spans": ((0, 1, 2),),
    }
    assert ParsedBlockV2.model_validate(block).value_edges == (1, UNKNOWN_EDGE)

    with pytest.raises(ValidationError):
        ParsedBlockV2.model_validate(block | change)


@pytest.mark.parametrize("text", ["1" * 200_000, "1." * 100_000, "- " * 100_000, "-" * 200_000])
def test_hostile_text_stays_fast(text: str) -> None:
    started = perf_counter()
    value_ends(text)

    assert perf_counter() - started < 5
