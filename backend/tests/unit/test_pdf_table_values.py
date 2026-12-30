"""Check with synthetic rows which value the application assigns to which column."""

from time import perf_counter

import pytest

from investment_research.modules.processing.pdf_table_values import (
    ASSIGNED_ROW_LIMIT,
    asked_rows,
    asked_words,
    stated_rows,
)
from investment_research.modules.processing.search_context import count_columns, row_values

COLUMNS = ("June 30, 2031", "June 30, 2030")
ROWS = """Other income:
Net other items (12) 35
Interest income 7
Hours of
Service teams 77 78
Fair value changes on equity
investments $ (1,250) $ 820
Margin 12 % \u2014%"""


@pytest.mark.parametrize(
    ("line", "label", "values"),
    [
        ("Net other items (12) 35", "Net other items", ("(12)", "35")),
        ("Taxes $ ( 694 ) $ 1,508", "Taxes", ("$(694)", "$1,508")),
        ("Margin 12 % \u2014%", "Margin", ("12%", "\u2014%")),
        ("Dividends \u2014 $ (5)", "Dividends", ("\u2014", "$(5)")),
        ("Current assets:", "Current assets:", ()),
    ],
)
def test_a_row_keeps_the_signs_of_its_values(
    line: str, label: str, values: tuple[str, ...]
) -> None:
    assert row_values(line) == (label, values)
    assert count_columns(line) == len(values)


def test_a_statement_gets_only_the_rows_that_share_a_number() -> None:
    assert stated_rows(ROWS, COLUMNS, "Changes were a loss of $1,250 million.") == (
        "Fair value changes on equity investments | June 30, 2031: $(1,250) | June 30, 2030: $820",
    )
    # A number must match as a whole, and a row with an empty cell has no sure column.
    assert stated_rows(ROWS, COLUMNS, "It was 125 and 7.") == ()
    many = "\n".join(f"Item {name} 5 6" for name in "abcdefgh")
    assert len(stated_rows(many, COLUMNS, "It was 5.")) == ASSIGNED_ROW_LIMIT


@pytest.mark.parametrize(
    ("question", "label"),
    [
        ("What were net other items?", "Net other items"),
        ("How large was the fair value change on equity investments?", "Fair value changes on"),
        ("How many hours of service teams were billed?", "Hours of Service teams"),
    ],
)
def test_a_question_gets_the_row_that_it_names(question: str, label: str) -> None:
    (row,) = asked_rows(ROWS, COLUMNS, question)
    assert row.startswith(label)
    assert asked_words(ROWS, COLUMNS, question) >= 3


@pytest.mark.parametrize(
    "question", ["", "What was the interest income?", "What was the gross profit?"]
)
def test_a_question_without_a_clear_row_gets_none(question: str) -> None:
    assert asked_rows(ROWS, COLUMNS, question) == ()
    assert asked_words(ROWS, COLUMNS, question) == 0


def test_rows_with_the_same_label_are_not_assigned() -> None:
    text = "Cloud\nOperating margin 5 6\nMobile\nOperating margin 7 8"
    question = "What was the operating margin of the mobile unit?"

    assert asked_rows(text, COLUMNS, question) == ()
    assert asked_words(text, COLUMNS, question) == 2


@pytest.mark.parametrize("line", ["1 " * 50_000, "$ " * 50_000, "a 1 2 " * 17_000, "\n" * 100_000])
def test_hostile_text_stays_fast(line: str) -> None:
    started = perf_counter()
    asked_rows(line, COLUMNS, line)
    stated_rows(line, COLUMNS, line)

    assert perf_counter() - started < 5
