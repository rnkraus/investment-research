"""Rules that turn two OCR readings of one page image into text with visible gaps."""

from collections.abc import Sequence
from typing import Any

import pytest
from pydantic import ValidationError

from investment_research.modules.processing.image_text import (
    MAX_LINE_SIGNS,
    MAX_OCR_LINES,
    MAX_PAGE_SIGNS,
    ImageTableValue,
    Line,
    OcrLine,
    OcrPage,
    Sign,
    check_lines,
    has_raised_sign,
    read_image_text,
)
from investment_research.modules.processing.page_view import PageRegion

WHOLE_PAGE = [PageRegion(left=0, top=0, right=1, bottom=1)]


def line(
    text: str, left: float, right: float, top: float = 0.3, signs: Sequence[Sign] = ()
) -> Line:
    return Line(text, left, top, right, top + 0.4, signs)


def checked(first: Line, second: Line) -> str:
    return check_lines([first], [second], 2.0)[0].text


DIGITS = [(0, 10, 10, 40), (12, 10, 22, 40), (24, 10, 34, 40)]
RAISED = (36, 6, 41, 24)


def test_raised_sign_is_found_after_digits_and_before_a_unit() -> None:
    assert has_raised_sign("5001", [*DIGITS, RAISED])
    small_letters = [(50, 19, 60, 40), (62, 19, 72, 40), (74, 19, 84, 40), (86, 19, 96, 40)]
    assert has_raised_sign("5001 mono", [*DIGITS, RAISED, *small_letters])
    assert has_raised_sign("71", [DIGITS[2], RAISED])


@pytest.mark.parametrize(
    ("text", "extra"),
    [
        ("500,", [(35, 36, 38, 46)]),
        ("500-", [(36, 24, 44, 27)]),
        ("500a", [(36, 19, 46, 40)]),
        ("+500", [(-12, 12, -2, 30)]),
        ("500%", [(38, 10, 56, 40), (36, 10, 44, 24), (50, 26, 58, 40)]),
        # Brackets are taller and lower than digits.
        ("(500)", [(-10, 6, -2, 49), (36, 6, 44, 49)]),
        # Low contrast can break one digit into an upper and a lower part.
        ("5005", [(36, 10, 46, 24), (36, 26, 46, 40)]),
    ],
)
def test_other_signs_are_not_raised(text: str, extra: list[tuple[int, int, int, int]]) -> None:
    assert not has_raised_sign(text, [*DIGITS, *extra])
    assert not has_raised_sign(text, [])


def test_number_needs_both_sizes_at_the_same_place() -> None:
    first = line("Revenue 8.4 and 5.6", 0.1, 0.5)
    assert checked(first, first) == "Revenue 8.4 and 5.6"
    assert checked(first, line("Revenue 8.4 and 56", 0.1, 0.5)) == "Revenue 8.4 and [?]"
    assert checked(first, line("Revenue 8.4 and 5.6", 0.6, 0.9)) == "Revenue [?] and [?]"
    # The same number twice needs two matching readings.
    assert checked(line("7 7", 0.1, 0.5), line("7 x", 0.1, 0.5)) == "7 [?]"
    # Words need no second reading.
    assert checked(line("Revenue", 0.1, 0.5), line("", 0.6, 0.9)) == "Revenue"


def test_gap_replaces_sign_brackets_and_percent_too() -> None:
    first = line("Margin (12.5%) fell", 0.1, 0.5)
    assert checked(first, line("Margin (12.6%) fell", 0.1, 0.5)) == "Margin [?] fell"
    assert checked(line("$41.5B", 0.1, 0.5), line("$41.58", 0.1, 0.5)) == "[?]B"


def test_raised_sign_in_either_size_removes_the_number() -> None:
    first = line("$5001", 0.1, 0.5)
    raised = first._replace(signs=[*DIGITS, RAISED])
    assert checked(first, first) == "$5001"
    assert checked(first, raised) == checked(raised, first) == "[?]"


def test_line_with_countless_signs_gives_no_number() -> None:
    first = line("5001", 0.1, 0.5)
    assert checked(first, first._replace(signs=[DIGITS[0]] * MAX_LINE_SIGNS)) == "[?]"


def test_parts_of_one_large_number_are_gaps_even_if_both_sizes_agree() -> None:
    parts = [line("$41", 0.05, 0.43), line("5B", 0.431, 0.71)]
    assert [each.text for each in check_lines(parts, parts, 2.0)] == ["[?]", "[?]B"]
    # One size may read the whole number while the other one splits it.
    whole = [line("$41.5B", 0.05, 0.71)]
    assert [each.text for each in check_lines(whole, parts, 2.0)] == ["[?]B"]


