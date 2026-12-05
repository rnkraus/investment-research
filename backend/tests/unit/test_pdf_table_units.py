"""Scope PDF table scales to an explicit and unambiguous original page header."""

import pytest

from investment_research.modules.processing.pdf_table_units import (
    PDF_TABLE_PAGE_BLOCK_LIMIT,
    has_table_number_rows,
    pdf_page_table_unit_header,
)

ROW = "Research and development expenses  12,500    9,000"


@pytest.mark.parametrize("header", ["(Millions)", "(in thousands, except per share amounts)"])
def test_header_applies_to_a_later_table_row_on_the_page(header: str) -> None:
    blocks = (f"CONDENSED FINANCIAL STATEMENTS\n{header}", *(["Other table rows"] * 10), ROW)
    assert has_table_number_rows(ROW)
    assert pdf_page_table_unit_header(blocks) == header


@pytest.mark.parametrize(
    "blocks",
    [
        ("No unit header", ROW),
        ("A different table starts here", "(in millions)", ROW),
        ("(in thousands)", ROW, "(in millions)"),
        (f"{ROW}\n(Millions)",),
        ("(Millions)", *([ROW] * PDF_TABLE_PAGE_BLOCK_LIMIT)),
    ],
)
def test_ambiguous_missing_or_unbounded_pages_do_not_supply_a_header(
    blocks: tuple[str, ...],
) -> None:
    assert pdf_page_table_unit_header(blocks) is None


def test_running_prose_does_not_count_as_a_table_row() -> None:
    assert not has_table_number_rows("Expenses were $12,500 in 2026 and $9,000 in 2025.")
