"""Explicit, attempt-bound recovery of reviewed HTML or rejected indexing."""

from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from investment_research.modules.delivery.domain import (
    OUTBOX_MAX_GENERATIONS,
    OutboxEvent,
    OutboxState,
    outbox_event_id,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import ProviderBudgetPolicy
from investment_research.modules.processing.application import (
    M1_PROCESSING_PROFILE,
    ProcessingRunConflictError,
)
from investment_research.modules.processing.domain import ProcessingRun, ProcessingState
from investment_research.modules.processing.pdf_batch import (
    ConfirmPdfBatch,
    PdfBatchPreview,
    PdfBatchResult,
    PdfSelection,
)
from investment_research.modules.processing.pdf_preview import ConfirmPdfUpgrade, PdfLayoutPreview

from .preview_layout import PREVIEW_CHUNKER


class RetryProcessing(BaseModel):
    """The client must confirm the specific failed attempt it observed."""

    model_config = ConfigDict(extra="forbid")
    processing_run_id: UUID
    action: Literal["reparse_html"] | None = None
    attempt: int = Field(strict=True, ge=1, lt=M1_PROCESSING_PROFILE.maximum_attempts)


class ProcessingRecovery(BaseModel):
    document_version_id: UUID
    processing_run_id: UUID
    state: ProcessingState
    error_summary: str | None
    retry: RetryProcessing | None


class ProcessingRecoveryService(Protocol):
    def preview_pdf_batch(
        self, context: WorkspaceContext, selection: PdfSelection, budget: ProviderBudgetPolicy
    ) -> PdfBatchPreview: ...
    def queue_pdf_batch(
        self, context: WorkspaceContext, command: ConfirmPdfBatch, budget: ProviderBudgetPolicy
    ) -> PdfBatchResult: ...
    def pdf_batch_status(self, context: WorkspaceContext, request_id: UUID) -> PdfBatchResult: ...

    def queue_pdf(
        self,
        context: WorkspaceContext,
        version: UUID,
        budget: ProviderBudgetPolicy,
        command: ConfirmPdfUpgrade,
    ) -> UUID: ...

    def preview_pdf(
        self,
        context: WorkspaceContext,
        version: UUID,
        expected_run: UUID,
        budget: ProviderBudgetPolicy,
    ) -> PdfLayoutPreview: ...
    def preview_html(
        self, context: WorkspaceContext, version: UUID, budget: ProviderBudgetPolicy
    ) -> dict[str, str | int | bool]: ...

    def queue_html(
        self,
        context: WorkspaceContext,
        version: UUID,
        budget: ProviderBudgetPolicy,
        *,
        expected_run: UUID,
        request_id: UUID,
        expected_parser: str,
    ) -> UUID: ...

    def inspect(self, context: WorkspaceContext, version: UUID) -> ProcessingRecovery: ...

    def submit(
        self, context: WorkspaceContext, version: UUID, command: RetryProcessing
    ) -> ProcessingRecovery: ...


def retry_allowed(run: ProcessingRun, event: OutboxEvent | None) -> bool:
    profile = M1_PROCESSING_PROFILE
    return (
        run.state == ProcessingState.FAILED
        and run.chunker_version != PREVIEW_CHUNKER
        and run.attempt_count < profile.maximum_attempts
        and run.embedding_config_version == profile.embedding_config_version
        and run.dense_index_config_version == profile.dense_index_config_version
        and run.lexical_config_version == profile.lexical_config_version
        and event is not None
        and event.state == OutboxState.PUBLISHED
        and event.generation + 1 < OUTBOX_MAX_GENERATIONS
    )


def resume_indexing(
    run: ProcessingRun, event: OutboxEvent, command: RetryProcessing, now: datetime
) -> tuple[ProcessingRun, OutboxEvent]:
    """Hand off an unowned, immediately reclaimable lease. Only the worker spends an attempt."""
    if (
        command.action is not None
        or command.processing_run_id != run.id
        or command.attempt != run.attempt_count
        or not retry_allowed(run, event)
        or event.target_id != run.id
        or event.workspace_id != run.workspace_id
        or run.started_at is None
        or run.started_at >= now
    ):
        raise ProcessingRunConflictError
    resumed = ProcessingRun.model_validate(
        run.model_dump()
        | dict(
            state=ProcessingState.INDEXING,
            completed_at=None,
            error_summary=None,
            lease_id=uuid4(),
            lease_expires_at=now,
        )
    )
    generation = event.generation + 1
    return resumed, OutboxEvent(
        event_id=outbox_event_id(run.workspace_id, event.kind, run.id, generation),
        workspace_id=run.workspace_id,
        kind=event.kind,
        target_id=run.id,
        generation=generation,
        created_at=now,
        next_attempt_at=now,
    )
