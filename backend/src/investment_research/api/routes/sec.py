"""Internal opt-in EDGAR discovery and scoped manual import endpoints."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BeforeValidator
from sqlalchemy.exc import SQLAlchemyError

from investment_research.api.contracts import ErrorCode, ErrorResponse
from investment_research.api.dependencies import (
    SecServicesDependency,
    WorkspaceContextDependency,
    get_workspace_context,
)
from investment_research.api.errors import ApiError
from investment_research.api.sec_contracts import (
    SecDocumentView,
    SecFilingPageView,
    SecImportAccepted,
    SecImportLimits,
    SecImportStatusView,
    strict_json,
)
from investment_research.modules.sec import (
    SecAccessError,
    SecContinuationError,
    SecHttpError,
    SecRateLimitedError,
)
from investment_research.modules.sec.application import SecSelectionError
from investment_research.modules.sec.confirmation import (
    SecImportCapacityError,
    SecImportConflictError,
)
from investment_research.modules.sec.contracts import (
    SecCompanyQuery,
    SecFilingQuery,
    SecFilingReference,
    SecResolution,
)
from investment_research.modules.sec.import_contracts import (
    SecArchiveCompanies,
    SecImportRequest,
    SecImportRetry,
    SecImportSummary,
)
from investment_research.modules.sec.import_status import (
    SecImportNotFoundError,
    SecImportRetryError,
)


def _check_request(request: Request) -> None:
    if request.query_params:
        raise ApiError(
            status_code=422, code=ErrorCode.INVALID_REQUEST, message="Unexpected query parameters"
        )
    if request.method == "POST":
        types = request.headers.getlist("content-type")
        if len(types) != 1 or types[0].partition(";")[0].strip().lower() != "application/json":
            raise ApiError(
                status_code=415,
                code=ErrorCode.UNSUPPORTED_MEDIA_TYPE,
                message="Expected application/json",
            )


router = APIRouter(
    prefix="/api/v1/sec",
    tags=["sec"],
    dependencies=[Depends(_check_request), Depends(get_workspace_context)],
    responses={code: {"model": ErrorResponse} for code in (404, 409, 413, 415, 422, 429, 503)},
)


@contextmanager
def _translate_errors() -> Iterator[None]:
    try:
        yield
    except SecContinuationError:
        raise ApiError(
            status_code=409, code=ErrorCode.CONFLICT, message="Restart the SEC filing search"
        ) from None
    except SecSelectionError:
        raise ApiError(
            status_code=404, code=ErrorCode.NOT_FOUND, message="SEC filing unavailable"
        ) from None
    except SecImportNotFoundError:
        raise ApiError(
            status_code=404, code=ErrorCode.NOT_FOUND, message="SEC import not found"
        ) from None
    except SecImportConflictError:
        raise ApiError(
            status_code=409,
            code=ErrorCode.CONFLICT,
            message="SEC import request conflicts with an existing request or pending deletion",
        ) from None
    except SecImportRetryError:
        raise ApiError(
            status_code=409, code=ErrorCode.CONFLICT, message="Selected items cannot be retried"
        ) from None
    except SecImportCapacityError:
        raise ApiError(
            status_code=429, code=ErrorCode.CONFLICT, message="Too many open SEC imports"
        ) from None
    except SecAccessError as error:
        limited = isinstance(error, SecRateLimitedError) or (
            isinstance(error, SecHttpError) and error.status == 429
        )
        raise ApiError(
            status_code=429 if limited else 503,
            code=ErrorCode.PROVIDER_UNAVAILABLE,
            message="SEC metadata temporarily unavailable",
        ) from None
    except SQLAlchemyError:
        raise ApiError(
            status_code=503, code=ErrorCode.INTERNAL_ERROR, message="SEC import storage unavailable"
        ) from None


@router.get("/limits")
def limits(services: SecServicesDependency) -> SecImportLimits:
    if services.delivery is None:
        return SecImportLimits(availability="browse_only")
    if not services.delivery.ready():
        return SecImportLimits(availability="worker_unavailable")
    return SecImportLimits(availability="ready", html_max_bytes=services.delivery.html_max_bytes)


def _require_delivery(services: SecServicesDependency) -> None:
    if limits(services).availability != "ready":
        raise ApiError(
            status_code=503,
            code=ErrorCode.PROVIDER_UNAVAILABLE,
            message="SEC import delivery unavailable",
        )


@router.post("/companies/search")
def search_companies(
    query: Annotated[SecCompanyQuery, BeforeValidator(strict_json(SecCompanyQuery))],
    services: SecServicesDependency,
    context: WorkspaceContextDependency,
) -> SecArchiveCompanies:
    with _translate_errors():
        page = services.companies.search_companies(query)
        if not page.items:
            return SecArchiveCompanies(items=(), total=page.total)
        return services.groups.preview(context, page)


@router.post("/companies/resolve")
def resolve_company(
    query: Annotated[SecCompanyQuery, BeforeValidator(strict_json(SecCompanyQuery))],
    services: SecServicesDependency,
) -> SecResolution:
    with _translate_errors():
        return services.companies.resolve_company(query)


@router.post("/filings/search")
def search_filings(
    query: Annotated[SecFilingQuery, BeforeValidator(strict_json(SecFilingQuery))],
    services: SecServicesDependency,
) -> SecFilingPageView:
    with _translate_errors():
        return SecFilingPageView.from_page(services.filings.list_filings(query))


@router.post("/filings/documents")
def filing_documents(
    reference: Annotated[SecFilingReference, BeforeValidator(strict_json(SecFilingReference))],
    services: SecServicesDependency,
    context: WorkspaceContextDependency,
) -> tuple[SecDocumentView, ...]:
    policy = limits(services)
    with _translate_errors():
        documents = services.filings.list_filing_documents(reference)
        archived = services.imports.archived_files(context, reference.accession_number)
        return tuple(
            SecDocumentView.from_document(
                doc, limits=policy, archive_status=archived.get(doc.filename)
            )
            for doc in documents
        )


@router.post("/imports", status_code=202)
def confirm_import(
    command: Annotated[SecImportRequest, BeforeValidator(strict_json(SecImportRequest))],
    services: SecServicesDependency,
    context: WorkspaceContextDependency,
) -> SecImportAccepted:
    """Commit a confirmed selection. Reuse the same request ID after a lost response."""
    _require_delivery(services)
    with _translate_errors():
        return SecImportAccepted(import_id=services.confirmation.confirm(context, command))


@router.get("/imports")
def recent_imports(
    services: SecServicesDependency, context: WorkspaceContextDependency
) -> tuple[SecImportSummary, ...]:
    """Rediscover open and recent jobs without submitting work or requiring delivery."""
    with _translate_errors():
        return services.imports.recent(context)


@router.get("/imports/{import_id}")
def import_status(
    import_id: UUID, services: SecServicesDependency, context: WorkspaceContextDependency
) -> SecImportStatusView:
    with _translate_errors():
        return SecImportStatusView.from_snapshot(services.imports.status(context, import_id))


@router.post("/imports/{import_id}/retry", status_code=202)
def retry_import(
    import_id: UUID,
    command: Annotated[SecImportRetry, BeforeValidator(strict_json(SecImportRetry))],
    services: SecServicesDependency,
    context: WorkspaceContextDependency,
) -> SecImportAccepted:
    _require_delivery(services)
    with _translate_errors():
        return SecImportAccepted(import_id=services.imports.retry(context, import_id, command))
