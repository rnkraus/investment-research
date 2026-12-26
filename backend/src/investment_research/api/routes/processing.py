"""HTTP endpoint for workspace-scoped processing status."""

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from fastapi import APIRouter, Response, status
from pydantic import Field
from sqlalchemy.exc import SQLAlchemyError

from investment_research.api.contracts import (
    ErrorCode,
    ErrorResponse,
    ProcessingRunResult,
    StrictContract,
)
from investment_research.api.dependencies import (
    ContainerDependency,
    GetProcessingRunServiceDependency,
    WorkspaceContextDependency,
)
from investment_research.api.errors import ApiError
from investment_research.modules.operations.application import ProviderBudgetPolicy
from investment_research.modules.processing.application import (
    ProcessingRunConflictError,
    ProcessingRunUnavailableError,
)
from investment_research.modules.processing.pdf_batch import (
    ConfirmPdfBatch,
    PdfBatchPreview,
    PdfBatchResult,
    PdfSelection,
)
from investment_research.modules.processing.pdf_preview import ConfirmPdfUpgrade, PdfLayoutPreview
from investment_research.modules.processing.retry import ProcessingRecovery, RetryProcessing

router = APIRouter(prefix="/api/v1/processing-runs", tags=["processing"])


@router.get(
    "/{processing_run_id}",
    response_model=ProcessingRunResult,
    responses={
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
        status.HTTP_500_INTERNAL_SERVER_ERROR: {"model": ErrorResponse},
    },
)
def get_processing_run(
    processing_run_id: UUID,
    service: GetProcessingRunServiceDependency,
    context: WorkspaceContextDependency,
    response: Response,
) -> ProcessingRunResult:
    """Return safe status for one run without disclosing inaccessible identifiers."""

    try:
        run = service.get(context, processing_run_id)
    except ProcessingRunUnavailableError as error:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code=ErrorCode.NOT_FOUND,
            message="processing run was not found",
        ) from error
    except SQLAlchemyError as error:
        raise ApiError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            code=ErrorCode.INTERNAL_ERROR,
            message="processing status could not be read",
        ) from error

    response.headers["cache-control"] = "private, no-store"
    return ProcessingRunResult(
        processing_run_id=run.id,
        document_version_id=run.document_version_id,
        state=run.state,
        error_summary=run.error_summary,
    )


_RETRY = "/by-version/{version_id}/retry"


def _recovery(
    version_id: UUID,
    container: ContainerDependency,
    context: WorkspaceContextDependency,
    response: Response,
    command: RetryProcessing | None,
) -> ProcessingRecovery:
    response.headers["cache-control"] = "private, no-store"
    service = container.processing_recovery
    try:
        if command is None:
            return service.inspect(context, version_id)
        return service.submit(context, version_id, command)
    except ProcessingRunUnavailableError as error:
        raise ApiError(
            status_code=404, code=ErrorCode.NOT_FOUND, message="processing run was not found"
        ) from error
    except ProcessingRunConflictError as error:
        raise ApiError(
            status_code=409,
            code=ErrorCode.CONFLICT,
            message="processing status changed or retry is unavailable",
        ) from error
    except SQLAlchemyError as error:
        raise ApiError(
            status_code=500,
            code=ErrorCode.INTERNAL_ERROR,
            message="processing status unavailable. Refresh before retrying.",
        ) from error


@router.get(_RETRY)
def inspect_processing_retry(
    version_id: UUID,
    container: ContainerDependency,
    context: WorkspaceContextDependency,
    response: Response,
) -> ProcessingRecovery:
    """Check current eligibility without submitting work."""
    return _recovery(version_id, container, context, response, None)


@router.post(_RETRY, status_code=202)
def retry_processing(
    version_id: UUID,
    command: RetryProcessing,
    container: ContainerDependency,
    context: WorkspaceContextDependency,
    response: Response,
) -> ProcessingRecovery:
    """Queue the confirmed attempt using archived HTML or previously published chunks."""
    return _recovery(version_id, container, context, response, command)


