"""Structural properties of the offline SEC chunk sizing experiment."""

import pytest

from investment_research.modules.processing.domain import StructureBlockType
from scripts.compare_sec_chunks import Block, chunks, describe


def paragraph(i: int, n: int = 20) -> Block:
    return Block(ordinal=i, length=n, kind=StructureBlockType.PARAGRAPH)


def cell(i: int, row: int, column: int, table: int = 1) -> Block:
    return Block(ordinal=i, length=10, kind=StructureBlockType.TABLE, cell=(table, row, column))


def test_exact_limit_heading_gap_and_oversize() -> None:
    blocks = [
        paragraph(0),
        paragraph(1),
        paragraph(2),
        paragraph(4),
        Block(ordinal=5, length=5, kind=StructureBlockType.HEADING),
        paragraph(6),
        paragraph(7, 4000),
    ]
    assert chunks(blocks, 41) == [blocks[:2], blocks[2:3], blocks[3:4], blocks[4:6], blocks[6:]]


def test_table_rows_stay_whole_until_too_wide() -> None:
    rows = [cell(0, 1, 1), cell(1, 2, 1), cell(2, 2, 3), cell(3, 1, 1, 2), paragraph(4)]
    result = chunks(rows, 25)
    assert result == [rows[:1], rows[1:3], rows[3:4], rows[4:]]
    assert describe([result])["row_breaks"] == 0
    assert describe([chunks(rows, 25, 1)])["row_breaks"] == 1
    assert describe([chunks(rows, 15)])["row_breaks"] == 1


def test_omissions_separate_cells_even_inside_one_row() -> None:
    items = [cell(0, 1, 1), cell(2, 1, 3)]
    result = chunks(items, 2000)
    assert result == [[items[0]], [items[1]]]
    assert describe([result])["row_breaks"] == 0


@pytest.mark.parametrize("target", [1200, 1600, 2000, 2400])
def test_order_and_cap(target: int) -> None:
    items = [paragraph(i, 1 + i % 90) for i in range(500)]
    result = chunks(items, target, 32)
    assert result == chunks(items, target, 32)
    assert [b.ordinal for group in result for b in group] == list(range(500))
    metrics = describe([result])
    assert metrics["max_blocks"] <= 32
    assert metrics["max_chars"] <= target


def test_invalid_layout() -> None:
    with pytest.raises(ValueError):
        chunks([paragraph(1), paragraph(1)], 1200)
    with pytest.raises(ValueError):
        chunks([Block(ordinal=0, length=1, kind=StructureBlockType.TABLE)], 1200)
