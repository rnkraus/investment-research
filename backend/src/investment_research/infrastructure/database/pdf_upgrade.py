"""Stage one confirmed PDF replacement without changing the active search generation."""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID, uuid4, uuid5

from sqlalchemy import select
from sqlalchemy.orm import Session

from investment_research.modules.delivery.domain import OutboxEvent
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
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import ProviderBudgetPolicy
from investment_research.modules.processing.application import (
    M1_PROCESSING_PROFILE,
    ProcessingProfile,
    ProcessingRunConflictError,
    ProcessingRunUnavailableError,
    create_captured_processing_run,
)
from investment_research.modules.processing.chunk_layout import PackedChunk
from investment_research.modules.processing.domain import (
    ProcessingRun,
    ProcessingState,
    StructureBlock,
)
from investment_research.modules.processing.pdf_preview import (
    ConfirmPdfUpgrade,
    PdfLayoutPreview,
    reread_target,
)
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ProcessingRunRow,
    StructureBlockRow,
)
from investment_research.modules.processing.preview_layout import (
    PREVIEW_CHUNKER,
    build_preview_layout,
    preview_config,
)

from .chunk_membership import insert_layout, verify_layout
from .outbox import SqlAlchemyOutboxRepository
from .pdf_preview import PreviousSpaces, preview_pdf, read_pdf_blocks, saved_chunks
from .sec_sources import lock_source_workspace
from .session import SessionFactory


def _lock_current(db: Session, scope: UUID, version: UUID) -> None:
    lock_source_workspace(db, scope)
    if (
        db.scalar(
            select(DocumentRow.id)
            .where(
                DocumentRow.workspace_id == scope,
                DocumentRow.current_version_id == version,
                DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
            )
            .with_for_update()
        )
        is None
    ):
        raise ProcessingRunUnavailableError


def queue_pdf(
    db: Session,
    context: WorkspaceContext,
    version: UUID,
    budget: ProviderBudgetPolicy,
    command: ConfirmPdfUpgrade,
    reread: ProcessingProfile | None = None,
) -> UUID:
    scope = context.workspace_id
    _lock_current(db, scope, version)
    key = uuid5(scope, f"pdf-layout:{command.request_id}")
    r = ProcessingRunRow
    prior = db.scalar(select(r).where(r.workspace_id == scope, r.id == key))
    if prior is not None:
        if (
            prior.document_version_id != version
            or prior.replaces_run_id != command.expected_run
            or _confirmed_config(prior) != command.preview_config
            or prior.embedding_config_version != command.embedding_config_version
        ):
            raise ProcessingRunConflictError
        return key
    old = db.scalar(
        select(r)
        .where(
            r.workspace_id == scope, r.document_version_id == version, r.id == command.expected_run
        )
        .with_for_update()
    )
    if old is None:
        raise ProcessingRunUnavailableError
    try:
        quote = preview_pdf(db, context, version, old.id, budget, enabled=True, reread=reread)
    except ProcessingRunUnavailableError:
        # The document and expected run exist in this workspace but the old
        # active set may have changed since the user reviewed the estimate.
        raise ProcessingRunConflictError from None
    if (
        not quote.can_submit
        or command.preview_config != quote.preview_config
        or command.embedding_config_version != quote.embedding_config_version
        or command.with_retries_micro_usd != quote.with_retries_micro_usd
    ):
        raise ProcessingRunConflictError
    return enqueue_pdf(db, context, old, quote, key, reread)


def _confirmed_config(run: ProcessingRunRow) -> str:
    if run.chunker_version == PREVIEW_CHUNKER:
        return run.chunking_config_version
    return reread_target(run.parser_version, run.parser_config_version, run.chunking_config_version)


def enqueue_pdf(
    db: Session,
    context: WorkspaceContext,
    old: ProcessingRunRow,
    quote: PdfLayoutPreview,
    key: UUID,
    reread: ProcessingProfile | None = None,
) -> UUID:
    """Persist one previously locked and verified quote in the caller's transaction."""
    version = quote.document_version_id
    scope = context.workspace_id
    now = datetime.now(UTC)
    if old.created_at >= now:
        # The catalog shows the newest searchable run.
        raise ProcessingRunConflictError
    profile = reread or replace(
        M1_PROCESSING_PROFILE,
        parser_version=old.parser_version,
        parser_config_version=old.parser_config_version,
        chunker_version=PREVIEW_CHUNKER,
        chunking_config_version=quote.preview_config,
    )
    candidate = ProcessingRunRow.from_domain(
        create_captured_processing_run(
            context=context,
            document_version_id=version,
            processing_run_id=key,
            created_at=now,
            profile=profile,
        )
    )
    candidate.replaces_run_id = old.id
    db.add(candidate)
    db.flush()
    event = OutboxEvent.for_processing(workspace_id=scope, processing_run_id=key, created_at=now)
    if SqlAlchemyOutboxRepository(db).add_processing_event(context, event) != event:
        raise ProcessingRunConflictError
    return key


