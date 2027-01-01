"""Check which line gives a paragraph of an SEC document its period."""

from uuid import UUID

import pytest

from investment_research.modules.processing.html_periods import (
    HTML_PERIOD_REACH,
    HtmlText,
    period_lines,
)

LINE = "Third Quarter 2031 Highlights"
VALUE = "\u2022Free cash flow was $4.4 billion."


def found(*texts: str | tuple[str, ...], skip: int | None = None) -> str | None:
    """Return the line of the last paragraph. A tuple is a table, `skip` a withheld block."""
    blocks = []
    ordinal = 0
    for place, text in enumerate(texts):
        ordinal += place == skip
        for part in text if isinstance(text, tuple) else (text,):
            blocks.append(HtmlText(UUID(int=ordinal), ordinal, part, isinstance(text, tuple)))
            ordinal += 1
    return period_lines(blocks).get(blocks[-1].block_id)


@pytest.mark.parametrize(
    "line",
    [
        LINE,
        "Third Quarter of Fiscal Year 2031 Summary",
        "Fiscal Q1 2031 Highlights",
        "RESULTS OF OPERATIONS \u2013 Three Months Ended September 30, 2031",
        "Three months ended June 30, 2031, compared with three months ended June 30, 2030",
        "HALDEN REPORTS FIRST QUARTER FISCAL YEAR 2031 RESULTS",
        "Financial guidance for full-year 2031 reflects the following:",
        "Fiscal year ended June 30, 2031",
    ],
)
def test_a_line_with_a_complete_period_applies_to_the_paragraphs_below(line: str) -> None:
    assert found(line, VALUE) == line
    assert found(line, "\u2022Net sales rose by 4%.", "Segments", VALUE) == line


@pytest.mark.parametrize(
    "text",
    [
        "Free cash flow was $4.4 billion in 2031.",
        "Demand for our products remained strong.",
        "27",
    ],
)
def test_a_paragraph_with_a_year_or_without_a_number_gets_no_line(text: str) -> None:
    assert found(LINE, text) is None


@pytest.mark.parametrize(
    "line",
    [
        "2031 CEO Performance Award",
        "The following table presents activity for the quarter ended June 30, 2031",
        "in the third quarter of 2031 compared with the",
        "We expect to close in the third quarter of 2031.",
        "Highlights of the quarter",
        "For the quarterly period ended September 30, 2031",
        "For the nine months ended September 30, 2031 and 2030",
        "Full-year 2031 net sales expected to be about $44 billion",
        "Halden Provides Third Quarter 2031 Business Update",
        "HALDEN INVESTOR PRESENTATION Q3 2031",
    ],
)
def test_other_lines_name_no_period_for_the_text_below(line: str) -> None:
    assert found(line, VALUE) is None


@pytest.mark.parametrize(
    "line",
    [
        "Note 9 \u2013 Leases",
        "9. Leases",
        "Item 3. Market Risk",
        "Liquidity and Capital Resources",
        "ECONOMIC CONDITIONS",
        "2031 CEO Performance Award",
        "Q4 2031 Investor Update",
    ],
)
def test_a_new_section_ends_the_period(line: str) -> None:
    assert found(LINE, line, VALUE) is None


def test_a_new_section_with_a_number_does_not_get_the_old_period() -> None:
    assert found(LINE, "Note 22. Net income per share") is None


def test_a_page_footer_changes_nothing() -> None:
    footer = "Halden Inc. | Q2 2031 Form 10-Q | 7"
    assert found(LINE, footer, VALUE) == LINE
    assert found(footer, VALUE) is None


def test_the_nearest_line_counts() -> None:
    later = "Nine Months Ended September 30, 2031"
    assert found(LINE, VALUE, later, VALUE) == later


def test_a_line_that_introduces_a_table_belongs_to_the_table() -> None:
    table = ("Revenue", "1,234")
    intro = "Sales for the third quarter 2031 were as follows:"
    assert found(intro, table, VALUE) is None
    assert found(intro, VALUE) == intro
    # A heading above a table also covers the text below the table.
    assert found(LINE, table, VALUE) == LINE


def test_withheld_text_in_between_leaves_the_period_open() -> None:
    assert found(LINE, VALUE, VALUE, skip=2) is None
    assert found(LINE, VALUE, VALUE, skip=0) == LINE


def test_a_line_does_not_reach_far_down() -> None:
    assert found(LINE, *["Text."] * (HTML_PERIOD_REACH - 1), VALUE) == LINE
    assert found(LINE, *["Text."] * HTML_PERIOD_REACH, VALUE) is None
