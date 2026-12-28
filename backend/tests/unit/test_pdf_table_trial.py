"""Check the table comparison with synthetic text and without any table tool."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from investment_research.modules.processing.table_positions import Link, value
from scripts import compare_pdf_parsers, pdf_table_probe
from scripts import pdf_table_trial as trial
from scripts.pdf_table_trial import Placed

TABLE = {
    "columns": ["Three Months Ended May 1, 2026", "Three Months Ended May 1, 2025"],
    "rows": [["Revenue", "10", "20"], ["Income tax", "(3)", ""]],
}


def line(text: str, x: float, y: float, width: float = 0.1) -> list[Any]:
    return [text, x - width / 2, y - 0.01, x + width / 2, y + 0.01, 1.0, []]


LINES = [
    line("Three Months Ended", 0.7, 0.10, 0.2),
    line("May 1, 2026", 0.6, 0.15),
    line("May 1, 2025", 0.8, 0.15),
    line("Revenue", 0.2, 0.20),
    line("10 $", 0.6, 0.20),
    line("20", 0.8, 0.20),
    line("Income tax", 0.2, 0.25),
    line("(3)", 0.6, 0.25),
    line("\u2014", 0.8, 0.25),
]
# Boxes of a grid with three columns. The first heading spans two of them.
CELLS = [
    [0.0, 0.05, 0.4, 0.12, 0, 0, 0, 0],
    [0.5, 0.05, 0.9, 0.12, 0, 0, 1, 2],
    [0.5, 0.12, 0.7, 0.18, 1, 1, 1, 1],
    [0.7, 0.12, 0.9, 0.18, 1, 1, 2, 2],
    [0.0, 0.18, 0.4, 0.22, 2, 2, 0, 0],
    [0.5, 0.18, 0.7, 0.22, 2, 2, 1, 1],
    [0.7, 0.18, 0.9, 0.22, 2, 2, 2, 2],
    [0.0, 0.22, 0.4, 0.28, 3, 3, 0, 0],
    [0.5, 0.22, 0.7, 0.28, 3, 3, 1, 1],
    [0.7, 0.22, 0.9, 0.28, 3, 3, 2, 2],
]


def counts(result: dict[str, Any]) -> tuple[int, ...]:
    return tuple(result[name] for name in trial.COUNTS)


def test_tool_cells_and_positions_give_the_same_links() -> None:
    for grids in (trial.place([CELLS], LINES), trial.by_position(LINES)):
        assert counts(trial.score([TABLE], grids)) == (3, 3, 0, 0, 0)


def test_a_heading_that_misses_a_column_is_a_wrong_place() -> None:
    cells = [each if each[7] != 2 or each[6] != 1 else [*each[:7], 1] for each in CELLS]
    result = trial.score([TABLE], trial.place([cells], LINES))
    assert counts(result) == (3, 2, 1, 0, 0)
    assert result["wrong_links"] == [Link("20", "revenue", "may12025")]


def test_a_misread_number_is_not_a_wrong_place() -> None:
    lines = [line("70", *((0.6, 0.20))) if each[0] == "10 $" else each for each in LINES]
    assert counts(trial.score([TABLE], trial.place([CELLS], lines))) == (3, 2, 0, 1, 0)


def test_two_numbers_in_one_cell_are_missing_and_not_guessed() -> None:
    lines = [line("10 20", 0.6, 0.20) if each[0] == "10 $" else each for each in LINES]
    lines = [each for each in lines if each[0] != "20"]
    assert counts(trial.score([TABLE], trial.place([CELLS], lines))) == (3, 1, 0, 0, 0)


def test_numbers_without_heading_or_over_several_rows_are_incomplete() -> None:
    label = Placed("Revenue", 1, 1, 0, 0)
    assert trial.links([label, Placed("10", 1, 1, 1, 1)]) == ([], 1)
    heading = Placed("May", 0, 0, 1, 1)
    assert trial.links([heading, label, Placed("10", 1, 2, 1, 1)]) == ([], 1)


def test_a_second_table_uses_its_own_heading() -> None:
    grid = [
        Placed("May", 0, 0, 1, 1),
        Placed("Revenue", 1, 1, 0, 0),
        Placed("10", 1, 1, 1, 1),
        Placed("June", 2, 2, 1, 1),
        Placed("Revenue", 3, 3, 0, 0),
        Placed("20", 3, 3, 1, 1),
    ]
    assert trial.links(grid)[0] == [Link("10", "Revenue", "May"), Link("20", "Revenue", "June")]


def test_labels_forgive_letters_but_not_digits() -> None:
    known = {"threemonthsended2026", "threemonthsended2025"}
    assert trial.closest("Three Month Ended 2026", known) == "threemonthsended2026"
    assert trial.closest("Three Months Ended 2028", known) == "threemonthsended2028"
    assert trial.closest("Tax", {"revenue"}) == "tax"


def test_value_needs_one_number_without_words() -> None:
    assert [value(text) for text in ("$ 1,234", "15.0 %", "(7.0)")] == [
        "1,234",
        "15.0%",
        "-7.0",
    ]
    assert [value(text) for text in ("1 2", "Q4 FY26", "\u2014")] == [None] * 3


def test_a_failed_page_is_reported_and_the_summary_has_no_content(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    stored = {"page": "PDF 1 page 2", "lines": LINES, "regions": [[0, 0, 1, 1]]}
    (tmp_path / "pdf-ocr-archive.json").write_text(json.dumps({"rapidocr": {"pages": [stored]}}))
    monkeypatch.setattr(trial, "LOCAL", tmp_path)

    def isolated(image: str, body: bytes, mode: str) -> bytes:
        request = json.loads(body.partition(b"\n")[0])
        assert (request["page"], request["regions"], mode) == (2, [[0, 0, 1, 1]], "table")
        if image == "bad":
            raise subprocess.CalledProcessError(1, "docker")
        return json.dumps({"tables": [CELLS], "seconds": 1.5, "peak_mib": 300}).encode()

    monkeypatch.setattr(compare_pdf_parsers, "isolated", isolated)
    page = {"pdf": 1, "page": 2, "sample": "first", "tables": [TABLE]}
    result = trial.compare({"img2table": "good", "rapidtable": "bad"}, [page], [b"%PDF"])
    good, bad = trial.summary(result["img2table"]), trial.summary(result["rapidtable"])
    assert (good["correct"], good["seconds"], good["peak_mib"]) == (3, 1.5, 300)
    assert (bad["values"], bad["failed"]) == (0, ["PDF 1 page 2: CalledProcessError"])
    assert trial.summary(result["position"])["correct"] == 3
    assert "Revenue" not in json.dumps(good)


def test_probe_joins_repeated_boxes_into_one_merged_cell() -> None:
    wide, left, right = (0, 0, 20, 5), (0, 5, 10, 9), (10, 5, 20, 9)
    cells = pdf_table_probe.merged([[wide, wide], [left, right]])
    assert [cell[4:] for cell in cells] == [(0, 0, 0, 1), (1, 1, 0, 0), (1, 1, 1, 1)]


def test_probe_accepts_both_box_shapes_and_rejects_lost_boxes() -> None:
    places = [(0, 0, 1, 2)]
    expected = pdf_table_probe.Cell(1, 2, 5, 6, 0, 0, 1, 2)
    assert pdf_table_probe.paired([[1, 2, 5, 6]], places) == [expected]
    assert pdf_table_probe.paired([[1, 2, 5, 2, 5, 6, 1, 6]], places) == [expected]
    with pytest.raises(ValueError, match="differ"):
        pdf_table_probe.paired([], places)


def test_probe_converts_crop_pixels_to_page_fractions() -> None:
    cell = pdf_table_probe.Cell(0, 50, 100, 100, 0, 0, 0, 0)
    moved = pdf_table_probe.on_page(cell, (0.2, 0.4, 0.6, 0.8), 200, 100)
    assert moved[:4] == pytest.approx((0.2, 0.6, 0.4, 0.8))
