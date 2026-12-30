"""Check with synthetic positions how printed edges decide the column of a value."""

from collections import Counter
from time import perf_counter

import pytest
from pydantic import ValidationError

from investment_research.infrastructure.parsing.media import (
    _split_visible_source,
    _with_value_edges,
)
from investment_research.infrastructure.parsing.pdfium_text import PageText, Region, value_edges
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.processing.contracts import ParsedBlockV2, ParsedPage
from investment_research.modules.processing.value_positions import (
    UNKNOWN_EDGE,
    assign_columns,
    column_edges,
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


def test_blocks_keep_the_positions_of_their_own_numbers() -> None:
    page = ParsedPage(page_number=2, text="Cash 1 2\n\nNotes\n\nDebt 3", value_edges=(10, 20, 30))
    ranges = [(0, 8), (10, 15), (17, 23)]
    blocks = [
        _with_value_edges(block, page)
        for block in _split_visible_source(
            page.text,
            first_ordinal=0,
            source_locator_kind=SourceLocatorKind.PDF_PAGE,
            page_number=2,
            ranges=lambda text: ranges,
        )
    ]

    assert [block.value_edges for block in blocks] == [(10, 20), None, (30,)]
    # Output of the current parser stays byte for byte the same.
    plain = ParsedPage(page_number=2, text=page.text)
    assert "value_edges" not in plain.model_dump()
    assert _with_value_edges(blocks[1], plain) == blocks[1]
    assert "value_edges" not in blocks[1].model_dump(mode="json")


@pytest.mark.parametrize(
    "change",
    [
        {"value_edges": (1,)},
        {"value_edges": (1, 2, 3)},
        {"value_edges": (1, 10_001)},
        {"value_edges": (1, -2)},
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
    }
    assert ParsedBlockV2.model_validate(block).value_edges == (1, UNKNOWN_EDGE)

    with pytest.raises(ValidationError):
        ParsedBlockV2.model_validate(block | change)


@pytest.mark.parametrize("text", ["1" * 200_000, "1." * 100_000, "- " * 100_000, "-" * 200_000])
def test_hostile_text_stays_fast(text: str) -> None:
    started = perf_counter()
    value_ends(text)

    assert perf_counter() - started < 5
