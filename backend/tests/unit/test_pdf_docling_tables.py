"""Check the reading of Docling's cells with a synthetic table on a page of 1,000 x 1,000."""

from collections.abc import Callable
from typing import Any

import pytest

from investment_research.modules.processing.table_positions import Link
from scripts.pdf_docling_tables import is_period, read_page

Cells = list[dict[str, Any]]
NOW, BEFORE = "June 30, 2026", "June 30, 2025"
FIRST = [["(in millions)", NOW, BEFORE], ["Revenue", "$ 10", "$ 20"], ["Costs", "(3)", "4"]]
NEXT = [["Taxes", "5", "6"], ["", "7", "8"], ["Net income", "9", "11"]]


def cells_of(rows: list[list[str]], *, marked: int = 1, left: int = 0) -> Cells:
    """Put column 1 at the right edge 400, column 2 at 600 and each row 20 below the last."""
    return [
        {
            "text": text,
            "start_row_offset_idx": row,
            "end_row_offset_idx": row + 1,
            "start_col_offset_idx": column,
            "end_col_offset_idx": column + 1,
            "column_header": row < marked,
            "bbox": {
                "l": left + (200 * column + 120 if column else 20),
                "t": 100 + 20 * row,
                "r": left + 200 * (column + 1),
                "b": 110 + 20 * row,
                "coord_origin": "TOPLEFT",
            },
        }
        for row, texts in enumerate(rows)
        for column, text in enumerate(texts)
        if text
    ]


def words_of(cells: Cells) -> list[list[Any]]:
    return [
        [word, *(cell["bbox"][side] / 1000 for side in ("l", "t", "r", "b"))]
        for cell in cells
        for word in cell["text"].split()
    ]


def document_of(pages: dict[int, Cells]) -> dict[str, Any]:
    area = {"l": 0, "t": 900, "r": 1000, "b": 0, "coord_origin": "BOTTOMLEFT"}
    return {
        "pages": {str(page): {"size": {"width": 1000, "height": 1000}} for page in pages},
        "tables": [
            {"data": {"table_cells": cells}, "prov": [{"page_no": page, "bbox": area}]}
            for page, cells in pages.items()
            if cells
        ],
    }


def read(pages: dict[int, Cells], page: int) -> dict[Link, str]:
    words = {number: words_of(cells) for number, cells in pages.items()}
    return dict(read_page(document_of(pages), page, words))


def at(cells: Cells, text: str) -> dict[str, Any]:
    return next(cell for cell in cells if cell["text"] == text)


def test_a_table_with_its_own_headings_passes_every_check() -> None:
    assert read({1: cells_of(FIRST)}, 1) == {
        Link("10", "Revenue", NOW): "",
        Link("20", "Revenue", BEFORE): "",
        Link("-3", "Costs", NOW): "",
        Link("4", "Costs", BEFORE): "",
    }


def test_a_continued_table_takes_the_earlier_headings_although_docling_marks_a_data_row() -> None:
    found = read({1: cells_of(FIRST), 2: cells_of(NEXT)}, 2)
    assert found == {
        Link("5", "Taxes", NOW): "",
        Link("6", "Taxes", BEFORE): "",
        Link("9", "Net income", NOW): "",
        Link("11", "Net income", BEFORE): "",
        # A total without a label stays visible as doubtful.
        Link("7", "", ""): "no clear label",
        Link("8", "", ""): "no clear label",
    }


@pytest.mark.parametrize(
    "pages",
    [
        {2: cells_of(NEXT)},
        {1: cells_of(FIRST), 2: cells_of(NEXT, left=60)},
        {1: cells_of([row[:2] for row in FIRST]), 2: cells_of(NEXT)},
        {0: cells_of(FIRST), 1: [], 2: cells_of(NEXT)},
    ],
    ids=["no table before", "other place", "other number of columns", "page between"],
)
def test_headings_of_another_table_are_not_taken(pages: dict[int, Cells]) -> None:
    found = read(pages, 2)
    assert found[Link("5", "Taxes", "")] == "no heading"
    assert "" not in found.values()