html_router = APIRouter(prefix="/api/v1/processing-runs", tags=["SEC HTML"])
_UPGRADE = "/by-version/{version_id}/reprocess"


class HtmlUpgradePreview(StrictContract):
    document_version_id: UUID
    active_run_id: UUID
    pending_run_id: UUID | None
    current_parser: str
    target_parser: str
    upgrade_available: bool
    layout_change: bool = False
    original_bytes: int = Field(gt=0)
    published_blocks: int = Field(ge=0)
    withheld_blocks: int = Field(ge=0)
    monthly_limit_micro_usd: int = Field(ge=0)
    remaining_micro_usd: int = Field(ge=0)
    preview_cost_micro_usd: int = Field(ge=0, le=0)
    can_submit: bool


class ConfirmHtmlUpgrade(StrictContract):
    expected_run: UUID
    expected_parser: str = Field(min_length=1, max_length=128)
    request_id: UUID


class HtmlUpgradeAccepted(StrictContract):
    document_version_id: UUID
    processing_run_id: UUID
    request_id: UUID


def _upgrade_budget(container: ContainerDependency, response: Response) -> ProviderBudgetPolicy:
    response.headers["cache-control"] = "private, no-store"
    limit = container.settings.provider_monthly_budget_micro_usd
    if limit is None:
        raise ApiError(status_code=404, code=ErrorCode.NOT_FOUND, message="Upgrade unavailable.")
    return ProviderBudgetPolicy(limit)


@router.get("/by-version/{version_id}/pdf-layout-preview")
def preview_pdf_layout(
    version_id: UUID,
    expected_run: UUID,
    container: ContainerDependency,
    context: WorkspaceContextDependency,
    response: Response,
) -> PdfLayoutPreview:
    """Estimate a shared layout from one active PDF. Never enqueue or reserve funds."""
    try:
        return container.processing_recovery.preview_pdf(
            context, version_id, expected_run, _upgrade_budget(container, response)
        )
    except ProcessingRunUnavailableError as error:
        raise ApiError(
            status_code=404, code=ErrorCode.NOT_FOUND, message="Preview unavailable."
        ) from error
    except SQLAlchemyError as error:
        raise ApiError(
            status_code=500, code=ErrorCode.INTERNAL_ERROR, message="Preview unavailable."
        ) from error


@html_router.get(_UPGRADE)
def preview_html_upgrade(
    version_id: UUID,
    container: ContainerDependency,
    context: WorkspaceContextDependency,
    response: Response,
) -> HtmlUpgradePreview:
    """Inspect one searchable SEC HTML version without queueing or reserving funds."""
    try:
        data = container.processing_recovery.preview_html(
            context, version_id, _upgrade_budget(container, response)
        )
        return HtmlUpgradePreview.model_validate(
            {
                **data,
                "pending_run_id": data["pending_run_id"] or None,
                "document_version_id": version_id,
            }
        )
    except ProcessingRunUnavailableError as error:
        raise ApiError(
            status_code=404, code=ErrorCode.NOT_FOUND, message="Upgrade unavailable."
        ) from error
    except SQLAlchemyError as error:
        raise ApiError(
            status_code=500, code=ErrorCode.INTERNAL_ERROR, message="Preview unavailable."
        ) from error


