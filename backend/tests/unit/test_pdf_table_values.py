"""Check with synthetic rows which value the application assigns to which column."""

from time import perf_counter

import pytest

from investment_research.modules.processing.pdf_table_values import (
    ASSIGNED_ROW_LIMIT,
    asked_rows,
    asked_words,
    is_value_row,
    read_rows,
    shown_rows,
    stated_rows,
    table_columns,
)
from investment_research.modules.processing.search_context import count_columns, row_values
from investment_research.modules.processing.value_positions import value_ends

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
    assert stated_rows(read_rows(ROWS, 2), COLUMNS, "Changes were a loss of $1,250 million.") == (
        "Fair value changes on equity investments | June 30, 2031: $(1,250) | June 30, 2030: $820",
    )
    # A number must match as a whole, and a row with an empty cell has no sure column.
    assert stated_rows(read_rows(ROWS, 2), COLUMNS, "It was 125 and 7.") == ()
    many = "\n".join(f"Item {name} 5 6" for name in "abcdefgh")
    assert len(stated_rows(read_rows(many, 2), COLUMNS, "It was 5.")) == ASSIGNED_ROW_LIMIT


@pytest.mark.parametrize(
    ("question", "label"),
    [
        ("What were net other items?", "Net other items"),
        ("How large was the fair value change on equity investments?", "Fair value changes on"),
        ("How many hours of service teams were billed?", "Hours of Service teams"),
    ],
)
def test_a_question_gets_the_row_that_it_names(question: str, label: str) -> None:
    (row,) = asked_rows(read_rows(ROWS, 2), COLUMNS, question)
    assert row.startswith(label)
    assert asked_words(ROWS, 2, question) >= 3


@pytest.mark.parametrize(
    "question", ["", "What was the interest income?", "What was the gross profit?"]
)
def test_a_question_without_a_clear_row_gets_none(question: str) -> None:
    assert asked_rows(read_rows(ROWS, 2), COLUMNS, question) == ()
    assert asked_words(ROWS, 2, question) == 0


def test_rows_with_the_same_label_are_not_assigned() -> None:
    text = "Cloud\nOperating margin 5 6\nMobile\nOperating margin 7 8"
    question = "What was the operating margin of the mobile unit?"

    assert asked_rows(read_rows(text, 2), COLUMNS, question) == ()
    assert asked_words(text, 2, question) == 2


THREE = ("June 30, 2031", "June 30, 2030", "Change")
PLACES = {0: 5_000, 1: 6_000, 2: 7_000}


def placed(*rows: tuple[str, tuple[int, ...]]) -> tuple[str, tuple[int, ...]]:
    """Join lines and give every number the printed edge of its column. Other edges stay."""
    text = "\n".join(line for line, _ in rows)
    edges = tuple(PLACES.get(place, place) for _, places in rows for place in places)
    assert len(edges) == len(value_ends(text))
    return text, edges


def test_the_printed_position_finds_the_empty_cell() -> None:
    text, edges = placed(
        ("Net sales $ 910 $ 820 11%", (0, 1, 2)),
        ("Costs 1 2 3", (0, 1, 2)),
        ("Interest, net (12) (9)", (0, 1)),
        ("Adjustment (1) 4 5", (900, 0, 2)),
        ("Loss on sale \u2014 \u2014 (30)", (0, 1, 2)),
        ("Rent 5 6", (0, 5_500)),
        ("Page 5", (2,)),
    )
    columns = table_columns(text, 3, edges)
    assert columns == (5_000, 6_000, 7_000)
    rows = read_rows(text, 3, edges, columns)

    assert [(row.label, row.values) for row in rows] == [
        ("Net sales", ("$910", "$820", "11%")),
        ("Costs", ("1", "2", "3")),
        ("Interest, net", ("(12)", "(9)", None)),
        # A number far left of the columns is a footnote of the label.
        ("Adjustment (1)", ("4", None, "5")),
        ("Loss on sale", ("\u2014", "\u2014", "(30)")),
        # Without a clear position nobody knows the column.
        ("Rent", ()),
        ("Page", ()),
    ]
    assert text[rows[2].start : rows[2].end] == "Interest, net (12) (9)"
    assert stated_rows(rows, THREE, "Interest was 9.") == (
        "Interest, net | June 30, 2031: (12) | June 30, 2030: (9)",
    )
    # Without positions, the same rows stay unclear.
    assert [row.label for row in read_rows(text, 3) if not row.values] == [
        "Interest, net",
        "Rent",
        "Page",
    ]


