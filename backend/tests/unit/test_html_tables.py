"""Labels of SEC table values: rows, column levels, units, and values that stay without labels."""

from collections import defaultdict
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from investment_research.infrastructure.evidence import sec_tables
from investment_research.infrastructure.evidence.sec_tables import load_html_table, table_entries
from investment_research.infrastructure.parsing.sec_html import extract_html
from investment_research.modules.processing.html_tables import (
    HtmlCell,
    HtmlTable,
    HtmlTableValue,
    read_html_table,
    text_above,
)
from investment_research.modules.sec.sources import SecSourceUnavailableError


def read(markup: str) -> tuple[HtmlTable, dict[str, list[HtmlTableValue]], list[str]]:
    """Parse markup and read its last table. Return values by text, and all unresolved texts."""
    result = extract_html(markup.encode())
    withheld = set(result.withheld_ordinals)
    blocks = [block for block in result.blocks if block.ordinal not in withheld]
    table = max(block.cell[0] for block in blocks if block.cell)
    cells, above = [], []
    for block in blocks:
        if block.cell and block.cell[0] == table:
            assert block.grid is not None
            cells.append(
                HtmlCell(
                    UUID(int=block.ordinal + 1),
                    block.cell[1],
                    block.cell[1] + block.grid[2],
                    block.grid[0],
                    block.grid[1],
                    block.text,
                    gap=block.ordinal - 1 in withheld,
                )
            )
        else:
            above.append((block.cell[0] if block.cell else None, block.text))
    read_table = read_html_table(cells, text_above(above))
    values = defaultdict(list)
    for value in read_table.values.values():
        values[value.text].append(value)
    texts = {cell.block_id: cell.text for cell in cells}
    return read_table, values, sorted(texts[each] for each in read_table.unresolved)


def row(*cells: str) -> str:
    """Build a row. A leading number and a bar set the column span of a cell."""
    parts = []
    for cell in cells:
        span, bar, text = cell.partition("|")
        parts.append(f'<td colspan="{span}">{text}</td>' if bar else f"<td>{cell}</td>")
    return f"<tr>{''.join(parts)}</tr>"


def table(*rows: str) -> str:
    return f"<table>{''.join(rows)}</table>"


TWO_LEVELS = (
    row("", "4|Three Months Ended", "4|Nine Months Ended"),
    row("", "2|Sep 26, 2026", "2|Sep 27, 2025", "2|Sep 26, 2026", "2|Sep 27, 2025"),
)


def test_value_gets_row_section_all_column_levels_title_and_unit() -> None:
    result, values, unresolved = read(
        "<p>CONDENSED CONSOLIDATED STATEMENTS OF OPERATIONS</p>"
        "<p>(Millions except per share amounts)</p>"
        + table(
            *TWO_LEVELS,
            row("Cost of sales:"),
            row("Products", "$", "10", "$", "20", "$", "30", "$", "40"),
            row("Loss", "", "(1", "", ")", "", "5", "", "6"),
        )
    )
    (value,) = values["30"]
    assert value.row == "Products"
    assert value.section == "Cost of sales:"
    assert value.columns == ("Nine Months Ended", "Sep 26, 2026")
    assert value.shown == "$30"
    assert result.unit == "(Millions except per share amounts)"
    assert result.title.startswith("CONDENSED CONSOLIDATED STATEMENTS OF OPERATIONS")
    assert unresolved == []
    # Dollar signs are no values of their own.
    assert len(result.signs) == 4


def test_brackets_and_percent_signs_in_their_own_cells_belong_to_the_value() -> None:
    _, values, _ = read(
        table(
            row("", "3|2026", "3|2025"),
            row("Operating loss", "$", "(12.5", ")", "$", "(9.1", ")"),
            row("Margin", "", "41.0", "%", "", "39.5", "%"),
        )
    )
    assert values["(12.5"][0].shown == "$(12.5)"
    assert values["39.5"][0].shown == "39.5%"
    assert values["39.5"][0].columns == ("2025",)