@html_router.post(_UPGRADE, status_code=202)
def confirm_html_upgrade(
    version_id: UUID,
    command: ConfirmHtmlUpgrade,
    container: ContainerDependency,
    context: WorkspaceContextDependency,
    response: Response,
) -> HtmlUpgradeAccepted:
    """Queue only the confirmed parser upgrade, preserving the active search version."""
    try:
        run = container.processing_recovery.queue_html(
            context,
            version_id,
            _upgrade_budget(container, response),
            expected_run=command.expected_run,
            expected_parser=command.expected_parser,
            request_id=command.request_id,
        )
        return HtmlUpgradeAccepted(
            document_version_id=version_id, processing_run_id=run, request_id=command.request_id
        )
    except ProcessingRunUnavailableError as error:
        raise ApiError(
            status_code=404, code=ErrorCode.NOT_FOUND, message="Upgrade unavailable."
        ) from error
    except ProcessingRunConflictError as error:
        raise ApiError(
            status_code=409,
            code=ErrorCode.CONFLICT,
            message="Refresh the preview before confirming.",
        ) from error
    except SQLAlchemyError as error:
        raise ApiError(
            status_code=500, code=ErrorCode.INTERNAL_ERROR, message="Check processing status."
        ) from error


class PdfUpgradeAccepted(StrictContract):
    document_version_id: UUID
    processing_run_id: UUID
    request_id: UUID


@router.post("/by-version/{version_id}/pdf-layout-upgrade", status_code=202)
def confirm_pdf_upgrade(
    version_id: UUID,
    command: ConfirmPdfUpgrade,
    container: ContainerDependency,
    context: WorkspaceContextDependency,
    response: Response,
) -> PdfUpgradeAccepted:
    """Queue only the confirmed PDF layout upgrade, preserving the active search version."""
    try:
        run = container.processing_recovery.queue_pdf(
            context,
            version_id,
            _upgrade_budget(container, response),
            command,
        )
        return PdfUpgradeAccepted(
            document_version_id=version_id, processing_run_id=run, request_id=command.request_id
        )
    except ProcessingRunUnavailableError as error:
        raise ApiError(
            status_code=404, code=ErrorCode.NOT_FOUND, message="Upgrade unavailable."
        ) from error
    except ProcessingRunConflictError as error:
        raise ApiError(
            status_code=409,
            code=ErrorCode.CONFLICT,
            message="Refresh the preview before confirming.",
        ) from error
    except SQLAlchemyError as error:
        raise ApiError(
            status_code=500, code=ErrorCode.INTERNAL_ERROR, message="Check processing status."
        ) from error


@router.post("/pdf-batches/preview")
def preview_pdf_batch(
    selection: PdfSelection,
    container: ContainerDependency,
    context: WorkspaceContextDependency,
    response: Response,
) -> PdfBatchPreview:
    """Quote every selected current version without creating any work."""
    with _batch_errors():
        return container.processing_recovery.preview_pdf_batch(
            context, selection, _upgrade_budget(container, response)
        )


@router.post("/pdf-batches", status_code=202)
def confirm_pdf_batch(
    command: ConfirmPdfBatch,
    container: ContainerDependency,
    context: WorkspaceContextDependency,
    response: Response,
) -> PdfBatchResult:
    """Accept the complete reviewed selection or queue nothing."""
    with _batch_errors():
        return container.processing_recovery.queue_pdf_batch(
            context, command, _upgrade_budget(container, response)
        )


@router.get("/pdf-batches/{request_id}")
def pdf_batch_status(
    request_id: UUID,
    container: ContainerDependency,
    context: WorkspaceContextDependency,
    response: Response,
) -> PdfBatchResult:
    """List current, accessible members of the confirmed selection in order."""
    response.headers["cache-control"] = "private, no-store"
    with _batch_errors():
        return container.processing_recovery.pdf_batch_status(context, request_id)


@contextmanager
def _batch_errors() -> Iterator[None]:
    try:
        yield
    except ProcessingRunUnavailableError as error:
        raise ApiError(
            status_code=404, code=ErrorCode.NOT_FOUND, message="PDF batch unavailable."
        ) from error
    except ProcessingRunConflictError as error:
        raise ApiError(
            status_code=409,
            code=ErrorCode.CONFLICT,
            message="Refresh the preview before confirming.",
        ) from error
    except SQLAlchemyError as error:
        raise ApiError(
            status_code=500, code=ErrorCode.INTERNAL_ERROR, message="Check PDF batch status."
        ) from error
