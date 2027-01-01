"""Opt-in SEC source router for retained answers and temporary references."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import Field
from sqlalchemy.exc import SQLAlchemyError

from investment_research.api.contracts import (
    ErrorCode,
    ErrorResponse,
    EvidenceHtmlBlockLocator,
    EvidenceSpanResult,
    StrictContract,
)
from investment_research.api.dependencies import (
    ContainerDependency,
    WorkspaceContextDependency,
    get_container,
)
from investment_research.api.errors import ApiError
from investment_research.infrastructure.evidence.sec_history import SecCitation, SecCitationHistory
from investment_research.infrastructure.evidence.sec_reading import ReadingPage, current_page
from investment_research.modules.documents.ports import ObjectStorageError
from investment_research.modules.evidence.application import EvidenceSpanUnavailableError
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.sec.html_extraction import ExtractBlock
from investment_research.modules.sec.sources import SecSourceUnavailableError


class SourceBlock(StrictContract):
    ordinal: int = Field(ge=0)
    kind: Literal["PARAGRAPH", "HEADING", "LIST_ITEM", "TABLE"]
    text: str = Field(min_length=1, max_length=4000, repr=False)
    continues_paragraph: bool

    @classmethod
    def from_block(cls, block: ExtractBlock) -> SourceBlock:
        return cls(
            ordinal=block.ordinal,
            kind=block.kind,
            text=block.text,
            continues_paragraph=block.continues_paragraph,
        )


class SecTableCell(StrictContract):
    """Labels of a cited value. The application reads them from the original table markup."""

    title: str = Field(repr=False)
    unit: str | None = Field(repr=False)
    section: str | None = Field(repr=False)
    row: str = Field(min_length=1, repr=False)
    columns: list[str] = Field(repr=False)
    value: str = Field(min_length=1, repr=False)

    @classmethod
    def from_source(cls, source: SecCitation) -> SecTableCell | None:
        table = source.table
        value = table.values.get(source.span.structure_block_id) if table is not None else None
        if table is None or value is None:
            return None
        return cls(
            title=table.title,
            unit=table.unit,
            section=value.section,
            row=value.row,
            columns=list(value.columns),
            value=value.shown,
        )


class SecSourceResult(StrictContract):
    citation: EvidenceSpanResult
    answer_id: UUID | None
    version_number: int = Field(ge=1)
    is_current_version: bool
    accession_number: str = Field(pattern=r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$")
    document_type: str = Field(min_length=1, max_length=64)
    before: SourceBlock | None
    block: SourceBlock
    after: SourceBlock | None
    table_cell: SecTableCell | None
    period_line: str | None = Field(repr=False)
    omitted_images: int = Field(ge=0)
    withheld_blocks: int = Field(ge=0)
    gap_before: bool
    gap_after: bool


def _view(source: SecCitation, reference: UUID) -> SecSourceResult:
    span = source.span
    viewer = (
        f"/answers/{source.answer_id}/sources/{reference}"
        if source.answer_id
        else f"/sources/{reference}"
    )
    return SecSourceResult(
        citation=EvidenceSpanResult(
            evidence_span_id=reference,
            document_id=source.document_id,
            document_version_id=span.document_version_id,
            document_title=source.document_title,
            start_character=span.start_character,
            end_character=span.end_character,
            exact_text=span.exact_text,
            text_sha256=span.text_sha256,
            locator=EvidenceHtmlBlockLocator(structure_block_id=span.structure_block_id),
            viewer_url=viewer,
        ),
        answer_id=source.answer_id,
        version_number=source.version_number,
        is_current_version=source.is_current_version,
        accession_number=source.accession_number,
        document_type=source.document_type,
        before=SourceBlock.from_block(source.before) if source.before else None,
        block=SourceBlock.from_block(source.block),
        after=SourceBlock.from_block(source.after) if source.after else None,
        table_cell=SecTableCell.from_source(source),
        period_line=source.period_line,
        omitted_images=source.omitted_images,
        withheld_blocks=source.withheld_blocks,
        gap_before=source.gap_before,
        gap_after=source.gap_after,
    )


class ReadingBlock(SourceBlock):
    standard_section: bool = False
    cell: tuple[int, int, int] | None


class SecReadingPage(StrictContract):
    document_version_id: UUID
    processing_run_id: UUID
    parser: str
    page: int
    pages: int
    published_blocks: int
    withheld_blocks: int
    omitted_images: int
    previous_ordinal: int
    blocks: list[ReadingBlock]

    @classmethod
    def from_page(cls, data: ReadingPage) -> SecReadingPage:
        return cls(
            document_version_id=data.version,
            processing_run_id=data.run,
            parser=data.parser,
            page=data.page,
            pages=data.pages,
            published_blocks=data.total,
            withheld_blocks=data.withheld,
            omitted_images=data.images,
            previous_ordinal=data.previous_ordinal,
            blocks=[
                ReadingBlock(
                    standard_section=b.ordinal in data.standard_ordinals,
                    ordinal=b.ordinal,
                    kind=b.kind,
                    text=b.text,
                    continues_paragraph=b.continues_paragraph,
                    cell=(b.cell[0], b.cell[1], b.cell[2]) if b.cell else None,
                )
                for b in data.blocks
            ],
        )


def _private(response: Response) -> None:
    response.headers["cache-control"] = "private, no-store"
    response.headers["x-content-type-options"] = "nosniff"


def _unavailable() -> ApiError:
    return ApiError(status_code=404, code=ErrorCode.NOT_FOUND, message="Reading view unavailable.")


archive_reader = APIRouter(tags=["SEC HTML"], responses={404: {"model": ErrorResponse}})


@archive_reader.get("/api/v1/document-versions/{version_id}/reading/{run_id}")
def read_current(
    version_id: UUID,
    run_id: UUID,
    container: ContainerDependency,
    context: WorkspaceContextDependency,
    response: Response,
    page: Annotated[int, Query(ge=0)] = 0,
) -> SecReadingPage:
    _private(response)
    try:
        return SecReadingPage.from_page(
            current_page(
                container.session_factory,
                container.object_storage,
                context,
                version_id,
                run_id,
                page,
            )
        )
    except SecSourceUnavailableError, ValueError, TypeError, ObjectStorageError, OSError:
        raise _unavailable() from None
    except SQLAlchemyError:
        raise ApiError(
            status_code=500, code=ErrorCode.INTERNAL_ERROR, message="Reading unavailable."
        ) from None


def create_sec_evidence_router(history: SecCitationHistory | None = None) -> APIRouter:
    """Resolve HTML spans only in runtimes with explicit SEC research capability."""
    router = APIRouter(
        prefix="/api/v1", tags=["evidence"], responses={404: {"model": ErrorResponse}}
    )

    def service(request: Request) -> SecCitationHistory:
        reader = history
        if reader is None:
            container = get_container(request)
            reader = SecCitationHistory(
                container.session_factory,
                container.object_storage,
                container.resolve_evidence_span_service,
            )
        return reader

    def resolve(
        request: Request,
        context: WorkspaceContext,
        response: Response,
        reference: UUID,
        answer_id: UUID | None,
    ) -> SecSourceResult:
        try:
            reader = service(request)
            source = (
                reader.saved(context, answer_id, reference)
                if answer_id is not None
                else reader.incognito(context, reference)
            )
            _private(response)
            return _view(source, reference)
        except EvidenceSpanUnavailableError:
            raise ApiError(
                status_code=404, code=ErrorCode.NOT_FOUND, message="evidence span was not found"
            ) from None
        except SQLAlchemyError, ValueError:
            raise ApiError(
                status_code=500,
                code=ErrorCode.INTERNAL_ERROR,
                message="evidence span could not be resolved",
            ) from None

    @router.get("/answers/{answer_id}/evidence-spans/{span_id}")
    def saved(
        answer_id: UUID,
        span_id: UUID,
        context: WorkspaceContextDependency,
        response: Response,
        request: Request,
    ) -> SecSourceResult:
        return resolve(request, context, response, span_id, answer_id)

    @router.get("/incognito/evidence-spans/{reference}")
    def incognito(
        reference: UUID, context: WorkspaceContextDependency, response: Response, request: Request
    ) -> SecSourceResult:
        return resolve(request, context, response, reference, None)

    def citation_page(
        request: Request,
        response: Response,
        context: WorkspaceContext,
        reference: UUID,
        answer: UUID | None,
        page: int | None,
    ) -> SecReadingPage:
        _private(response)
        try:
            reader = service(request)
            source = (
                reader.saved(context, answer, reference, reading=True, page=page)
                if answer
                else reader.incognito(context, reference, reading=True, page=page)
            )
            if source.reading is None:
                raise _unavailable()
            return SecReadingPage.from_page(source.reading)
        except EvidenceSpanUnavailableError:
            raise _unavailable() from None
        except SQLAlchemyError:
            raise ApiError(
                status_code=500, code=ErrorCode.INTERNAL_ERROR, message="Reading unavailable."
            ) from None

    @router.get("/answers/{answer_id}/evidence-spans/{span_id}/reading")
    def saved_page(
        answer_id: UUID,
        span_id: UUID,
        context: WorkspaceContextDependency,
        response: Response,
        request: Request,
        page: Annotated[int | None, Query(ge=0)] = None,
    ) -> SecReadingPage:
        return citation_page(request, response, context, span_id, answer_id, page)

    @router.get("/incognito/evidence-spans/{reference}/reading")
    def temporary_page(
        reference: UUID,
        context: WorkspaceContextDependency,
        response: Response,
        request: Request,
        page: Annotated[int | None, Query(ge=0)] = None,
    ) -> SecReadingPage:
        return citation_page(request, response, context, reference, None, page)

    return router