def test_equal_row_labels_differ_by_their_section() -> None:
    _, values, unresolved = read(
        table(
            row("", "2026", "2025"),
            row("Earnings per share"),
            row("Basic", "1.10", "1.00"),
            row("Shares"),
            row("Basic", "500", "490"),
        )
    )
    assert values["1.10"][0].section == "Earnings per share"
    assert values["500"][0].section == "Shares"
    assert not unresolved


def test_a_section_ends_with_its_own_total() -> None:
    _, values, _ = read(
        table(
            row("", "2026", "2025"),
            row("Current assets:"),
            row("Cash", "100", "90"),
            row("Total liquid current assets", "110", "95"),
            row("Inventories", "20", "10"),
            row("Total current assets", "130", "105"),
            row("Deferred tax assets", "40", "30"),
        )
    )
    sections = {text: values[text][0].section for text in ("100", "20", "130", "40")}
    assert sections == dict.fromkeys(("100", "20", "130"), "Current assets:") | {"40": None}


def test_a_heading_beside_the_column_labels_names_the_first_rows() -> None:
    _, values, _ = read(
        table(
            row("", "2|Three Months Ended June 30, 2026"),
            row("REPORTED EARNINGS", "Pre-Tax", "After-Tax"),
            row("Upstream", "130", "100"),
            row("ADJUSTED EARNINGS"),
            row("Upstream", "150", "120"),
        )
    )
    assert values["100"][0].section == "REPORTED EARNINGS"
    assert values["120"][0].section == "ADJUSTED EARNINGS"


@pytest.mark.parametrize("corner", ["(Unaudited)", "(In millions)", "Year Ended December 31,"])
def test_a_note_unit_or_period_beside_the_column_labels_is_no_section(corner: str) -> None:
    _, values, _ = read(table(row(corner, "2026", "2025"), row("Cash flow", "100", "90")))
    assert values["100"][0].section is None


def test_equal_labels_without_a_difference_are_withheld() -> None:
    _, values, unresolved = read(
        table(
            row("", "2026", "2025"),
            row("Stock-based compensation", "10", "9"),
            row("Gross profit", "50", "40"),
            row("Stock-based compensation", "30", "20"),
        )
    )
    assert unresolved == ["10", "20", "30", "9"]
    assert set(values) == {"50", "40"}


@pytest.mark.parametrize(
    "rows",
    [
        # Two amounts below one label.
        (row("", "2|2026"), row("Revenue", "10", "20")),
        # No label above the second column.
        (row("", "2026", ""), row("Revenue", "10", "20")),
        # No labels at all, but several values.
        (row("Revenue", "10", "20"),),
    ],
)
def test_unclear_columns_are_withheld(rows: tuple[str, ...]) -> None:
    _, values, unresolved = read(table(*rows))
    assert "20" in unresolved
    assert "20" not in values


def test_column_for_two_durations_is_withheld() -> None:
    _, values, unresolved = read(
        table(
            row("", "2|Three and Nine Months Ended October 31, 2026"),
            row("", "Common Stock", "Total"),
            row("Shares issued", "4", "97"),
        )
    )
    assert not values
    assert unresolved == ["4", "97"]


def test_amount_and_share_below_one_year_are_told_apart_by_the_percent_sign() -> None:
    _, values, unresolved = read(
        table(
            row("", "3|2026", "3|2025"),
            row("United States", "$", "2,348", "39 %", "$", "1,859", "38 %"),
            row("China", "", "1,392", "23", "", "1,019", "21"),
        )
    )
    assert values["23"][0].columns == ("2026", "%")
    assert values["1,392"][0].columns == ("2026",)
    assert not unresolved


def test_period_in_a_row_of_its_own_applies_to_the_rows_below() -> None:
    _, values, unresolved = read(
        table(
            row("", "EMEA", "Total"),
            row("Nine Months Ended October 2, 2026"),
            row("Revenue", "10", "20"),
            row("Nine Months Ended September 26, 2025"),
            row("Revenue", "8", "15"),
        )
    )
    assert values["15"][0].columns == ("Nine Months Ended September 26, 2025", "Total")
    assert values["10"][0].columns == ("Nine Months Ended October 2, 2026", "EMEA")
    assert not unresolved


