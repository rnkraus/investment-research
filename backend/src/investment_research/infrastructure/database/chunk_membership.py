"""Store whole-block retrieval layouts inside a caller-owned transaction."""

from uuid import uuid4

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from investment_research.modules.processing.chunk_layout import PackedChunk
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ChunkSourceRangeRow,
)


class LayoutMismatchError(ValueError):
    """The persisted layout cannot be replayed against its canonical blocks."""


def insert_layout(db: Session, batch: ChunkSetRow, plans: tuple[PackedChunk, ...]) -> None:
    if not plans or any(not plan.members for plan in plans):
        raise LayoutMismatchError
    keys = dict(
        workspace_id=batch.workspace_id,
        document_version_id=batch.document_version_id,
        processing_run_id=batch.processing_run_id,
        chunk_set_id=batch.id,
    )
    chunks = []
    ranges: list[dict[str, object]] = []
    for i, plan in enumerate(plans):
        key = uuid4()
        chunks.append(
            dict(
                **keys,
                id=key,
                ordinal=i,
                text=plan.text,
                token_count=len(plan.text.split()),
                structure_block_id=plan.members[0].block_id,
                created_at=batch.created_at,
            )
        )
        ranges.extend(
            dict(
                **keys,
                chunk_id=key,
                ordinal=j,
                structure_block_id=m.block_id,
                chunk_start=m.start,
                chunk_end=m.end,
            )
            for j, m in enumerate(plan.members)
        )
    db.execute(insert(ChunkRow), chunks)
    db.execute(insert(ChunkSourceRangeRow), ranges)


def verify_layout(
    db: Session, batch: ChunkSetRow, expected: tuple[PackedChunk, ...]
) -> tuple[ChunkRow, ...]:
    """Compare persisted order, source identities and ranges, also on replay."""
    scope = batch.workspace_id
    chunks = db.scalars(
        select(ChunkRow)
        .where(ChunkRow.workspace_id == scope, ChunkRow.chunk_set_id == batch.id)
        .order_by(ChunkRow.ordinal)
    ).all()
    if len(chunks) != len(expected):
        raise LayoutMismatchError
    for i, (actual, plan) in enumerate(zip(chunks, expected, strict=True)):
        if (
            actual.ordinal != i
            or actual.text != plan.text
            or actual.structure_block_id != plan.members[0].block_id
        ):
            raise LayoutMismatchError
    r = ChunkSourceRangeRow
    stored = db.execute(
        select(r.chunk_id, r.ordinal, r.structure_block_id, r.chunk_start, r.chunk_end)
        .join(ChunkRow, ChunkRow.id == r.chunk_id)
        .where(r.workspace_id == scope, r.chunk_set_id == batch.id)
        .order_by(ChunkRow.ordinal, r.ordinal)
    ).all()
    wanted = [
        (chunk.id, j, m.block_id, m.start, m.end)
        for chunk, plan in zip(chunks, expected, strict=True)
        for j, m in enumerate(plan.members)
    ]
    if [tuple(item) for item in stored] != wanted:
        raise LayoutMismatchError
    return tuple(chunks)
