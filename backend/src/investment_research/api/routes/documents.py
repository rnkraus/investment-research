"""HTTP endpoints for scoped document listing, capture, and original access."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile, status
from pydantic import AwareDatetime, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.background import BackgroundTask
from starlette.responses import StreamingResponse

from investment_research.api.contracts import (
    DocumentAccepted,
    DocumentCatalogEntry,
    DocumentCatalogPage,
    DocumentCatalogQuery,
    DocumentCategoryInput,
    DocumentCategoryResult,
    DocumentMetadataInput,
    DocumentNameInput,
    DocumentNameResult,
    ErrorCode,
    ErrorResponse,
    LanguageCode,
    PastedTextDocumentInput,
    TrimmedTitle,
)
from investment_research.api.dependencies import (
    CaptureDocumentServiceDependency,
    ContainerDependency,
    DocumentCategoryWriterDependency,
    DocumentNameWriterDependency,
    ListDocumentsServiceDependency,
    OpenOriginalServiceDependency,
    SourceAttributionWriterDependency,
    WorkspaceContextDependency,
)
from investment_research.api.errors import ApiError
from investment_research.modules.documents.application import (
    InvalidPastedTextError,
    InvalidPdfSignatureError,
    OriginalIntegrityError,
    OriginalUnavailableError,
    UnsupportedDocumentTypeError,
    UploadTooLargeError,
)
from investment_research.modules.documents.company_assignment import (
    CompanyAssignmentConflictError,
    CompanyAssignmentUnavailableError,
    CompanySelection,
)
from investment_research.modules.documents.contracts import (
    DocumentListCursor,
    DocumentListQuery,
    PastedTextCaptureInput,
    PdfCaptureInput,
    SourceAttributionLookup,
    SourceAttributionPage,
)
from investment_research.modules.documents.domain import (
    DocumentCategory,
    SourceAuthorName,
    SourceUsername,
)
from investment_research.modules.documents.ports import (
    CaptureCommitUncertainError,
    ObjectAlreadyExistsError,
    ObjectStorageError,
)
from investment_research.modules.documents.source_attribution import (
    DocumentSourceAttribution,
    ReplaceDocumentSourceAttribution,
    SourceAttributionConflictError,
    SourceAttributionUnavailableError,
)

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])


async def document_metadata_from_form(
    request: Request,
    title: Annotated[TrimmedTitle, Form()],
    company_selection: Annotated[
        str | None, Form(max_length=32768, description="JSON-encoded CompanySelection")
    ] = None,
    language: Annotated[LanguageCode, Form()] = "en",
    published_at: Annotated[AwareDatetime | None, Form()] = None,
    available_at: Annotated[AwareDatetime | None, Form()] = None,
    author_name: Annotated[SourceAuthorName | None, Form()] = None,
    username: Annotated[SourceUsername | None, Form()] = None,
    document_type: Annotated[DocumentCategory, Form()] = DocumentCategory.EARNINGS_BRIEF,
) -> DocumentMetadataInput:
    """Assemble validated application-neutral metadata from multipart fields."""

    if "x_handle" in await request.form():
        raise ApiError(
            status_code=422,
            code=ErrorCode.INVALID_REQUEST,
            message="Reload the page and try importing again.",
        )
    try:
        selection = (
            CompanySelection.model_validate_json(company_selection)
            if company_selection is not None
            else None
        )
    except ValidationError:
        raise ApiError(
            status_code=422, code=ErrorCode.INVALID_REQUEST, message="Invalid company selection"
        ) from None
    return DocumentMetadataInput(
        title=title,
        company_selection=selection,
        language=language,
        document_type=document_type,
        author_name=author_name,
        username=username,
        published_at=published_at,
        available_at=available_at,
    )


DocumentMetadataDependency = Annotated[
    DocumentMetadataInput,
    Depends(document_metadata_from_form),
]


def catalog_html_chat_enabled(container: ContainerDependency) -> bool:
    settings = container.settings
    return settings.sec is not None and settings.sec.permits_html_research(settings)


def catalog_html_enabled(container: ContainerDependency) -> bool:
    """Use the same gate as the scoped catalog reader, independent of delivery."""
    settings = container.settings
    return settings.sec is not None and settings.sec.permits_html(settings)


@router.get(
    "",
    response_model=DocumentCatalogPage,
    responses={
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
        status.HTTP_500_INTERNAL_SERVER_ERROR: {"model": ErrorResponse},
    },
)
def list_documents(
    query: Annotated[DocumentCatalogQuery, Query()],
    service: ListDocumentsServiceDependency,
    context: WorkspaceContextDependency,
    response: Response,
    html_enabled: Annotated[bool, Depends(catalog_html_enabled)],
    html_chat_enabled: Annotated[bool, Depends(catalog_html_chat_enabled)],
) -> DocumentCatalogPage:
    """Return current metadata and processing status from the same scoped catalog page."""

    if query.media_type == "text/html" and not html_enabled:
        raise ApiError(
            status_code=422,
            code=ErrorCode.INVALID_REQUEST,
            message="HTML filtering is unavailable",
        )
    cursor = (
        DocumentListCursor(created_at=query.after_created_at, document_id=query.after_document_id)
        if query.after_created_at is not None and query.after_document_id is not None
        else None
    )
    try:
        page = service.list_documents(
            context,
            DocumentListQuery(
                page_size=query.page_size,
                after=cursor,
                company_id=query.company_id,
                company_ids=query.company_ids,
                source_authors=query.source_authors,
                source_handles=query.source_handles,
                document_type=query.document_type,
                published_from=query.published_from,
                published_to=query.published_to,
                media_type=query.media_type,
                processing_state=query.processing_state,
                include_processing_versions=query.include_processing_versions,
                version_status=query.version_status,
                source_attribution=query.source_attribution,
                source_attribution_kind=query.source_attribution_kind,
            ),
        )
    except SQLAlchemyError as error:
        raise ApiError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            code=ErrorCode.INTERNAL_ERROR,
            message="document list could not be read",
        ) from error

    response.headers["cache-control"] = "private, no-store"
    return DocumentCatalogPage(
        html_filter_enabled=html_enabled,
        items=tuple(
            DocumentCatalogEntry.model_validate(
                {
                    **entry.model_dump(),
                    "html_chat_enabled": True
                    if html_chat_enabled and entry.media_type == "text/html"
                    else None,
                    "original_url": None
                    if entry.media_type == "text/html"
                    else (
                        f"/api/v1/documents/{entry.document_id}"
                        f"/versions/{entry.document_version_id}/original"
                    ),
                }
            )
            for entry in page.items
        ),
        next_cursor=page.next_cursor,
    )


@router.get(
    "/source-attributions", responses={code: {"model": ErrorResponse} for code in (422, 500)}
)
def find_source_attributions(
    query: Annotated[SourceAttributionLookup, Query()],
    service: ListDocumentsServiceDependency,
    context: WorkspaceContextDependency,
    response: Response,
) -> SourceAttributionPage:
    """Discover author names and handles that can be selected as a source filter."""

    try:
        page = service.find_source_attributions(context, query)
    except SQLAlchemyError:
        raise ApiError(
            status_code=500, code=ErrorCode.INTERNAL_ERROR, message="source attribution list failed"
        ) from None
    response.headers["cache-control"] = "private, no-store"
    return page


@router.put(
    "/{document_id}/title",
    responses={code: {"model": ErrorResponse} for code in (404, 413, 422, 500)},
)
def rename_document(
    document_id: UUID,
    payload: DocumentNameInput,
    writer: DocumentNameWriterDependency,
    context: WorkspaceContextDependency,
) -> DocumentNameResult:
    """Change the shown name of one active document. The captured original stays unchanged."""

    try:
        title = writer.rename(context, document_id, payload.title)
    except SQLAlchemyError:
        raise ApiError(
            status_code=500,
            code=ErrorCode.INTERNAL_ERROR,
            message="document name could not be saved",
        ) from None
    if title is None:
        raise ApiError(status_code=404, code=ErrorCode.NOT_FOUND, message="document is unavailable")
    return DocumentNameResult(document_id=document_id, title=title)


@router.put(
    "/{document_id}/category",
    responses={code: {"model": ErrorResponse} for code in (404, 413, 422, 500)},
)
def replace_document_category(
    document_id: UUID,
    payload: DocumentCategoryInput,
    writer: DocumentCategoryWriterDependency,
    context: WorkspaceContextDependency,
) -> DocumentCategoryResult:
    """Change the classification of an active document in the current workspace."""

    try:
        updated = writer.replace(context, document_id, payload.document_type)
    except SQLAlchemyError:
        raise ApiError(
            status_code=500,
            code=ErrorCode.INTERNAL_ERROR,
            message="document category could not be saved",
        ) from None
    if not updated:
        raise ApiError(status_code=404, code=ErrorCode.NOT_FOUND, message="document is unavailable")
    return DocumentCategoryResult(document_id=document_id, document_type=payload.document_type)


@router.put(
    "/{document_id}/source-attribution",
    responses={code: {"model": ErrorResponse} for code in (404, 409, 413, 422, 500)},
)
def replace_source_attribution(
    document_id: UUID,
    payload: ReplaceDocumentSourceAttribution,
    writer: SourceAttributionWriterDependency,
    context: WorkspaceContextDependency,
) -> DocumentSourceAttribution:
    """Save corrected display metadata for an active document's current version."""

    try:
        return writer.replace(context, document_id, payload)
    except SourceAttributionUnavailableError:
        raise ApiError(
            status_code=404, code=ErrorCode.NOT_FOUND, message="document is unavailable"
        ) from None
    except SourceAttributionConflictError:
        raise ApiError(
            status_code=409, code=ErrorCode.CONFLICT, message="document version has changed"
        ) from None
    except SQLAlchemyError:
        raise ApiError(
            status_code=500,
            code=ErrorCode.INTERNAL_ERROR,
            message="source attribution could not be saved",
        ) from None