def test_period_row_that_contradicts_the_column_labels_is_withheld() -> None:
    _, values, unresolved = read(
        table(
            row("", "July 27, 2024", "July 26, 2025"),
            row("Loans", "1", "2"),
            row("July 25, 2026"),
            row("Leases", "3", "4"),
        )
    )
    assert set(values) == {"1", "2"}
    assert unresolved == ["3", "4"]


def test_changes_name_the_balance_above_them() -> None:
    _, values, _ = read(
        table(
            row("", "Common Stock", "Total"),
            row("Balance as of June 27, 2026", "100", "300"),
            row("Net income", "0", "50"),
            row("Balance as of September 26, 2026", "100", "350"),
            row("Net income", "0", "60"),
        )
    )
    assert values["50"][0].section == "Balance as of June 27, 2026"
    assert values["60"][0].section == "Balance as of September 26, 2026"


def test_repeated_column_labels_replace_the_earlier_ones() -> None:
    _, values, unresolved = read(
        table(
            *TWO_LEVELS,
            row("Revenue", "", "10", "", "20", "", "30", "", "40"),
            row("", "4|Twelve Months Ended", "4|Six Months Ended"),
            row("", "2|Dec 26, 2026", "2|Dec 27, 2025", "2|Jun 27, 2026", "2|Jun 28, 2025"),
            row("Revenue", "", "11", "", "21", "", "31", "", "41"),
        )
    )
    assert values["10"][0].columns == ("Three Months Ended", "Sep 26, 2026")
    assert values["31"][0].columns == ("Six Months Ended", "Jun 27, 2026")
    assert not unresolved


def test_lower_labels_alone_do_not_keep_an_old_upper_label() -> None:
    _, values, unresolved = read(
        table(
            *TWO_LEVELS,
            row("Revenue", "", "10", "", "20", "", "30", "", "40"),
            row("", "2|Dec 26, 2026", "2|Dec 27, 2025", "2|Jun 27, 2026", "2|Jun 28, 2025"),
            row("Revenue", "", "11", "", "21", "", "31", "", "41"),
        )
    )
    assert "11" not in values
    assert unresolved == ["11", "21", "31", "41"]


def test_row_span_keeps_the_label_of_later_rows() -> None:
    _, values, unresolved = read(
        "<table><tr><td rowspan='2'></td><td rowspan='2'>Total</td><td colspan='2'>2026</td></tr>"
        "<tr><td>Cloud</td><td>Devices</td></tr>" + row("Revenue", "60", "40", "20") + "</table>"
    )
    assert values["60"][0].columns == ("Total",)
    assert values["20"][0].columns == ("2026", "Devices")
    assert not unresolved


def test_one_value_without_column_labels_is_named_by_its_row() -> None:
    _, values, unresolved = read(table(row("Q4 revenue outlook", "$58 billion"), row("Sites", "6")))
    assert values["$58 billion"][0].columns == ()
    assert values["6"][0].columns == ()
    assert values["6"][0].row == "Sites"
    assert not unresolved


@pytest.mark.parametrize(
    "text",
    ["$58 billion", "$1.10 - $1.20", "approximately 45%", "$9.0 billion +/- $300 million", "2.5x"],
)
def test_outlook_amounts_are_values(text: str) -> None:
    _, values, unresolved = read(table(row("", "Q4 2026"), row("Revenue", text)))
    assert values[text][0].columns == ("Q4 2026",)
    assert not unresolved


@pytest.mark.parametrize("label", ["2026", "2026E", "2026-2027", "2026 to 2030", "9/5/2026", "Q4"])
def test_periods_are_column_labels_and_no_values(label: str) -> None:
    _, values, _ = read(table(row("", label, "Change"), row("Revenue", "5", "1")))
    assert values["5"][0].columns == (label,)