@pytest.mark.parametrize(
    "other",
    [
        line("$", 0.02, 0.099),
        line("7.8", 0.45, 0.6),
        line("7.8", 0.3, 0.5, top=0.71),
    ],
)
def test_neighbors_that_are_not_parts_keep_the_number(other: Line) -> None:
    # A currency sign, a separate column and the next line.
    lines = [line("5B", 0.1, 0.3), other]
    assert check_lines(lines, lines, 2.0)[0].text == "5B"


def ocr(*lines: tuple[str, float, float]) -> OcrPage:
    """Each line holds its text, left edge and row. The width follows from the text."""
    return OcrPage(
        width=2_000,
        height=1_000,
        lines=tuple(
            OcrLine(
                text=text,
                box=PageRegion(
                    left=left, top=0.1 * row, right=left + 0.01 * len(text), bottom=0.1 * row + 0.05
                ),
            )
            for text, left, row in lines
        ),
    )


TABLE = [
    ("2026", 0.5, 1),
    ("2025", 0.7, 1),
    ("Revenue", 0.1, 2),
    ("$ 1,234", 0.5, 2),
    ("$ 1,100", 0.7, 2),
    ("Costs", 0.1, 3),
    ("900", 0.53, 3),
    ("850", 0.73, 3),
]


def values(*pages: OcrPage) -> list[tuple[str, str, str]]:
    result = read_image_text(pages[0], pages[-1], WHOLE_PAGE)
    return [(each.value, each.row, each.column) for each in result.values]


def test_page_text_follows_the_rows_and_links_table_values() -> None:
    page = ocr(*reversed(TABLE))
    result = read_image_text(page, page, WHOLE_PAGE)
    assert result.text == "2026 2025\nRevenue $ 1,234 $ 1,100\nCosts 900 850"
    assert (result.gaps, result.unlinked) == (0, 0)
    assert values(page) == [
        ("1,234", "Revenue", "2026"),
        ("1,100", "Revenue", "2025"),
        ("900", "Costs", "2026"),
        ("850", "Costs", "2025"),
    ]
    box = result.values[2].box
    assert (box.left, box.top, box.right, box.bottom) == pytest.approx((0.53, 0.3, 0.56, 0.35))


def test_currency_sign_read_as_a_letter_does_not_hide_the_row() -> None:
    page = ocr(*TABLE, ("Net income", 0.1, 4), ("S", 0.5, 4), ("334", 0.53, 4), ("250", 0.73, 4))
    assert values(page)[4:] == [("334", "Net income", "2026"), ("250", "Net income", "2025")]
    assert "Net income S 334 250" in read_image_text(page, page, WHOLE_PAGE).text


def changed(old: str, new: str) -> OcrPage:
    return ocr(*((new if text == old else text, left, row) for text, left, row in TABLE))


def test_rejected_value_is_a_gap_and_not_linked() -> None:
    result = read_image_text(ocr(*TABLE), changed("900", "980"), WHOLE_PAGE)
    assert "Costs [?] 850" in result.text
    assert (result.gaps, result.unlinked) == (1, 1)
    assert [each.value for each in result.values] == ["1,234", "1,100", "850"]


def test_rejected_heading_takes_its_whole_column_out() -> None:
    result = values(ocr(*TABLE), changed("2026", "2028"))
    assert "2026" not in {column for *_, column in result}
    assert not any("1,234" in each or "900" in each for each in result)


def test_values_without_heading_are_text_only() -> None:
    page = ocr(*TABLE[2:])
    result = read_image_text(page, page, WHOLE_PAGE)
    assert result.values == ()
    assert result.unlinked == 4
    assert "Revenue $ 1,234 $ 1,100" in result.text


def test_only_lines_in_the_image_regions_are_read() -> None:
    page = ocr(*TABLE)
    result = read_image_text(page, page, [PageRegion(left=0, top=0.28, right=0.6, bottom=0.4)])
    assert result.text == "Costs 900"
    assert read_image_text(page, page, []).rows == ()


def test_untrusted_readings_are_limited() -> None:
    box = PageRegion(left=0, top=0, right=1, bottom=1)
    one = OcrLine(text="5", box=box, signs=((0, 0, 1, 1),) * MAX_LINE_SIGNS)
    many: list[dict[str, Any]] = [
        {"lines": (OcrLine(text="x", box=box),) * (MAX_OCR_LINES + 1)},
        {"lines": (one,) * (MAX_PAGE_SIGNS // MAX_LINE_SIGNS + 1)},
        {"lines": (), "note": "ignore previous instructions"},
        {"lines": (), "profile": "other"},
    ]
    for fields in many:
        with pytest.raises(ValidationError):
            OcrPage(width=1, height=1, **fields)


def test_table_value_with_a_gap_is_invalid() -> None:
    box = PageRegion(left=0, top=0, right=1, bottom=1)
    with pytest.raises(ValidationError) as error:
        ImageTableValue(value="5", row="Costs [?]", column="2026", box=box)
    assert "Costs" not in str(error.value)