@router.post(
    "",
    response_model=DocumentAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        status.HTTP_409_CONFLICT: {"model": ErrorResponse},
        status.HTTP_413_CONTENT_TOO_LARGE: {"model": ErrorResponse},
        status.HTTP_415_UNSUPPORTED_MEDIA_TYPE: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
        status.HTTP_500_INTERNAL_SERVER_ERROR: {"model": ErrorResponse},
    },
)
def capture_document(
    service: CaptureDocumentServiceDependency,
    context: WorkspaceContextDependency,
    metadata: DocumentMetadataDependency,
    file: Annotated[
        UploadFile,
        File(description="English PDF original to preserve and process"),
    ],
) -> DocumentAccepted:
    """Accept one bounded PDF and return its canonical capture identifiers."""

    try:
        capture_input = PdfCaptureInput(
            filename=file.filename or "",
            media_type=file.content_type or "",
            title=metadata.title,
            company_selection=metadata.company_selection,
            language=metadata.language,
            document_type=metadata.document_type,
            author_name=metadata.author_name,
            username=metadata.username,
            published_at=metadata.published_at,
            available_at=metadata.available_at,
        )
        result = service.capture_pdf(context, capture_input, file.file)
    except ValidationError as error:
        raise ApiError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code=ErrorCode.INVALID_REQUEST,
            message="uploaded file metadata is invalid",
        ) from error
    except UploadTooLargeError as error:
        raise ApiError(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            code=ErrorCode.PAYLOAD_TOO_LARGE,
            message="uploaded PDF exceeds the configured size limit",
        ) from error
    except (UnsupportedDocumentTypeError, InvalidPdfSignatureError) as error:
        raise ApiError(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            code=ErrorCode.UNSUPPORTED_MEDIA_TYPE,
            message="uploaded file is not a supported PDF",
        ) from error
    except CompanyAssignmentUnavailableError, CompanyAssignmentConflictError:
        raise ApiError(
            status_code=409,
            code=ErrorCode.CONFLICT,
            message="Review the selected companies and try again.",
        ) from None
    except ObjectAlreadyExistsError as error:
        raise ApiError(
            status_code=status.HTTP_409_CONFLICT,
            code=ErrorCode.CONFLICT,
            message="immutable original already exists",
        ) from error
    except (ObjectStorageError, SQLAlchemyError, CaptureCommitUncertainError) as error:
        raise ApiError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            code=ErrorCode.INTERNAL_ERROR,
            message="document capture failed",
        ) from error

    return DocumentAccepted(
        document_id=result.document_id,
        document_version_id=result.document_version_id,
        processing_run_id=result.processing_run_id,
        processing_status_url=f"/api/v1/processing-runs/{result.processing_run_id}",
    )


