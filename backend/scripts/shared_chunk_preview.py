"""Offline comparison of an active PDF/text layout with a rollback-only candidate."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import select

from investment_research.infrastructure.database.chunk_membership import (
    LayoutMismatchError,
    insert_layout,
    verify_layout,
)
from investment_research.infrastructure.database.session import SessionFactory
from investment_research.modules.documents.domain import (
    DocumentLifecycleState,
    OriginalMediaType,
    SourceLocatorKind,
)
from investment_research.modules.documents.persistence import (
    DocumentRow,
    DocumentVersionRow,
    OriginalArtifactRow,
)
from investment_research.modules.evidence.contracts import BoundCandidate, BoundMember
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.domain import ProcessingState, StructureBlock
from investment_research.modules.processing.persistence import (
    ChunkSetRow,
    ProcessingRunRow,
    StructureBlockRow,
)
from investment_research.modules.processing.preview_layout import (
    PREVIEW_CHUNKER,
    build_preview_layout,
    preview_config,
)
from investment_research.modules.research.contracts import CanonicalCandidateSource


def preview_members(
    sessions: SessionFactory, context: WorkspaceContext, active_set_id: UUID
) -> tuple[BoundCandidate, ...]:
    """Return detached comparison inputs with synthetic candidate IDs, never live evidence."""
    scope = context.workspace_id
    with sessions() as db:
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        active = db.execute(
            select(
                ChunkSetRow,
                DocumentRow.id,
                OriginalArtifactRow.media_type,
                DocumentRow.document_type,
            ).where(
                ChunkSetRow.id == active_set_id,
                ChunkSetRow.workspace_id == scope,
                ChunkSetRow.is_active.is_(True),
                ProcessingRunRow.workspace_id == scope,
                ProcessingRunRow.id == ChunkSetRow.processing_run_id,
                ProcessingRunRow.document_version_id == ChunkSetRow.document_version_id,
                ProcessingRunRow.state.in_(
                    (ProcessingState.LEXICAL_READY, ProcessingState.SEARCHABLE)
                ),
                DocumentVersionRow.workspace_id == scope,
                DocumentVersionRow.id == ChunkSetRow.document_version_id,
                DocumentRow.workspace_id == scope,
                DocumentRow.id == DocumentVersionRow.document_id,
                DocumentRow.current_version_id == DocumentVersionRow.id,
                DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
                OriginalArtifactRow.workspace_id == scope,
                OriginalArtifactRow.document_version_id == DocumentVersionRow.id,
                OriginalArtifactRow.checksum_sha256 == DocumentVersionRow.content_sha256,
                OriginalArtifactRow.media_type.in_(
                    (OriginalMediaType.PDF, OriginalMediaType.PLAIN_TEXT)
                ),
            )
        ).one_or_none()
        if active is None:
            raise LayoutMismatchError
        old, document_id, media, document_type = active
        locator = (
            SourceLocatorKind.PDF_PAGE
            if media == OriginalMediaType.PDF
            else SourceLocatorKind.TEXT_PASSAGE
        )
        blocks = tuple(
            StructureBlock.model_validate(row, from_attributes=True)
            for row in db.scalars(
                select(StructureBlockRow)
                .where(
                    StructureBlockRow.workspace_id == scope,
                    StructureBlockRow.document_version_id == old.document_version_id,
                    StructureBlockRow.processing_run_id == old.processing_run_id,
                )
                .order_by(StructureBlockRow.ordinal)
            )
        )
        plans = build_preview_layout(blocks, locator=locator, document_type=document_type)
        batch = ChunkSetRow(
            id=uuid4(),
            workspace_id=scope,
            processing_run_id=old.processing_run_id,
            document_version_id=old.document_version_id,
            chunker_version=PREVIEW_CHUNKER,
            chunking_config_version=preview_config(document_type),
            lexical_config_version=old.lexical_config_version,
            is_active=False,
            created_at=datetime.now(UTC),
        )
        db.add(batch)
        db.flush()
        insert_layout(db, batch, plans)
        chunks = verify_layout(db, batch, plans)
        by_id = {b.id: b for b in blocks}
        result = []
        for chunk, plan in zip(chunks, plans, strict=True):
            members = tuple(
                BoundMember(i, m.start, by_id[m.block_id]) for i, m in enumerate(plan.members)
            )
            source = CanonicalCandidateSource(
                retrieval_candidate_id=uuid4(),
                chunk_id=chunk.id,
                document_id=document_id,
                document_version_id=old.document_version_id,
                structure_block_id=chunk.structure_block_id,
                source_locator_kind=locator,
                page_number=members[0].block.page_number,
                text=chunk.text,
            )
            result.append(BoundCandidate(source, members))
        db.rollback()
        return tuple(result)
