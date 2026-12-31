"""Check the position rule and the text table comparison with synthetic pages."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from investment_research.modules.processing.table_positions import (
    Link,
    Tail,
    read_page_tables,
    read_tables,
)
from scripts import compare_pdf_parsers, pdf_cell_probe
from scripts import pdf_text_table_trial as trial
from scripts.pdf_table_trial import Placed

# Positions in the tests are text heights. One character is half as wide as it is high.
SIZE = 100


def text(line: str, left: float, top: float) -> list[list[Any]]:
    """Place the words of one line on a page of 100 by 100 text heights."""
    words = []
    at = left
    for word in line.split():
        end = at + len(word) / 2
        words.append([word, at / SIZE, top / SIZE, end / SIZE, (top + 1) / SIZE])
        at = end + 0.3
    return words


def right(line: str, edge: float, top: float) -> list[list[Any]]:
    width = sum(len(word) / 2 for word in line.split()) + 0.3 * (len(line.split()) - 1)
    return text(line, edge - width, top)


def row(label: str, top: float, *amounts: str) -> list[list[Any]]:
    words = text(label, 5, top)
    for edge, amount in zip((50, 62, 74, 86), amounts, strict=False):
        words += right(amount, edge, top)
    return words


def line(left: float, end: float, top: float) -> list[float]:
    return [left / SIZE, top / SIZE, end / SIZE, top / SIZE]


def read(words: list[list[Any]], *lines: list[float]) -> set[Link]:
    return set(read_tables(words, list(lines), 1.0)[0])


HEADING = [*text("June 2026", 46, 10), *text("June 2025", 58, 10)]


def test_label_and_heading_are_linked_and_the_title_is_left_out() -> None:
    revenue = "Revenue from all products and all services"
    # The title reaches over the first column but starts left of the longest label's end.
    title = "CONSOLIDATED STATEMENTS OF INCOME AND COMPREHENSIVE INCOME (in millions)"
    words = [
        *text(title, 22, 8.5),
        *HEADING,
        *row(revenue, 12, "1,000", "0"),
        *row("Income tax", 13.5, "(3)", "\u2014"),
    ]
    assert read(words) == {
        Link("1,000", revenue, "June 2026"),
        Link("0", revenue, "June 2025"),
        Link("-3", "Income tax", "June 2026"),
    }


def test_a_drawn_line_limits_a_group_heading() -> None:
    words = [
        *text("Six Months", 50, 10),
        *right("2026", 50, 12),
        *right("2025", 62, 12),
        *right("Change", 74, 12),
        *row("Revenue", 14, "$ 10", "$ 20", "50%"),
        *row("Other costs", 15.5, "30", "40", "75%"),
    ]
    found = {link.column for link in read(words, line(46, 62, 11.3))}
    assert found == {"Six Months 2026", "Six Months 2025", "Change"}


def test_wrapped_labels_stay_together_and_sections_stay_out() -> None:
    words = [
        *HEADING,
        *row("Cash flows from investing activities:", 12),
        *row("Purchases of intangible assets and", 13.5),
        *row("other property", 14.7, "10", "20"),
        *row("Weighted shares, basic and all diluted", 16.5),
        *row("GAAP basis", 17.7, "30", "40"),
        *row("Cash and short-term", 19.5, "50", "60"),
        *row("investments", 20.7),
        *row("Net income", 22.5, "70", "80"),
    ]
    assert {link.row for link in read(words)} == {
        "Purchases of intangible assets and other property",
        "Weighted shares, basic and all diluted GAAP basis",
        "Cash and short-term investments",
        "Net income",
    }


def test_an_incomplete_or_missing_label_is_withheld() -> None:
    words = [
        *HEADING,
        *row("Revenue", 12, "10", "20"),
        *row("and other costs", 13.5, "30", "40"),
        *row("", 15, "50", "60"),
    ]
    found, unclear = read_tables(words, [], 1.0)
    assert ({link.value for link in found}, unclear) == ({"10", "20"}, 4)


def test_a_continued_table_has_no_heading_and_a_web_address_is_none() -> None:
    words = [
        *text("https://example.test/2026", 45, 9),
        *row("Revenue", 12, "10", "20"),
        *row("Costs", 13.5, "30", "40"),
    ]
    assert {link.column for link in read(words)} == {""}


def test_each_table_keeps_its_own_heading_and_columns() -> None:
    words = [
        *HEADING,
        *row("Revenue", 12, "10", "20"),
        *text("2024", 53, 18),
        *text("Costs", 5, 20),
        *right("30", 55, 20),
    ]
    assert read(words) == {
        Link("10", "Revenue", "June 2026"),
        Link("20", "Revenue", "June 2025"),
        Link("30", "Costs", "2024"),
    }


def test_prose_and_page_numbers_are_not_tables() -> None:
    words = [*text("Revenue was 10 million, up 5% from 2025.", 5, 5), *text("7", 50, 95)]
    assert read_tables(words, [], 1.0) == ([], 0)
    assert read_tables([], [], 1.0) == ([], 0)


def test_joined_ocr_amounts_are_split_only_at_a_currency_sign() -> None:
    def piece(content: str, left: float, end: float, top: float) -> list[Any]:
        return [content, left / SIZE, top / SIZE, end / SIZE, (top + 1) / SIZE]

    words = [
        piece("June 2026", 46, 51, 10),
        piece("June 2025", 57, 62, 10),
        piece("Revenue", 5, 9, 12),
        piece("10 $ 20", 48, 62, 12),
        piece("Costs", 5, 9, 14),
        piece("1 234", 47, 50, 14),
        piece("40 $", 60, 64, 14),
    ]
    found = {link.value for link in read_tables(words, [], 1.0, joined=True)[0]}
    assert {"10", "20"} <= found
    assert not found & {"1", "234", "1234"}


TABLE = {
    "columns": ["June 2026", ["June 2025", "2025"]],
    "rows": [["Revenue", "10", "20"], ["", "30", "50"]],
}


def test_score_separates_wrong_links_from_withheld_numbers() -> None:
    found = [
        Link("10", "Revenue", "June 2026"),
        Link("20", "Revenue", "2025"),
        Link("30", "Revenue", "June 2026"),
        Link("99", "Revenue", "June 2026"),
    ]
    result = trial.score([TABLE], found, 1)
    assert [result[name] for name in trial.COUNTS] == [2, 2, 1, 1, 0, 1, 2]
    bare = trial.score([TABLE], [Link("10", "Revenue", "")], 0)
    assert (bare["correct"], bare["misplaced"], bare["no_heading"]) == (0, 0, 1)
    swapped = trial.score([TABLE], [Link("10", "Revenue", "June 2025")], 0)
    assert (swapped["correct"], swapped["misplaced"], swapped["row_correct"]) == (0, 1, 1)


def test_an_invented_heading_of_a_continued_table_is_wrong() -> None:
    table = {"columns": [""], "rows": [["Revenue", "10"]]}
    assert trial.score([table], [Link("10", "Revenue", "")], 0)["correct"] == 1
    assert trial.score([table], [Link("10", "Revenue", "May")], 0)["misplaced"] == 1


def test_a_grid_with_split_labels_and_currency_columns_is_read_fairly() -> None:
    grid = [
        Placed("Statement of income", 0, 0, 1, 6),
        Placed("June 2026", 1, 1, 3, 4),
        Placed("June 2025", 1, 1, 5, 6),
        Placed("Net", 2, 2, 1, 1),
        Placed("income", 2, 2, 2, 2),
        Placed("$", 2, 2, 3, 3),
        Placed("10", 2, 2, 4, 4),
        Placed("(20)", 2, 2, 5, 6),
    ]
    found = [Link("10", "Net income", "June 2026"), Link("-20", "Net income", "June 2025")]
    assert trial.read_grids([grid]) == (found, 0)


def test_tables_with_different_label_widths_may_share_one_grid() -> None:
    grid = [
        Placed("Assets", 0, 0, 0, 5),
        Placed("5", 0, 0, 6, 6),
        Placed("June 2026", 1, 1, 1, 6),
        Placed("Revenue", 2, 2, 0, 0),
        Placed("10", 2, 2, 2, 2),
    ]
    found = [Link("5", "Assets", ""), Link("10", "Revenue", "June 2026")]
    assert trial.read_grids([grid]) == (found, 0)


def test_columns_use_drawn_lines_where_a_heading_misses_the_amounts() -> None:
    words = [
        *text("(in millions) (unaudited)", 41, 8),
        *text("Three Months Ended", 50, 10),
        *text("2026", 45, 12),
        *text("2025", 57, 12),
        *row("Revenue", 14, "1", "2"),
    ]
    lines = [line(44, 53, 13.2), line(56, 65, 13.2), line(44, 65, 11.3)]
    assert {link.column for link in read(words, *lines)} == {
        "Three Months Ended 2026",
        "Three Months Ended 2025",
    }


def test_a_date_below_a_group_heading_covers_the_whole_group() -> None:
    words = [
        *text("Three Months Ended of all", 49, 8),
        *right("June 30,", 62, 10),
        *right("2026", 50, 12),
        *right("2025", 62, 12),
        *row("Revenue", 14, "1,000", "2,000"),
    ]
    assert {link.column for link in read(words)} == {
        "Three Months Ended of all June 30, 2026",
        "Three Months Ended of all June 30, 2025",
    }


def test_a_group_line_in_parts_covers_all_its_columns() -> None:
    dates = [
        *text("June 1, 2026", 47, 12),
        *text("May 1, 2026", 59, 12),
        *text("June 1, 2025", 71, 12),
    ]
    words = [
        *text("Three Months", 59.5, 10),
        *dates,
        *right("June 1, 2026", 94, 12),
        *row("Revenue", 14, "10", "20", "30"),
        *right("40", 94, 14),
    ]
    parts = [line(46, 56, 11.3), line(56.8, 69, 11.3), line(69.8, 79.2, 11.3)]
    assert {(link.value, link.column) for link in read(words, *parts, line(86, 95, 11.3))} == {
        ("10", "Three Months June 1, 2026"),
        ("20", "Three Months May 1, 2026"),
        ("30", "Three Months June 1, 2025"),
        ("40", "June 1, 2026"),
    }


def test_a_long_first_label_line_and_a_page_number_do_not_disturb() -> None:
    words = [
        *HEADING,
        *row("Subscribers of all services in the world, as of", 12),
        *row("period end", 13.2, "10", "20"),
        *row("Revenue", 15, "30", "40"),
        *text("7", 35, 30),
    ]
    found, unclear = read_tables(words, [], 1.0)
    assert unclear == 0
    assert {link.row for link in found} == {
        "Subscribers of all services in the world, as of period end",
        "Revenue",
    }


def test_a_date_wrapped_onto_three_lines_stays_complete() -> None:
    words = [
        *text("Quarter Ended", 58, 7),
        *text("March", 59, 9),
        *text("May 3,", 47, 10.1),
        *text("1,", 60, 10.1),
        *text("May 4,", 71, 10.1),
        *text("2026", 47, 11.2),
        *text("2026", 59.5, 11.2),
        *text("2025", 71, 11.2),
        *row("Revenue", 13, "1,000", "2,000", "3,000"),
    ]
    assert {link.column for link in read(words, line(46, 76, 8.2))} == {
        "Quarter Ended May 3, 2026",
        "Quarter Ended March 1, 2026",
        "Quarter Ended May 4, 2025",
    }


def test_a_month_above_day_and_year_belongs_to_its_own_column() -> None:
    words = [
        *text("June", 46, 9),
        *text("26, 2026", 46, 10.1),
        *text("May 27, 2026", 57, 10.1),
        *row("Revenue", 12, "1,000", "2,000"),
    ]
    assert {link.column for link in read(words)} == {"June 26, 2026", "May 27, 2026"}


def test_an_unreadable_heading_part_leaves_the_heading_empty() -> None:
    words = [
        *text("Quarter", 46, 8),
        *text("3 4 5", 46, 9),
        *HEADING,
        *row("Revenue", 12, "1,000", "2,000"),
    ]
    assert {link.column for link in read(words)} == {""}


def test_a_damaged_number_is_withheld_and_makes_no_column() -> None:
    words = [
        *HEADING,
        *row("Revenue", 12, "1,000", "2,000"),
        *row("Total assets", 13.5, "7 274 0", "7 307 5"),
        *row("", 15, "7 274 0", "7 307 5"),
        *text("4", 95, 97),
    ]
    page = read_page_tables(words, [], 1.0)
    assert {link.value for link in page.links} == {"1,000", "2,000"}
    assert page.tail and page.tail.headings == ["June 2026", "June 2025"]


def tail_of(*extra: list[list[Any]]) -> Tail | None:
    words = [*HEADING, *row("Revenue", 12, "1,000", "2,000"), *(w for each in extra for w in each)]
    return read_page_tables(words, [], 1.0).tail


def columns_after(before: Tail | None, words: list[list[Any]]) -> set[str]:
    return {link.column for link in read_page_tables(words, [], 1.0, before=before).links}


CONTINUED = [
    *text("Report https://example.test/2026", 5, 2),
    *row("Costs", 8, "300", "400"),
    *row("Net income", 9.5, "700", "1,600"),
]


def test_a_continued_table_takes_the_headings_of_the_page_before() -> None:
    before = tail_of(text("7", 50, 95))
    assert columns_after(before, CONTINUED) == {"June 2026", "June 2025"}
    middle = read_page_tables(CONTINUED, [], 1.0, before=before).tail
    assert columns_after(middle, CONTINUED) == {"June 2026", "June 2025"}
    assert columns_after(None, CONTINUED) == {""}


def test_headings_are_not_taken_for_another_table() -> None:
    prose = [
        text("The company also reports other numbers in a later part.", 30, y) for y in (20, 22, 24)
    ]
    assert tail_of(*prose) is None
    before = tail_of()
    titled = [*text("BALANCE SHEETS", 25, 6), *CONTINUED]
    assert columns_after(before, titled) == {""}
    three = [*row("Costs", 8, "1", "2", "3"), *row("Other", 9.5, "4", "5", "6")]
    assert columns_after(before, three) == {""}
    moved = [
        *text("Costs", 5, 8),
        *right("300", 56, 8),
        *text("Other", 5, 10),
        *right("40", 56, 10),
    ]
    assert columns_after(before, moved) == {""}


def test_an_unreadable_sign_matches_only_letters() -> None:
    assert (
        trial.recognized("Accumulated de\ufffecit", {"accumulateddeficit"}) == "accumulateddeficit"
    )
    assert trial.recognized("Q\ufffe", {"q1"}) == "q"


def test_earlier_pages_supply_the_headings_and_the_score_expects_them() -> None:
    def page(words: list[list[Any]]) -> dict[str, Any]:
        return {"words": words, "lines": [], "aspect": 1.0, "seconds": {"position": 0.1}}

    first = page([*HEADING, *row("Revenue", 12, "1,000", "2,000")])
    table = {"columns": ["", ""], "rows": [["Costs", "300", "400"], ["Net income", "700", "1,600"]]}
    pages = [{"file": "a.pdf", "page": 2, "tables": [table]}]
    known: dict[str, list[Any]] = {"a.pdf": ["June 2026", "June 2025"]}
    result = trial.follow(pages, [page(CONTINUED)], [[first]], known)
    assert trial.summary(result)["position with earlier pages"]["correct"] == 4
    result = trial.follow(pages, [page(CONTINUED)], [[]], known)
    assert trial.summary(result)["position with earlier pages"]["no_heading"] == 4
    assert trial.pages_before({"file": "a.pdf", "page": 2}) == [{"file": "a.pdf", "page": 1}]


def test_pages_are_read_once_and_the_summary_has_no_content(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    answer = {
        "words": [*HEADING, *row("Revenue", 12, "10", "20")],
        "lines": [],
        "aspect": 1.0,
        "tables": {"pymupdf-text": []},
        "seconds": {"position": 0.1, "pymupdf-text": 0.2},
        "failed": {},
        "peak_mib": 100,
    }

    def isolated(image: str, body: bytes, mode: str) -> bytes:
        assert (body, mode) == (b'{"page": 3}\n%PDF', "cells")
        return json.dumps(answer).encode()

    (tmp_path / "a.pdf").write_bytes(b"%PDF")
    monkeypatch.setattr(trial, "ORIGINALS", tmp_path)
    monkeypatch.setattr(compare_pdf_parsers, "image_id", lambda tag: tag)
    monkeypatch.setattr(compare_pdf_parsers, "isolated", isolated)
    pages = [{"file": "a.pdf", "page": 3, "tables": [TABLE]}]
    monkeypatch.setattr(trial, "LOCAL", tmp_path)
    store = tmp_path / "pages.json"
    answers = trial.stored("pages.json", lambda: trial.collect(pages))
    shown = trial.summary(trial.evaluate(pages, answers))
    assert store.stat().st_mode & 0o777 == 0o600
    assert (shown["position"]["correct"], shown["pymupdf-text"]["correct"]) == (2, 0)
    assert "Revenue" not in json.dumps(shown)
    monkeypatch.setattr(compare_pdf_parsers, "isolated", None)
    assert trial.stored("pages.json", lambda: trial.collect(pages)) == answers


def test_probe_derives_spans_from_cell_boxes() -> None:
    boxes: list[pdf_cell_probe.Box] = [
        (10, 0, 30, 10),
        (0, 0, 10, 10),
        (0, 10, 10, 20),
        (10, 10.4, 20, 20),
        (20, 10, 30, 20),
    ]
    cells = pdf_cell_probe.gridded(boxes, (0, 0, 40, 40))
    assert [cell[4:] for cell in cells] == [
        [0, 0, 1, 2],
        [0, 0, 0, 0],
        [1, 1, 0, 0],
        [1, 1, 1, 1],
        [1, 1, 2, 2],
    ]
    assert cells[0][:4] == [0.25, 0, 0.75, 0.25]


def test_probe_applies_the_inner_matrix_first() -> None:
    scale: pdf_cell_probe.Matrix = (2, 0, 0, 2, 0, 0)
    move: pdf_cell_probe.Matrix = (1, 0, 0, 1, 5, 7)
    assert pdf_cell_probe.combine(move, scale) == (2, 0, 0, 2, 10, 14)
    assert pdf_cell_probe.combine(scale, move) == (2, 0, 0, 2, 5, 7)


def test_probe_splits_words_and_skips_a_word_without_a_place(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    places: dict[tuple[int, int], list[Any]] = {(0, 3): [(0, 0, 1, 1)], (4, 6): []}
    monkeypatch.setattr(pdf_cell_probe, "highlight", lambda page, a, b: places[a, b])
    page: Any = SimpleNamespace(text="Net 10")
    assert pdf_cell_probe.words_of(page) == [["Net", 0, 0, 1, 1]]
