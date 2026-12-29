"""Rules that turn a checked image reading into citable table rows."""

from collections.abc import Sequence
from uuid import uuid4

import pytest
from pydantic import ValidationError

from investment_research.modules.processing.domain import SEARCH_CONTEXT_LIMIT
from investment_research.modules.processing.image_evidence import (
    MAX_IMAGE_EVIDENCE_CHARACTERS,
    ImageEvidenceMark,
    ImageEvidenceText,
    MarkedPageImage,
    image_evidence_run_id,
    image_storage_key,
)
from investment_research.modules.processing.image_evidence_build import (
    MAX_ROW_CHARACTERS,
    build_image_evidence,
    image_search_words,
    image_unit_header,
    read_native_page,
)
from investment_research.modules.processing.image_text import (
    ImagePageText,
    ImageTableValue,
    ImageTextLine,
)
from investment_research.modules.processing.page_view import PageRegion
from tests.unit.test_image_reading import HEIGHT, WIDTH, png


def cell(row: str, column: str, value: str, height: int = 0, left: float = 0.5) -> ImageTableValue:
    top = 0.1 + height * 0.05
    box = PageRegion(left=left, top=top, right=left + 0.05, bottom=top + 0.03)
    return ImageTableValue(value=value, row=row, column=column, box=box)


def reading(*values: ImageTableValue, lines: Sequence[str] = ()) -> ImagePageText:
    box = PageRegion(left=0, top=0, right=1, bottom=0.1)
    return ImagePageText(
        rows=tuple((ImageTextLine(text=line, box=box, gaps=0),) for line in lines),
        values=values,
        unlinked=0,
    )


REVENUE = (
    cell("Revenue", "2026", "$1,234", left=0.5),
    cell("Revenue", "2025", "$1,100", left=0.7),
)
COSTS = (cell("Costs", "2026", "(900)", 1, 0.5), cell("Costs", "2025", "(850)", 1, 0.7))


def texts(*values: ImageTableValue, native: Sequence[str] = ()) -> list[str]:
    pages = [read_native_page(page) for page in native]
    return [part.text for part in build_image_evidence(reading(*values), pages)]


def test_each_line_names_its_row_and_every_column() -> None:
    (part,) = build_image_evidence(reading(*reversed((*REVENUE, *COSTS))), ())
    assert part.text == ("Revenue | 2026: $1,234 | 2025: $1,100\nCosts | 2026: (900) | 2025: (850)")
    # A quote is marked at the places of its own values.
    assert [part.text[mark.start : mark.end] for mark in part.marks] == [
        "$1,234",
        "$1,100",
        "(900)",
        "(850)",
    ]
    second_line = part.text.index("Costs")
    assert part.regions(second_line, len(part.text)) == tuple(value.box for value in COSTS)
    assert part.regions(0, 20) == ()


def test_rows_of_two_tables_side_by_side_stay_apart() -> None:
    values = (*REVENUE, cell("Employees", "Total", "56", left=0.9))
    assert texts(*values) == ["Revenue | 2026: $1,234 | 2025: $1,100\nEmployees | Total: 56"]


def test_same_labels_with_two_numbers_are_ambiguous() -> None:
    again = cell("revenue", "2026", "$1,235", 5)
    assert texts(*REVENUE, again) == ["Revenue | 2025: $1,100"]
    # The same number twice needs only one line.
    assert texts(*REVENUE, cell("Revenue", "2026", "1,234", 5)) == [
        "Revenue | 2026: $1,234 | 2025: $1,100"
    ]


