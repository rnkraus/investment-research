"""Synthetic native API. No PDFium build, Docker, archive or provider required."""

import ctypes
from collections import Counter
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import pdf_extractor_trial as trial
from scripts.pdfium_extractor import (
    PageText,
    Region,
    assemble,
    attach_markers,
    extract_page,
    highlight,
    occurrences,
)
from tests.unit.test_compare_pdf_parsers import parsed

type NativeBox = tuple[float, float, float, float]


class Rect(ctypes.Structure):
    _fields_ = [(name, ctypes.c_float) for name in ("left", "top", "right", "bottom")]


def extract(
    value: str,
    boxes: Mapping[int, NativeBox],
    *,
    native: str | None = None,
    hyphens: frozenset[int] = frozenset(),
    raised: frozenset[int] = frozenset(),
    rotation: int = 0,
) -> PageText:
    """Boxes are (left, bottom, right, top) on a 200 by 100 point page."""
    chars = value if native is None else native

    def loose(_: object, i: int, target: Any) -> bool:
        if i not in boxes:
            return False
        rect = ctypes.cast(target, ctypes.POINTER(Rect))[0]
        rect.left, rect.bottom, rect.right, rect.top = boxes[i]
        return True

    def origin(_: object, i: int, x: Any, y: Any) -> bool:
        ctypes.cast(x, ctypes.POINTER(ctypes.c_double))[0] = i * 5
        ctypes.cast(y, ctypes.POINTER(ctypes.c_double))[0] = 4 if i in raised else 0
        return True

    def device(*args: Any) -> bool:
        _, _, _, width, height, _, x, y, dx, dy = args
        if rotation == 90:
            horizontal, vertical = y / 100, x / 200
        else:
            horizontal, vertical = x / 200, 1 - y / 100
        ctypes.cast(dx, ctypes.POINTER(ctypes.c_int))[0] = round(horizontal * width)
        ctypes.cast(dy, ctypes.POINTER(ctypes.c_int))[0] = round(vertical * height)
        return True

    raw = SimpleNamespace(
        FS_RECTF=Rect,
        FPDFText_GetUnicode=lambda t, i: ord(chars[i]),
        FPDFText_GetFontSize=lambda t, i: 7 if i in raised else 12,
        FPDFText_GetCharOrigin=origin,
        FPDFText_GetLooseCharBox=loose,
        FPDFText_GetCharAngle=lambda t, i: 0,
        FPDFText_IsGenerated=lambda t, i: 0,
        FPDFText_IsHyphen=lambda t, i: int(i in hyphens),
        FPDFText_GetCharIndexFromTextIndex=lambda t, i: chars.find(value[i]),
        FPDF_PageToDevice=device,
    )
    text = SimpleNamespace(get_text_range=lambda: value, count_chars=lambda: len(chars))
    return extract_page(raw, SimpleNamespace(get_rotation=lambda: rotation), text)


def row(length: int, *, x: float = 0, y: float = 50) -> dict[int, NativeBox]:
    return {i: (x + 5 * i, y, x + 5 * i + 5, y + 10) for i in range(length)}


def test_raised_digit_keeps_separate_positions_and_marks_the_added_space() -> None:
    page = extract("$5001", row(5), raised=frozenset({4}))
    assert page.text == "$500 1"
    assert page.origins == (0, 1, 2, 3, None, 4)
    assert (page.raised, page.unaligned) == (1, 0)
    (amount,), (marker,) = highlight(page, 0, 4), highlight(page, 5, 6)
    assert amount == pytest.approx((0, 0.4, 0.1, 0.5))
    assert marker == pytest.approx((0.1, 0.4, 0.125, 0.5))
    assert page.counts == {"inserted": 1, "placed": 5}


def test_line_end_hyphen_and_crlf_keep_origins_and_highlight_two_lines() -> None:
    boxes = {0: (100, 50, 105, 60), 1: (105, 50, 110, 60), 2: (0, 30, 5, 40)}
    page = extract("a\ufffeb", boxes, hyphens=frozenset({1}))
    assert (page.text, page.origins) == ("a-\nb", (0, 1, None, 2))
    first, second = highlight(page, 0, 4)
    assert first.right == pytest.approx(0.55)
    assert second.top > first.top
    assert assemble("a\r\n\rb", {}) == ("a\n\nb", (0, 2, 3, 4))


def test_sentence_break_does_not_add_a_paragraph() -> None:
    boxes = {1: (40, 70, 45, 80), 4: (5, 30, 10, 40)}
    assert extract("A.\r\nB", boxes).text == "A.\nB"


def test_rotated_page_keeps_text_and_returns_displayed_positions() -> None:
    page = extract("$5001", row(5), raised=frozenset({4}), rotation=90)
    assert (page.text, page.raised, page.unaligned) == ("$5001", 0, 0)
    assert page.regions[0] == pytest.approx((0.5, 0, 0.6, 0.025))


def stacked(text: str, step: float, width: float = 0.02) -> list[Region]:
    boxes = {
        i: Region(0.5, 0.5 + step * i, 0.5 + width, 0.5 + step * i + 0.01)
        for i, char in enumerate(text)
        if not char.isspace()
    }
    page = PageText(text, tuple(range(len(text))), boxes, 0, 0, Counter())
    return highlight(page, 0, len(text))


@pytest.mark.parametrize("step", [0.01, -0.01])
def test_sideways_text_is_one_region_in_both_directions(step: float) -> None:
    (region,) = stacked("$500 m", step)
    assert region.bottom - region.top == pytest.approx(0.06)
    assert (region.left, region.right) == (0.5, 0.52)