def test_unit_of_one_column_is_not_the_unit_of_the_table() -> None:
    result, values, _ = read(
        table(
            row("", "Shares", "Intrinsic Value (in thousands)"),
            row("Granted", "198,968,610", "12"),
        )
    )
    assert result.unit is None
    assert values["12"][0].columns == ("Intrinsic Value (in thousands)",)


def test_two_declared_units_leave_the_unit_open() -> None:
    result, _, _ = read(
        table(row("(In millions)"), row("", "2026"), row("A", "1"), row("(In thousands)"))
    )
    assert result.unit is None


def test_unit_can_close_a_long_sentence_and_ends_at_the_previous_table() -> None:
    sentence = "The " + "very " * 80 + "long notes were as follows (in millions, except rates):"
    result, _, _ = read(f"<p>{sentence}</p>" + table(row("", "2026"), row("Notes", "5")))
    assert result.unit == "(in millions, except rates)"
    result, _, _ = read(
        "<p>(In thousands)</p>"
        + table(row("", "2026"), row("Notes", "5"))
        + "<p>Other</p>"
        + table(row("", "2026"), row("Bonds", "6"))
    )
    assert (result.title, result.unit) == ("Other", None)


STRUCK = "<s>$42</s>"


def test_withheld_label_next_to_a_value_makes_the_labels_uncertain() -> None:
    _, values, unresolved = read(
        table(
            row("", "2026", "2025"),
            row("Basic", "1", "2"),
            row(f"Diluted{STRUCK}"),
            row("Shares", "3", "4"),
            row("Other:"),
            row("Interest", "5", "6"),
        )
    )
    assert unresolved == ["3", "4"]
    assert set(values) == {"1", "2", "5", "6"}


def test_withheld_column_label_makes_all_values_uncertain() -> None:
    _, values, unresolved = read(
        table(
            row("", f"2|Nine Months{STRUCK}"),
            row("", "2026", "2025"),
            row("Revenue", "1", "2"),
        )
    )
    assert not values
    assert unresolved == ["1", "2"]


def test_split_cell_has_no_reading() -> None:
    parts = [
        HtmlCell(UUID(int=1), 1, 2, 2, 3, "2026"),
        HtmlCell(UUID(int=2), 2, 3, 1, 2, "Revenue"),
        HtmlCell(UUID(int=3), 2, 3, 2, 3, "10"),
        HtmlCell(UUID(int=4), 2, 3, 2, 3, "11"),
    ]
    result = read_html_table(parts)
    assert not result.values
    assert result.unresolved == {UUID(int=3), UUID(int=4)}


def test_reading_hides_source_text_in_logs() -> None:
    result, _, _ = read(table(row("", "2026"), row("Secret label", "77")))
    assert "Secret" not in repr(result)
    assert "77" not in repr(result)


def entry(ordinal: int, cell: list[int] | None, grid: list[int] | None = None) -> dict[str, object]:
    found: dict[str, object] = {"ordinal": ordinal, "cell": cell}
    return found | ({"grid": grid} if grid else {})


def test_table_entries_select_one_table_and_the_text_above(monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = [
        entry(0, None),
        entry(1, [1, 1, 1], [1, 2, 1]),
        entry(3, None),
        entry(4, [2, 1, 1], [1, 2, 1]),
        entry(5, [2, 1, 2], [2, 3, 1]),
        entry(6, None),
    ]
    found = table_entries(manifest, 5)
    assert found is not None
    assert [each["ordinal"] for each in found] == [0, 1, 3, 4, 5]
    assert table_entries(manifest, 6) is None
    monkeypatch.setattr(sec_tables, "TABLE_CELL_LIMIT", 1)
    assert table_entries(manifest, 5) is None


def test_older_extractions_without_spans_have_no_reading() -> None:
    assert table_entries([entry(0, [1, 1, 1]), entry(1, [1, 1, 2])], 0) is None


def test_missing_canonical_block_blocks_the_reading() -> None:
    db = cast(Session, SimpleNamespace(scalars=lambda _: []))
    with pytest.raises(SecSourceUnavailableError):
        load_html_table(db, UUID(int=1), UUID(int=2), UUID(int=3), [entry(0, [1, 1, 1])])
