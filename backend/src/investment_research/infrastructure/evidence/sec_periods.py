"""Load the text above a passage of a published SEC extraction to find its period line."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from investment_research.modules.processing.domain import StructureBlock
from investment_research.modules.processing.html_periods import (
    HTML_PERIOD_REACH,
    HtmlText,
    needs_period,
    period_lines,
)
from investment_research.modules.processing.html_publication import verify_manifest_block
from investment_research.modules.processing.persistence import StructureBlockRow
from investment_research.modules.sec.sources import SecSourceUnavailableError


def period_entries(
    manifest: Sequence[dict[str, object]], members: Sequence[StructureBlock]
) -> list[dict[str, object]] | None:
    """Select the passage and the text above it, if one of its paragraphs needs a period."""
    wanted = {block.ordinal for block in members if needs_period(block.text)}
    if not any(each["ordinal"] in wanted and each.get("cell") is None for each in manifest):
        return None
    places = {each["ordinal"]: place for place, each in enumerate(manifest)}
    first, last = places[members[0].ordinal], places[members[-1].ordinal]
    texts = 0
    while first > 0 and texts < HTML_PERIOD_REACH:
        first -= 1
        texts += manifest[first].get("cell") is None
    return list(manifest[first : last + 1])


def load_period_lines(
    db: Session,
    workspace_id: UUID,
    version_id: UUID,
    run_id: UUID,
    entries: Sequence[dict[str, object]],
) -> dict[UUID, str]:
    """Read the lines from canonical blocks. Every text block must match the manifest."""
    row = StructureBlockRow
    texts = {int(str(each["ordinal"])): each for each in entries if each.get("cell") is None}
    blocks = {
        block.ordinal: StructureBlock.model_validate(block, from_attributes=True)
        for block in db.scalars(
            select(row).where(
                row.workspace_id == workspace_id,
                row.document_version_id == version_id,
                row.processing_run_id == run_id,
                row.ordinal.in_(texts),
            )
        )
    }
    if blocks.keys() != texts.keys():
        raise SecSourceUnavailableError
    for ordinal, block in blocks.items():
        verify_manifest_block(block, texts[ordinal])
    return period_lines(
        HtmlText(
            block_id=UUID(str(each["id"])),
            ordinal=(ordinal := int(str(each["ordinal"]))),
            text=blocks[ordinal].text if ordinal in blocks else "",
            in_table=ordinal not in blocks,
        )
        for each in entries
    )