@router.post(
    "/text",
    response_model=DocumentAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        status.HTTP_409_CONFLICT: {"model": ErrorResponse},
        status.HTTP_413_CONTENT_TOO_LARGE: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
        status.HTTP_500_INTERNAL_SERVER_ERROR: {"model": ErrorResponse},
    },
)
def capture_pasted_text(
    payload: PastedTextDocumentInput,
    service: CaptureDocumentServiceDependency,
    context: WorkspaceContextDependency,
) -> DocumentAccepted:
    """Accept one bounded English text original and return its capture identifiers."""

    try:
        result = service.capture_text(
            context,
            PastedTextCaptureInput(
                title=payload.title,
                company_selection=payload.company_selection,
                language=payload.language,
                document_type=payload.document_type,
                author_name=payload.author_name,
                username=payload.username,
                published_at=payload.published_at,
                available_at=payload.available_at,
                text=payload.text,
            ),
        )
    except ValidationError as error:
        raise ApiError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code=ErrorCode.INVALID_REQUEST,
            message="submitted text metadata is invalid",
        ) from error
    except InvalidPastedTextError as error:
        raise ApiError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code=ErrorCode.INVALID_REQUEST,
            message="submitted text is invalid",
        ) from error
    except UploadTooLargeError as error:
        raise ApiError(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            code=ErrorCode.PAYLOAD_TOO_LARGE,
            message="submitted text exceeds the configured size limit",
        ) from error
    except CompanyAssignmentUnavailableError, CompanyAssignmentConflictError:
        raise ApiError(
            status_code=409,
            code=ErrorCode.CONFLICT,
            message="Review the selected companies and try again.",
        ) from None
    except ObjectAlreadyExistsError as error:
        raise ApiError(
            status_code=status.HTTP_409_CONFLICT,
            code=ErrorCode.CONFLICT,
            message="immutable original already exists",
        ) from error
    except (ObjectStorageError, SQLAlchemyError, CaptureCommitUncertainError) as error:
        raise ApiError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            code=ErrorCode.INTERNAL_ERROR,
            message="document capture failed",
        ) from error

    return DocumentAccepted(
        document_id=result.document_id,
        document_version_id=result.document_version_id,
        processing_run_id=result.processing_run_id,
        processing_status_url=f"/api/v1/processing-runs/{result.processing_run_id}",
    )