def swap(first: str, second: str, axis: str) -> Callable[[Cells], None]:
    """Exchange the grid places of two cells, while their places on the page stay."""

    def change(cells: Cells) -> None:
        one, other = at(cells, first), at(cells, second)
        for name in (f"start_{axis}_offset_idx", f"end_{axis}_offset_idx"):
            one[name], other[name] = other[name], one[name]

    return change


def drop(text: str) -> Callable[[Cells], None]:
    return lambda cells: cells.remove(at(cells, text))


def rename(old: str, new: str) -> Callable[[Cells], None]:
    return lambda cells: at(cells, old).update(text=new)


@pytest.mark.parametrize(
    ("change", "number", "problem"),
    [
        (swap("$ 10", "$ 20", "col"), "10", "closer to another column"),
        (swap(NOW, BEFORE, "col"), "10", "heading above another column"),
        (swap("$ 10", "(3)", "row"), "10", "label at another height"),
        (drop("(3)"), "10", "number of the page is missing"),
        (rename("(3)", "(8)"), "10", "number of the page is missing"),
        (drop("Costs"), "4", "no clear label"),
        (drop(NOW), "10", "no heading"),
        (rename(NOW, "30, 2026"), "10", "unknown form of heading"),
        (rename("Revenue", "Income"), "10", "label is not in the text of the page"),
        (rename("Revenue", "Re\ufffdenue"), "10", "unreadable letter"),
        (lambda cells: at(cells, "$ 10").pop("bbox"), "10", "place on the page is unknown"),
    ],
)
def test_an_error_of_docling_is_noticed(
    change: Callable[[Cells], None], number: str, problem: str
) -> None:
    cells = cells_of(FIRST)
    words = words_of(cells)
    change(cells)
    found = read_page(document_of({1: cells}), 1, {1: words})
    assert [each.problem for each in found if each.link.value == number] == [problem]


def test_a_number_from_a_total_without_label_is_noticed_in_the_row_above() -> None:
    cells = cells_of([*FIRST, ["", "7", "8"]])
    words = words_of(cells)
    swap("(3)", "7", "row")(cells)
    found = read_page(document_of({1: cells}), 1, {1: words})
    reading = next(each for each in found if each.link.value == "7")
    assert reading == (Link("7", "Costs", NOW), "numbers of the row at another height")


def test_all_numbers_of_a_crowded_cell_are_reported() -> None:
    cells = cells_of([FIRST[0], ["Revenue", "35 15,244"], FIRST[2]])
    found = read({1: cells}, 1)
    assert set(found.values()) == {"several numbers in one cell"}
    assert {link.value for link in found} == {"35", "15,244", "-3", "4"}


def test_two_columns_with_the_same_heading_stay_doubtful() -> None:
    cells = cells_of([["", "Change", "Change"], ["Revenue", "10%", "20%"]])
    assert set(read({1: cells}, 1).values()) == {"same heading twice"}


@pytest.mark.parametrize(
    "heading",
    [
        "June 30, 2026",
        "As of June 30, 2026 (unaudited)",
        "Three Months Ended June 30, 2026",
        "Fiscal Year Ended January 31, 2026 (1)",
        "13 Weeks Ended June 30, 2026",
        "Q2 2026",
        "Q2'26",
        "FY2026",
        "2026",
        "% Change",
        "Q/Q",
    ],
)
def test_complete_periods_are_accepted(heading: str) -> None:
    assert is_period(heading)


@pytest.mark.parametrize(
    "heading",
    [
        "",
        "June 2025",
        "30, 2026",
        "Three Months Ended",
        "Three Months Ended 30, 2026",
        "June 30, 2026 June 30, 2025",
        "Revenue",
        "1,527.2",
    ],
)
def test_damaged_or_merged_headings_are_not_accepted(heading: str) -> None:
    assert not is_period(heading)