def test_stacked_lines_stay_separate() -> None:
    assert len(stacked("1\n2\n3", 0.01)) == 3
    # A wide line above a narrow one is ordinary text, even without a line break.
    boxes = {0: Region(0.1, 0.1, 0.2, 0.11), 1: Region(0.1, 0.11, 0.12, 0.12)}
    assert len(highlight(PageText("ab", (0, 1), boxes, 0, 0, Counter()), 0, 2)) == 2


def test_index_drift_preserves_text_and_never_guesses_a_position() -> None:
    page = extract("a?b", row(4), native="xab-")
    assert (page.text, page.unaligned) == ("a?b", 1)
    assert page.origins == (1, None, 2)
    assert page.counts["unmapped"] == 1


def test_cropped_or_missing_boxes_have_no_region() -> None:
    page = extract("123", {0: (-20, 50, -5, 60), 1: (195, 50, 210, 60)})
    assert page.regions.keys() == {1}
    assert page.regions[1].right == 1
    assert page.counts["unplaced"] == 2
    assert highlight(page, 0, 1) == []
    for start, end in ((0, 0), (2, 1), (0, 4), (-1, 1)):
        with pytest.raises(ValueError, match="range"):
            highlight(page, start, end)


def test_comparison_reports_layout_changes_and_rejects_changed_numbers() -> None:
    raised = parsed("Net loss\n5.0", "One\ntwo", "Same", "Netloss")
    native = parsed("Net loss \n5.0", "One\n\ntwo", "Same", "Net loss")
    outcomes, pages = trial.compare(raised, raised, native)
    assert outcomes == {
        "whitespace_only": 1,
        "paragraph_breaks": 1,
        "identical": 1,
        "different": 1,
    }
    assert pages == [2, 4]
    with pytest.raises(ValueError):
        trial.compare(parsed("5.0"), parsed("5.0"), parsed("50"))


def test_placement_requires_one_line_at_the_expected_position() -> None:
    region = ["638.8", 96, 54, 96, 54]
    good = [0.1, 0.1, 0.2, 0.2]
    assert trial.placement(region, [[[0.7, 0.1, 0.8, 0.2]], [good]])
    assert not trial.placement(region, [[good, good]])
    assert not trial.placement(region, [[[0.7, 0.1, 0.8, 0.2]]])
    assert not trial.placement(region, [[[0, 0, 0.3, 0.3]]])
    assert not trial.placement(region, [])


def test_phrase_search_folds_whitespace_but_never_changes_words_or_numbers() -> None:
    text = "FY2028 / Target 638.8\nFY2028 /\nTarget 638.8"
    assert occurrences(text, "FY2028  /  Target") == [(0, 15), (22, 37)]
    assert occurrences(text, "638.8") == [(16, 21), (38, 43)]
    assert occurrences(text, "6388") == occurrences(text, "FY 2028") == []
    with pytest.raises(ValueError, match="empty"):
        occurrences(text, " ")


def row_boxes(text: str, starts: dict[int, tuple[float, float, float]]) -> dict[int, Region]:
    """Place runs of characters. Each start gives left, top and height."""
    boxes = {}
    left = top = height = 0.0
    for i, char in enumerate(text):
        if i in starts:
            left, top, height = starts[i]
        if not char.isspace():
            boxes[i] = Region(left, top, left + 0.005, top + height)
        left += 0.005
    return boxes


LOAN = "Loan repayment - (0.11) (3)\nAdjusted $7.15"


def move(text: str, **changes: tuple[float, float, float]) -> tuple[str, int]:
    marker = text.index("(3)")
    starts = {
        0: (0.1, 0.5, 0.02),
        text.index("-"): (0.7, 0.5, 0.02),
        text.index("(0"): (0.9, 0.5, 0.02),
        marker: changes.get("marker", (0.17, 0.498, 0.012)),
        text.index("A"): (0.1, 0.55, 0.02),
    }
    boxes = row_boxes(text, starts)
    result, origins, moved = attach_markers(text, tuple(range(len(text))), boxes)
    assert all(text[o] == c for c, o in zip(result, origins, strict=True) if o is not None)
    return result, moved


def test_displaced_superscript_marker_returns_to_its_label() -> None:
    result, moved = move(LOAN)
    assert (result, moved) == ("Loan repayment(3) - (0.11) \nAdjusted $7.15", 1)


@pytest.mark.parametrize(
    "marker",
    [
        (0.94, 0.5, 0.02),  # A negative amount in its own column
        (0.17, 0.5, 0.02),  # Full height, so not a superscript
        (0.5, 0.498, 0.012),  # Far from any label
        (0.17, 0.6, 0.012),  # Displayed on another line
    ],
)
def test_other_parenthesized_numbers_never_move(marker: tuple[float, float, float]) -> None:
    assert move(LOAN, marker=marker) == (LOAN, 0)


def test_comparison_accepts_only_a_recorded_marker_move() -> None:
    old = parsed("Loan - (0.11) (3)")
    new = parsed("Loan(3) - (0.11)")
    with pytest.raises(ValueError):
        trial.compare(old, old, new)
    recorded = new.model_copy(update={"changes": {"marker": 1}})
    assert trial.compare(old, old, recorded) == ({"marker": 1}, [1])
    wrong = parsed("Loan(3) - (0.12)").model_copy(update={"changes": {"marker": 1}})
    with pytest.raises(ValueError):
        trial.compare(old, old, wrong)
