"""Workspace-scoped company creation and bounded literal-name discovery."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.exc import SQLAlchemyError

from investment_research.api.company_contracts import (
    CompanyCatalogPage,
    CompanyCatalogQuery,
    CompanyInput,
    decode_company_cursor,
    encode_company_cursor,
)
from investment_research.api.contracts import ErrorCode, ErrorResponse
from investment_research.api.dependencies import (
    CompanyServiceDependency,
    UnusedCompanyStoreDependency,
    WorkspaceContextDependency,
)
from investment_research.api.errors import ApiError
from investment_research.modules.companies.application import CompanyUnavailableError
from investment_research.modules.companies.contracts import (
    CompanyListQuery,
    CompanySummary,
    CreateCompanyCommand,
    UnusedCompanies,
    UpdateCompanyDetailsCommand,
    UpdateCompanyTickerCommand,
)
from investment_research.modules.companies.domain import (
    CompanyNameIntegrityError,
    CompanyScopeError,
)
from investment_research.modules.companies.ports import (
    CompanyCommitUncertainError,
    CompanyInUseError,
    CompanyNameConflictError,
    InvalidCompanyCursorError,
)


def require_single_query_parameters(request: Request) -> None:
    """Reject repeated scalar query fields instead of choosing an ambiguous last value."""

    if (request.method in {"POST", "PATCH", "DELETE"} and request.query_params) or any(
        len(request.query_params.getlist(key)) != 1 for key in request.query_params
    ):
        raise ApiError(
            status_code=422, code=ErrorCode.INVALID_REQUEST, message="company query is invalid"
        )


router = APIRouter(
    prefix="/api/v1/companies",
    tags=["companies"],
    dependencies=[Depends(require_single_query_parameters)],
)


@router.post(
    "",
    response_model=CompanySummary,
    status_code=status.HTTP_201_CREATED,
    responses={code: {"model": ErrorResponse} for code in (409, 413, 422, 500)},
)
def create_company(
    payload: CompanyInput,
    service: CompanyServiceDependency,
    context: WorkspaceContextDependency,
) -> CompanySummary:
    """Create one canonical company after commit, without provider or queue work."""

    try:
        return service.create(
            context, CreateCompanyCommand(name=payload.name, ticker=payload.ticker)
        )
    except CompanyNameConflictError:
        raise ApiError(
            status_code=409, code=ErrorCode.CONFLICT, message="company name already exists"
        ) from None
    except (
        SQLAlchemyError,
        CompanyCommitUncertainError,
        CompanyScopeError,
        CompanyNameIntegrityError,
    ):
        raise ApiError(
            status_code=500, code=ErrorCode.INTERNAL_ERROR, message="company could not be created"
        ) from None


@router.patch(
    "/{company_id}/ticker",
    responses={code: {"model": ErrorResponse} for code in (404, 409, 413, 422, 500)},
)
def update_company_ticker(
    company_id: UUID,
    payload: UpdateCompanyTickerCommand,
    service: CompanyServiceDependency,
    context: WorkspaceContextDependency,
) -> CompanySummary:
    """Set or clear the ticker of an existing company in the active workspace."""

    return update_company_details(
        company_id, UpdateCompanyDetailsCommand(ticker=payload.ticker), service, context
    )


@router.patch(
    "/{company_id}",
    responses={code: {"model": ErrorResponse} for code in (404, 409, 413, 422, 500)},
)
def update_company_details(
    company_id: UUID,
    payload: UpdateCompanyDetailsCommand,
    service: CompanyServiceDependency,
    context: WorkspaceContextDependency,
) -> CompanySummary:
    """Update the supplied names and symbols of a company in the active workspace."""

    try:
        return service.update_details(context, company_id, payload)
    except CompanyUnavailableError:
        raise ApiError(
            status_code=404, code=ErrorCode.NOT_FOUND, message="company is unavailable"
        ) from None
    except CompanyNameConflictError:
        raise ApiError(
            status_code=409, code=ErrorCode.CONFLICT, message="company name already exists"
        ) from None
    except SQLAlchemyError, CompanyCommitUncertainError, CompanyNameIntegrityError:
        raise ApiError(
            status_code=500, code=ErrorCode.INTERNAL_ERROR, message="company could not be updated"
        ) from None


@router.get(
    "",
    response_model=CompanyCatalogPage,
    responses={code: {"model": ErrorResponse} for code in (422, 500)},
)
def list_companies(
    query: Annotated[CompanyCatalogQuery, Query()],
    service: CompanyServiceDependency,
    context: WorkspaceContextDependency,
) -> CompanyCatalogPage:
    """List one scoped page and translate an untrusted continuation into internal contracts."""

    try:
        after = None if query.cursor is None else decode_company_cursor(query.cursor)
        page = service.list_companies(
            context,
            CompanyListQuery(
                q=query.q, page_size=query.page_size, after=after, assigned_only=query.assigned_only
            ),
        )
    except InvalidCompanyCursorError:
        raise ApiError(
            status_code=422, code=ErrorCode.INVALID_REQUEST, message="company cursor is invalid"
        ) from None
    except SQLAlchemyError, CompanyNameIntegrityError:
        raise ApiError(
            status_code=500, code=ErrorCode.INTERNAL_ERROR, message="company list could not be read"
        ) from None
    return CompanyCatalogPage(
        items=page.items,
        next_cursor=None if page.next_cursor is None else encode_company_cursor(page.next_cursor),
    )


@router.get("/unused", responses={code: {"model": ErrorResponse} for code in (422, 500)})
def list_unused_companies(
    store: UnusedCompanyStoreDependency, context: WorkspaceContextDependency
) -> UnusedCompanies:
    """List companies that no document uses."""

    try:
        return store.list_unused(context)
    except SQLAlchemyError, CompanyNameIntegrityError:
        raise ApiError(
            status_code=500, code=ErrorCode.INTERNAL_ERROR, message="company list could not be read"
        ) from None


@router.delete(
    "/{company_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    responses={code: {"model": ErrorResponse} for code in (404, 409, 422, 500)},
)
def delete_unused_company(
    company_id: UUID, store: UnusedCompanyStoreDependency, context: WorkspaceContextDependency
) -> Response:
    """Delete one company. A company with documents is refused."""

    try:
        deleted = store.delete(context, company_id)
    except CompanyInUseError:
        raise ApiError(
            status_code=409, code=ErrorCode.CONFLICT, message="company has documents"
        ) from None
    except SQLAlchemyError:
        raise ApiError(
            status_code=500, code=ErrorCode.INTERNAL_ERROR, message="company could not be deleted"
        ) from None
    if not deleted:
        raise ApiError(status_code=404, code=ErrorCode.NOT_FOUND, message="company is unavailable")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