@pytest.mark.parametrize(
    ("page", "left"),
    [
        # The text layer has the same number in the same row, on one line or on several.
        ("Revenue 1,234 5,000", "Revenue | 2025: $1,100"),
        ("Revenue\n1,234\n5,000", "Revenue | 2025: $1,100"),
        # It has the same row and heading with another number.
        ("Results 2026\nRevenue $1,239", "Revenue | 2025: $1,100"),
        # Another row, or another heading, does not cover the value.
        ("Results 2026\nRevenue growth 1,234", "Revenue | 2026: $1,234 | 2025: $1,100"),
        ("Results 2024\nRevenue 990", "Revenue | 2026: $1,234 | 2025: $1,100"),
        ("Results 2026\nRevenue rose sharply", "Revenue | 2026: $1,234 | 2025: $1,100"),
    ],
)
def test_text_layer_goes_first(page: str, left: str) -> None:
    assert texts(*REVENUE, native=("Agenda", page)) == [left]


def test_page_without_an_uncovered_value_gives_nothing() -> None:
    assert texts(native=("Revenue 1",)) == []
    assert texts(*REVENUE, native=("Revenue 1,234 1,100",)) == []


def test_long_row_repeats_its_label_and_a_value_is_never_cut() -> None:
    label = "L" * 300
    row = [cell(label, f"{n}" + "c" * 299, f"{n}", left=0.1 * n) for n in range(1, 4)]
    (part,) = build_image_evidence(reading(*row), ())
    lines = part.text.split("\n")
    assert len(lines) == 3
    assert all(line.startswith(label) and len(line) <= MAX_ROW_CHARACTERS for line in lines)
    assert texts(cell("L" * 450, "c" * 450, "7")) == []


def test_large_table_is_split_between_lines() -> None:
    rows = [cell(f"Segment {n}" + " x" * 100, "2026", f"{n},000", n) for n in range(1, 18)]
    parts = build_image_evidence(reading(*rows), ())
    assert len(parts) > 1
    assert all(len(part.text) <= MAX_IMAGE_EVIDENCE_CHARACTERS for part in parts)
    assert [mark.box for part in parts for mark in part.marks] == [row.box for row in rows]
    assert all(line.startswith("Segment") for part in parts for line in part.text.split("\n"))


def test_scale_of_the_page_needs_its_own_line() -> None:
    title = "Results of the quarter"
    assert image_unit_header(reading(lines=(title, "(in millions)"))) == "(in millions)"
    assert image_unit_header(reading(lines=(title, "in millions"))) is None
    assert image_unit_header(reading(lines=("(in millions)", "(in thousands)"))) is None


def test_search_words_start_with_the_title_and_end_with_a_whole_word() -> None:
    assert image_search_words(reading()) is None
    assert image_search_words(reading(lines=("Site  overview", "Austin"))) == "Site overview Austin"
    words = image_search_words(reading(lines=("Site overview", "Austin " * 200)))
    assert words is not None and words.startswith("Site overview")
    assert len(words) <= SEARCH_CONTEXT_LIMIT and words.endswith("Austin")


def test_marks_and_images_must_be_consistent() -> None:
    box = PageRegion(left=0, top=0, right=1, bottom=1)
    first, second = (ImageEvidenceMark(start=n, end=n + 2, box=box) for n in (0, 1))
    for marks in ((), (first, second), (ImageEvidenceMark(start=4, end=9, box=box),)):
        with pytest.raises(ValidationError):
            ImageEvidenceText(text="12 34", marks=marks)
    with pytest.raises(ValidationError):
        ImageEvidenceMark(start=2, end=2, box=box)
    page = {"page_number": 7, "width": WIDTH, "height": HEIGHT, "regions": (box,)}
    assert MarkedPageImage.model_validate({**page, "image_png": png([])}).passage == "LOCATED"
    for change in ({"width": WIDTH + 1}, {"regions": ()}, {"image_png": b"JPEG"}):
        with pytest.raises(ValidationError):
            MarkedPageImage.model_validate({**page, "image_png": png([]), **change})


def test_identities_follow_from_the_reading() -> None:
    run, workspace = uuid4(), uuid4()
    assert (
        image_evidence_run_id(run) == image_evidence_run_id(run) != image_evidence_run_id(uuid4())
    )
    key = image_storage_key(workspace, run, 7)
    assert key == f"workspaces/{workspace}/page-images/{run}/7.png"
