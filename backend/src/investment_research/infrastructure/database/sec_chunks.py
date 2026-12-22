"""Private SEC chunk publication from committed extraction records."""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.application import (
    M0_0_PROCESSING_PROFILE,
    M1_PROCESSING_PROFILE,
)
from investment_research.modules.processing.domain import ProcessingRun, ProcessingState
from investment_research.modules.processing.html_chunking import (
    HTML_CHUNKER,
    READABLE_CONFIGS,
    HtmlChunk,
    build_html_chunks,
)
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ChunkSourceRangeRow,
    ProcessingRunRow,
)
from investment_research.modules.sec.sources import SecSourceUnavailableError

from .sec_extraction import SecHtmlExtractionService
from .session import transactional_session


def _verify(db: Session, batch: ChunkSetRow, expected: tuple[HtmlChunk, ...]) -> None:
    """Compare persisted order, source identities and ranges, also on replay."""
    scope = batch.workspace_id
    chunks = db.scalars(
        select(ChunkRow)
        .where(ChunkRow.workspace_id == scope, ChunkRow.chunk_set_id == batch.id)
        .order_by(ChunkRow.ordinal)
    ).all()
    if len(chunks) != len(expected):
        raise SecSourceUnavailableError
    for i, (actual, plan) in enumerate(zip(chunks, expected, strict=True)):
        if (
            actual.ordinal != i
            or actual.text != plan.text
            or actual.structure_block_id != plan.members[0].block_id
        ):
            raise SecSourceUnavailableError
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
        raise SecSourceUnavailableError


def process_claimed_html(
    service: SecHtmlExtractionService, context: WorkspaceContext, run: ProcessingRun
) -> ProcessingRun | None:
    """Keep the original job lease through extraction, publication and dense handoff."""
    if not run.dense_indexing_enabled or run.lease_id is None:
        raise SecSourceUnavailableError
    owned = replace(service, claim=run)
    summary = owned.extract(context, run.id)
    if summary.status == "REVIEW_REQUIRED":
        return None
    if _publish(owned, context, run.id, indexing_lease=run.lease_id) is None:
        return None
    return run.mark_lexical_ready_for_indexing(lease_id=run.lease_id)


def publish_html_chunks(
    service: SecHtmlExtractionService, context: WorkspaceContext, run_id: UUID
) -> UUID | None:
    """Publish a staged run once. No external I/O, dispatch or dense indexing."""
    return _publish(service, context, run_id, indexing_lease=None)


def _publish(
    service: SecHtmlExtractionService,
    context: WorkspaceContext,
    run_id: UUID,
    *,
    indexing_lease: UUID | None,
) -> UUID | None:
    """Validate the source and atomically publish a complete chunk set."""
    scope = context.workspace_id
    policy = M1_PROCESSING_PROFILE if indexing_lease is not None else M0_0_PROCESSING_PROFILE
    with transactional_session(service.sessions) as db:
        source = service.load_chunk_input(db, context, run_id, allow_ready=True)
        if source is None:
            return None
        version = source.segments[0][0].block.document_version_id
        row = db.scalar(
            select(ProcessingRunRow)
            .where(
                ProcessingRunRow.workspace_id == scope,
                ProcessingRunRow.document_version_id == version,
            )
            .order_by(ProcessingRunRow.created_at.desc(), ProcessingRunRow.id.desc())
            .limit(1)
        )
        if row is None or row.id != run_id:
            raise SecSourceUnavailableError
        run = row.to_domain()
        if (
            run.chunker_version != HTML_CHUNKER
            or run.chunking_config_version not in READABLE_CONFIGS
            or run.dense_indexing_enabled != (indexing_lease is not None)
            or (
                indexing_lease is not None
                and (
                    run.embedding_config_version != policy.embedding_config_version
                    or run.dense_index_config_version != policy.dense_index_config_version
                    or run.lexical_config_version != policy.lexical_config_version
                )
            )
        ):
            raise SecSourceUnavailableError
        plans = build_html_chunks(source, config=run.chunking_config_version)
        if not plans:
            return None
        active = db.scalars(
            select(ChunkSetRow)
            .where(
                ChunkSetRow.workspace_id == scope,
                ChunkSetRow.document_version_id == version,
                ChunkSetRow.lexical_config_version == run.lexical_config_version,
                ChunkSetRow.is_active.is_(True),
            )
            .with_for_update()
        ).one_or_none()
        if row.replaces_run_id is not None:
            if (
                indexing_lease is None
                or active is None
                or active.processing_run_id != row.replaces_run_id
            ):
                raise SecSourceUnavailableError
            active = db.scalars(
                select(ChunkSetRow).where(
                    ChunkSetRow.workspace_id == scope,
                    ChunkSetRow.document_version_id == version,
                    ChunkSetRow.processing_run_id == run_id,
                    ChunkSetRow.is_active.is_(False),
                )
            ).one_or_none()
        if run.state == ProcessingState.LEXICAL_READY:
            if (
                run.lease_id != indexing_lease
                or active is None
                or active.processing_run_id != run_id
                or active.chunker_version != HTML_CHUNKER
                or active.chunking_config_version != run.chunking_config_version
            ):
                raise SecSourceUnavailableError
            _verify(db, active, plans)
            return active.id

        # Offline callers claim here. A queued job already owns the locked PARSING run.
        now = datetime.now(UTC)
        lease = indexing_lease or uuid4()
        if service.claim is not None:
            if run != service.claim or run.lease_id != indexing_lease:
                raise SecSourceUnavailableError
            owned = run
        else:
            owned = run.claim_for_processing(
                lease_id=lease,
                claimed_at=now,
                lease_expires_at=now + policy.lease_duration,
                maximum_attempts=policy.maximum_attempts,
            )
        if active is not None:
            if active.processing_run_id == run_id or indexing_lease is not None:
                raise SecSourceUnavailableError
            active.is_active = False
            db.flush()
        batch = ChunkSetRow(
            id=uuid4(),
            workspace_id=scope,
            document_version_id=version,
            processing_run_id=run_id,
            chunker_version=HTML_CHUNKER,
            chunking_config_version=run.chunking_config_version,
            lexical_config_version=run.lexical_config_version,
            is_active=row.replaces_run_id is None,
            created_at=now,
        )
        db.add(batch)
        db.flush()
        keys = dict(
            workspace_id=scope,
            document_version_id=version,
            processing_run_id=run_id,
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
                    created_at=now,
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
        _verify(db, batch, plans)
        completed = datetime.now(UTC)
        if owned.lease_expires_at is None or completed >= owned.lease_expires_at:
            raise SecSourceUnavailableError
        row.apply_state(
            owned.mark_lexical_ready_for_indexing(lease_id=lease)
            if indexing_lease is not None
            else owned.mark_lexical_ready(lease_id=lease, completed_at=completed)
        )
        return batch.id