def test_a_full_row_beside_the_columns_is_unclear() -> None:
    text, edges = placed(("Net sales 1 2 3", (0, 1, 2)), ("Costs 4 5 6", (0, 5_500, 2)))

    first, second = read_rows(text, 3, edges, (5_000, 6_000, 7_000))
    assert first.values == ("1", "2", "3")
    assert second.values == ()


def test_positions_of_another_number_rule_are_ignored() -> None:
    text = "Net sales 1 2"

    assert table_columns(text, 2, (5_000,)) is None
    assert read_rows(text, 2, (5_000,), (5_000, 6_000))[0].values == ()


@pytest.mark.parametrize(
    ("line", "is_row"),
    [
        ("Earnings per share: $1.85 - $2.25", False),
        ("Margin 34.0 % \u2013 36.0 %", False),
        ("Costs $ 574 - $ 614 $ 520 - $ 540", False),
        # One sign can count for both ends.
        ("Earnings per share $1.85 \u2014 2.25", False),
        ("Margin 58 - 60%", False),
        ("Costs \u20ac10 - \u20ac12", False),
        # Without signs, or beside other values, the dash is an empty cell.
        ("Asset sales (9,405) \u2014 (767)", True),
        ("Asset sales 5% \u2014 3", True),
        ("Taxes $ 5 $ \u2014 $ 3", True),
        ("Revenue $82,886 - $70,066 - 18% -", True),
        ("Growth \u2014 14% \u2014 94% 96%", True),
        ("Margin 5% \u2014% 3%", True),
    ],
)
def test_a_range_is_one_value_and_no_row_of_a_table(line: str, is_row: bool) -> None:
    count = count_columns(line)

    assert is_value_row(line) is is_row
    (row,) = read_rows(line, count)
    assert bool(row.values) is is_row


@pytest.mark.parametrize("line", ["Margin 58% - 60%", "Earnings per share $1.85 - 2.25"])
def test_a_range_gets_no_columns_even_if_its_parts_stand_below_them(line: str) -> None:
    text, edges = placed(("Net sales 1 2 3", (0, 1, 2)), (line, (0, 1, 2)))
    rows = read_rows(text, 3, edges, table_columns(text, 3, edges))

    assert [bool(row.values) for row in rows] == [True, False]
    shown, unsure = shown_rows(rows, THREE, line)
    assert not shown and [row.start for row in unsure] == [text.index(line)]


def test_an_amount_and_its_percentage_may_share_a_label() -> None:
    text = "Operating income 5 6\nOperating income 7% 8%"
    question = "What was the operating income?"

    assert len(asked_rows(read_rows(text, 2), COLUMNS, question)) == 2


def test_the_answer_model_gets_the_named_row_and_every_row_with_an_empty_cell() -> None:
    lines: list[tuple[str, tuple[int, ...]]] = [
        ("Net sales 1 2 3", (0, 1, 2)),
        ("Costs 4 5 6", (0, 1, 2)),
    ]
    lines += [(f"Item {letter} 7 8", (0, 2)) for letter in "abcdefghijklm"]
    text, edges = placed(*lines, ("Note 9", (1,)))
    rows = read_rows(text, 3, edges, (5_000, 6_000, 7_000))
    shown, unsure = shown_rows(rows, THREE, "What were net sales?")

    assert shown[0].startswith("Net sales |")
    assert shown[1] == "Item a | June 30, 2031: 7 | Change: 8"
    assert not any(row.startswith("Costs") for row in shown)
    # Too many rows with an empty cell are withheld instead.
    assert [row.label for row in unsure] == ["Item m", "Note"]


@pytest.mark.parametrize("line", ["1 " * 50_000, "$ " * 50_000, "a 1 2 " * 17_000, "\n" * 100_000])
def test_hostile_text_stays_fast(line: str) -> None:
    started = perf_counter()
    rows = read_rows(line, 2)
    asked_rows(rows, COLUMNS, line)
    stated_rows(rows, COLUMNS, line)
    read_rows(line, 2, tuple(range(len(value_ends(line)))), (5_000, 7_000))

    assert perf_counter() - started < 5
