"""Recheck the current source, execution, provider ledger and delivery in one transaction."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from investment_research.modules.delivery.domain import OutboxKind
from investment_research.modules.delivery.persistence import OutboxEventRow
from investment_research.modules.documents.domain import DocumentLifecycleState, OriginalMediaType
from investment_research.modules.documents.persistence import DocumentRow, OriginalArtifactRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.domain import (
    ProviderOperationErrorCode,
    ProviderOperationKind,
    ProviderOperationState,
)
from investment_research.modules.operations.persistence import ProviderOperationRow
from investment_research.modules.processing.application import (
    ProcessingRunConflictError,
    ProcessingRunUnavailableError,
)
from investment_research.modules.processing.domain import ProcessingRun
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ProcessingRunRow,
    latest_processing_run_order,
)
from investment_research.modules.processing.retry import (
    ProcessingRecovery,
    RetryProcessing,
    resume_indexing,
    retry_allowed,
)
from investment_research.modules.sec.html_extraction import RUN_PARSER
from investment_research.modules.sec.persistence import SecHtmlExtractionRow

from .outbox import SqlAlchemyOutboxRepository
from .session import SessionFactory


def _published(db: Session, run: ProcessingRun, media: str) -> bool:
    """Only reuse active output. Never send withheld HTML or inactive chunks."""
    scope = run.workspace_id
    if media == "text/html":
        extraction = db.scalar(
            select(SecHtmlExtractionRow.status).where(
                SecHtmlExtractionRow.workspace_id == scope,
                SecHtmlExtractionRow.processing_run_id == run.id,
                SecHtmlExtractionRow.document_version_id == run.document_version_id,
            )
        )
        if run.parser_version != RUN_PARSER or extraction not in (
            "SUCCESS",
            "SUCCESS_WITH_WARNINGS",
        ):
            return False
    elif run.parser_version == RUN_PARSER or media not in tuple(OriginalMediaType):
        return False
    return (
        db.scalar(
            select(ChunkSetRow.id)
            .join(ChunkRow, ChunkRow.chunk_set_id == ChunkSetRow.id)
            .where(
                ChunkSetRow.workspace_id == scope,
                ChunkSetRow.processing_run_id == run.id,
                ChunkSetRow.document_version_id == run.document_version_id,
                ChunkSetRow.lexical_config_version == run.lexical_config_version,
                ChunkSetRow.chunker_version == run.chunker_version,
                ChunkSetRow.chunking_config_version == run.chunking_config_version,
                ChunkSetRow.is_active.is_(True),
                ChunkRow.workspace_id == scope,
                ChunkRow.processing_run_id == run.id,
                ChunkRow.document_version_id == run.document_version_id,
            )
            .limit(1)
        )
        is not None
    )


def _rejected(db: Session, run: ProcessingRun) -> bool:
    """Do not replay completed batches or calls of uncertain outcome."""
    op = ProviderOperationRow
    attempts = db.execute(
        select(op.state, op.safe_error_code).where(
            op.workspace_id == run.workspace_id,
            op.processing_run_id == run.id,
            op.operation == ProviderOperationKind.DOCUMENT_EMBEDDING,
        )
    ).all()
    return bool(attempts) and all(
        state == ProviderOperationState.FAILED and code == ProviderOperationErrorCode.CONFIGURATION
        for state, code in attempts
    )


@dataclass(frozen=True, slots=True)
class PostgresProcessingRecovery:
    sessions: SessionFactory
    enabled: bool
    include_sec_html: bool

    def inspect(self, context: WorkspaceContext, version: UUID) -> ProcessingRecovery:
        return self._check(context, version, None)

    def submit(
        self, context: WorkspaceContext, version: UUID, command: RetryProcessing
    ) -> ProcessingRecovery:
        return self._check(context, version, command)

    def _check(
        self, context: WorkspaceContext, version: UUID, command: RetryProcessing | None
    ) -> ProcessingRecovery:
        scope = context.workspace_id
        with self.sessions.begin() as db:
            source = (
                select(OriginalArtifactRow.media_type)
                .select_from(DocumentRow)
                .join(
                    OriginalArtifactRow,
                    OriginalArtifactRow.document_version_id == DocumentRow.current_version_id,
                )
                .where(
                    DocumentRow.workspace_id == scope,
                    DocumentRow.current_version_id == version,
                    DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
                    OriginalArtifactRow.workspace_id == scope,
                )
            )
            latest = (
                select(ProcessingRunRow)
                .where(
                    ProcessingRunRow.workspace_id == scope,
                    ProcessingRunRow.document_version_id == version,
                )
                .order_by(*latest_processing_run_order())
                .limit(1)
            )
            delivery = (
                select(OutboxEventRow)
                .where(
                    OutboxEventRow.workspace_id == scope,
                    OutboxEventRow.kind == OutboxKind.PROCESS_DOCUMENT,
                )
                .order_by(OutboxEventRow.generation.desc())
                .limit(1)
            )
            if command is not None:
                source = source.with_for_update(of=DocumentRow)
                latest = latest.with_for_update()
                delivery = delivery.with_for_update()
            media = db.scalar(source)
            if media is None or (media == "text/html" and not self.include_sec_html):
                raise ProcessingRunUnavailableError
            row = db.scalar(latest)
            if row is None:
                raise ProcessingRunUnavailableError
            run = row.to_domain()
            receipt = db.scalar(delivery.where(OutboxEventRow.processing_run_id == run.id))
            event = receipt.to_domain() if receipt else None
            retry = None
            message = run.error_summary
            if (
                self.enabled
                and event is not None
                and retry_allowed(run, event)
                and _published(db, run, media)
                and _rejected(db, run)
            ):
                if command is None:
                    retry = RetryProcessing(processing_run_id=run.id, attempt=run.attempt_count)
                    if message == "Dense indexing failed safely":
                        message = (
                            "Embedding request rejected. Check the document API key, "
                            "permissions and quota."
                        )
                else:
                    run, successor = resume_indexing(run, event, command, datetime.now(UTC))
                    row.apply_state(run)
                    stored = SqlAlchemyOutboxRepository(db).add_processing_event(context, successor)
                    if stored != successor:
                        raise ProcessingRunConflictError
                    message = None
            elif command is not None:
                raise ProcessingRunConflictError
            return ProcessingRecovery(
                document_version_id=version,
                processing_run_id=run.id,
                state=run.state,
                error_summary=message,
                retry=retry,
            )