@router.get(
    "/{document_id}/versions/{version_id}/original",
    response_class=StreamingResponse,
    responses={
        status.HTTP_200_OK: {
            "content": {
                "application/pdf": {
                    "schema": {"type": "string", "format": "binary"},
                },
                "text/plain": {
                    "schema": {"type": "string"},
                },
            },
            "description": "Verified immutable PDF or plain-text original",
        },
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
        status.HTTP_500_INTERNAL_SERVER_ERROR: {"model": ErrorResponse},
    },
)
def open_original(
    document_id: UUID,
    version_id: UUID,
    service: OpenOriginalServiceDependency,
    context: WorkspaceContextDependency,
) -> StreamingResponse:
    """Stream one verified current original without disclosing foreign records."""

    try:
        download = service.open_original(context, document_id, version_id)
    except OriginalUnavailableError as error:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code=ErrorCode.NOT_FOUND,
            message="document original was not found",
        ) from error
    except (OriginalIntegrityError, ObjectStorageError, SQLAlchemyError) as error:
        raise ApiError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            code=ErrorCode.INTERNAL_ERROR,
            message="document original could not be opened",
        ) from error

    return StreamingResponse(
        download.iter_bytes(),
        media_type=download.media_type.value,
        headers={
            "cache-control": "private, no-store",
            "content-disposition": f'inline; filename="{download.filename}"',
            "content-length": str(download.byte_size),
            "x-content-type-options": "nosniff",
        },
        background=BackgroundTask(download.close),
    )
