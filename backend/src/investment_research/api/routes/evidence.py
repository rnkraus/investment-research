"""HTTP endpoint for resolving authorized citation spans."""

from base64 import b64encode
from uuid import UUID

from fastapi import APIRouter, Response, status
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from investment_research.api.contracts import (
    ErrorCode,
    ErrorResponse,
    EvidencePageViewResult,
    EvidencePdfImageRegionLocator,
    EvidencePdfPageLocator,
    EvidenceSourceLocator,
    EvidenceSpanResult,
    EvidenceTextPassageLocator,
    PdfPageImage,
    PdfPageRegion,
)
from investment_research.api.dependencies import (
    RequestPageViewServiceDependency,
    ResolveEvidenceSpanServiceDependency,
    WorkspaceContextDependency,
)
from investment_research.api.errors import ApiError
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.evidence.application import EvidenceSpanUnavailableError

router = APIRouter(prefix="/api/v1/evidence-spans", tags=["evidence"])


@router.get(
    "/{evidence_span_id}",
    response_model=EvidenceSpanResult,
    responses={
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
        status.HTTP_500_INTERNAL_SERVER_ERROR: {"model": ErrorResponse},
    },
)
def resolve_evidence_span(
    evidence_span_id: UUID,
    service: ResolveEvidenceSpanServiceDependency,
    context: WorkspaceContextDependency,
    response: Response,
) -> EvidenceSpanResult:
    """Return an exact current citation location without storage implementation details."""

    try:
        resolved = service.resolve(context, evidence_span_id)
    except EvidenceSpanUnavailableError as error:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code=ErrorCode.NOT_FOUND,
            message="evidence span was not found",
        ) from error
    except (SQLAlchemyError, ValidationError) as error:
        raise ApiError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            code=ErrorCode.INTERNAL_ERROR,
            message="evidence span could not be resolved",
        ) from error

    span = resolved.span
    locator: EvidenceSourceLocator
    if span.source_locator_kind is SourceLocatorKind.PDF_PAGE and span.page_number is not None:
        locator = EvidencePdfPageLocator(page=span.page_number)
    elif (
        span.source_locator_kind is SourceLocatorKind.PDF_IMAGE_REGION
        and span.page_number is not None
    ):
        locator = EvidencePdfImageRegionLocator(page=span.page_number)
    elif (
        span.source_locator_kind is SourceLocatorKind.TEXT_PASSAGE
        and span.source_start_character is not None
        and span.source_end_character is not None
    ):
        locator = EvidenceTextPassageLocator(
            start_character=span.source_start_character,
            end_character=span.source_end_character,
        )
    else:
        raise ApiError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            code=ErrorCode.INTERNAL_ERROR,
            message="evidence span locator is not supported",
        )
    response.headers["cache-control"] = "private, no-store"
    return EvidenceSpanResult(
        evidence_span_id=evidence_span_id,
        document_id=resolved.document_id,
        document_version_id=span.document_version_id,
        document_title=resolved.document_title,
        author_name=resolved.author_name,
        username=resolved.username,
        published_at=resolved.published_at,
        start_character=span.start_character,
        end_character=span.end_character,
        exact_text=span.exact_text,
        text_sha256=span.text_sha256,
        locator=locator,
        viewer_url=f"/sources/{evidence_span_id}",
        adjacency=resolved.adjacency,
    )


@router.post(
    "/{evidence_span_id}/page-view",
    response_model=EvidencePageViewResult,
    responses={
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
        status.HTTP_500_INTERNAL_SERVER_ERROR: {"model": ErrorResponse},
    },
)
def request_page_view(
    evidence_span_id: UUID,
    service: RequestPageViewServiceDependency,
    context: WorkspaceContextDependency,
    response: Response,
) -> EvidencePageViewResult:
    """Return a marked page image or queue it. Repeat the call while the state is PENDING."""

    try:
        result = service.request(context, evidence_span_id)
    except EvidenceSpanUnavailableError as error:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code=ErrorCode.NOT_FOUND,
            message="evidence span was not found",
        ) from error
    except (SQLAlchemyError, ValidationError) as error:
        raise ApiError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            code=ErrorCode.INTERNAL_ERROR,
            message="page view could not be requested",
        ) from error
    response.headers["cache-control"] = "private, no-store"
    view = result.view
    return EvidencePageViewResult(
        evidence_span_id=evidence_span_id,
        state=result.state.value,
        image=None
        if view is None
        else PdfPageImage(
            page=view.page_number,
            width=view.width,
            height=view.height,
            passage=view.passage,
            regions=tuple(PdfPageRegion(**region.model_dump()) for region in view.regions),
            png_base64=b64encode(view.image_png).decode("ascii"),
        ),
    )
