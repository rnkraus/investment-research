"""Load one complete table of a published SEC extraction to read the labels of its values."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from investment_research.modules.processing.domain import StructureBlock
from investment_research.modules.processing.html_publication import verify_manifest_block
from investment_research.modules.processing.html_tables import (
    HTML_TABLE_TITLE_BLOCKS,
    HtmlCell,
    HtmlTable,
    read_html_table,
    text_above,
)
from investment_research.modules.processing.persistence import StructureBlockRow
from investment_research.modules.sec.sources import SecSourceUnavailableError

# A larger table stays without a reading instead of slowing down an answer.
TABLE_CELL_LIMIT = 5_000


def _table_number(entry: dict[str, object]) -> int | None:
    cell = entry.get("cell")
    return cell[0] if isinstance(cell, list) and cell and isinstance(cell[0], int) else None


def table_entries(
    manifest: Sequence[dict[str, object]], ordinal: int
) -> list[dict[str, object]] | None:
    """Select the table of one block and the text above it. Older extractions have no spans."""
    table = next((_table_number(each) for each in manifest if each["ordinal"] == ordinal), None)
    if table is None:
        return None
    places = [place for place, each in enumerate(manifest) if _table_number(each) == table]
    first, last = places[0], places[-1]
    if (
        len(places) > TABLE_CELL_LIMIT
        or last - first + 1 != len(places)
        or any("grid" not in manifest[place] for place in places)
    ):
        return None
    return list(manifest[max(0, first - HTML_TABLE_TITLE_BLOCKS) : last + 1])


def load_html_table(
    db: Session,
    workspace_id: UUID,
    version_id: UUID,
    run_id: UUID,
    entries: Sequence[dict[str, object]],
) -> HtmlTable:
    """Read a table from its canonical blocks. Every block must match the manifest."""
    row = StructureBlockRow
    blocks = {
        block.ordinal: StructureBlock.model_validate(block, from_attributes=True)
        for block in db.scalars(
            select(row).where(
                row.workspace_id == workspace_id,
                row.document_version_id == version_id,
                row.processing_run_id == run_id,
                row.ordinal.in_([each["ordinal"] for each in entries]),
            )
        )
    }
    if len(blocks) != len(entries):
        raise SecSourceUnavailableError
    checked = [
        (block.id, verify_manifest_block(block, entry))
        for entry, block in zip(entries, (blocks[key] for key in sorted(blocks)), strict=True)
    ]
    table = _table_number(entries[-1])
    cells: list[HtmlCell] = []
    above: list[tuple[int | None, str]] = []
    previous: int | None = None
    for block_id, block in checked:
        if block.cell is not None and block.cell[0] == table and block.grid is not None:
            start, end, rows = block.grid
            cells.append(
                HtmlCell(
                    block_id=block_id,
                    row=block.cell[1],
                    row_end=block.cell[1] + rows,
                    start=start,
                    end=end,
                    text=block.text,
                    gap=block.ordinal > 0 and previous != block.ordinal - 1,
                )
            )
        else:
            above.append((block.cell[0] if block.cell else None, block.text))
        previous = block.ordinal
    return read_html_table(cells, text_above(above))