def process_claimed_pdf(
    sessions: SessionFactory,
    context: WorkspaceContext,
    run: ProcessingRun,
    *,
    previous_spaces: PreviousSpaces = frozenset(),
) -> ProcessingRun:
    """Reuse the immutable page text and offsets. Keep each run's block IDs independent."""
    scope, version = context.workspace_id, run.document_version_id
    with sessions.begin() as db:
        _lock_current(db, scope, version)
        row = db.scalar(
            select(ProcessingRunRow)
            .where(ProcessingRunRow.workspace_id == scope, ProcessingRunRow.id == run.id)
            .with_for_update()
        )
        now = datetime.now(UTC)
        if (
            row is None
            or row.to_domain() != run
            or row.replaces_run_id is None
            or run.state != ProcessingState.PARSING
            or run.lease_id is None
            or run.lease_expires_at is None
            or run.lease_expires_at <= now
            or run.chunker_version != PREVIEW_CHUNKER
            or run.embedding_config_version != M1_PROCESSING_PROFILE.embedding_config_version
            or run.dense_index_config_version != M1_PROCESSING_PROFILE.dense_index_config_version
        ):
            raise ProcessingRunConflictError
        inputs = read_pdf_blocks(db, context, version, row.replaces_run_id, previous_spaces)
        category, originals = inputs.category, inputs.blocks
        if run.chunking_config_version != preview_config(category):
            raise ProcessingRunConflictError
        blocks = tuple(
            b.model_copy(update={"id": uuid4(), "processing_run_id": run.id, "created_at": now})
            for b in originals
        )
        if inputs.existing is None:
            plans = build_preview_layout(
                blocks, locator=SourceLocatorKind.PDF_PAGE, document_type=category
            )
        else:
            ids = {a.id: b.id for a, b in zip(originals, blocks, strict=True)}
            plans = tuple(
                PackedChunk(
                    plan.text, tuple(replace(m, block_id=ids[m.block_id]) for m in plan.members)
                )
                for plan in inputs.existing
            )
        batch = ChunkSetRow(
            id=uuid4(),
            workspace_id=scope,
            document_version_id=version,
            processing_run_id=run.id,
            chunker_version=run.chunker_version,
            chunking_config_version=run.chunking_config_version,
            lexical_config_version=run.lexical_config_version,
            is_active=False,
            created_at=now,
        )
        db.add_all(StructureBlockRow.from_domain(block) for block in blocks)
        db.add(batch)
        db.flush()
        insert_layout(db, batch, plans)
        verify_layout(db, batch, plans)
        if run.lease_expires_at <= datetime.now(UTC):
            raise ProcessingRunConflictError
        ready = run.mark_lexical_ready_for_indexing(lease_id=run.lease_id)
        row.apply_state(ready)
        return ready


def lock_current_pdf(db: Session, run: ProcessingRun) -> bool:
    """Fence deletion, category changes and version switches at promotion."""
    d, v, a = DocumentRow, DocumentVersionRow, OriginalArtifactRow
    scope = run.workspace_id
    category = db.scalar(
        select(d.document_type)
        .select_from(d)
        .join(v, (v.document_id == d.id) & (v.id == d.current_version_id))
        .join(a, a.document_version_id == v.id)
        .where(
            d.workspace_id == scope,
            v.workspace_id == scope,
            a.workspace_id == scope,
            v.id == run.document_version_id,
            d.lifecycle_state == DocumentLifecycleState.ACTIVE,
            a.media_type == OriginalMediaType.PDF,
            a.checksum_sha256 == v.content_sha256,
        )
        .with_for_update(nowait=True)
    )
    if category is None or preview_config(category) != run.chunking_config_version:
        return False
    batch = db.scalar(
        select(ChunkSetRow).where(
            ChunkSetRow.workspace_id == scope,
            ChunkSetRow.processing_run_id == run.id,
            ChunkSetRow.document_version_id == run.document_version_id,
        )
    )
    if batch is None:
        return False
    b = StructureBlockRow
    blocks = tuple(
        StructureBlock.model_validate(row, from_attributes=True)
        for row in db.scalars(
            select(b)
            .where(
                b.workspace_id == scope,
                b.processing_run_id == run.id,
                b.document_version_id == run.document_version_id,
            )
            .order_by(b.ordinal)
        )
    )
    predecessor = db.scalar(
        select(ChunkSetRow).where(
            ChunkSetRow.workspace_id == scope,
            ChunkSetRow.document_version_id == run.document_version_id,
            ChunkSetRow.is_active.is_(True),
            ChunkSetRow.lexical_config_version == run.lexical_config_version,
        )
    )
    if predecessor is None:
        return False
    if predecessor.chunker_version == PREVIEW_CHUNKER:
        plans = saved_chunks(db, batch, blocks)
        original_texts = db.scalars(
            select(ChunkRow.text)
            .where(ChunkRow.workspace_id == scope, ChunkRow.chunk_set_id == predecessor.id)
            .order_by(ChunkRow.ordinal)
        ).all()
        return [plan.text for plan in plans] == list(original_texts)
    plans = build_preview_layout(blocks, locator=SourceLocatorKind.PDF_PAGE, document_type=category)
    verify_layout(db, batch, plans)
    return bool(plans)
