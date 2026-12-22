"""HTTP endpoint for workspace-scoped processing status."""

from uuid import UUID

from fastapi import APIRouter, Response, status
from sqlalchemy.exc import SQLAlchemyError

from investment_research.api.contracts import ErrorCode, ErrorResponse, ProcessingRunResult
from investment_research.api.dependencies import (
    ContainerDependency,
    GetProcessingRunServiceDependency,
    WorkspaceContextDependency,
)
from investment_research.api.errors import ApiError
from investment_research.modules.processing.application import (
    ProcessingRunConflictError,
    ProcessingRunUnavailableError,
)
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
