"""Opt-in SEC source router for retained answers and temporary references."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import Field
from sqlalchemy.exc import SQLAlchemyError

from investment_research.api.contracts import (
    ErrorCode,
    ErrorResponse,
    EvidenceHtmlBlockLocator,
    EvidenceSpanResult,
    StrictContract,
)
from investment_research.api.dependencies import WorkspaceContextDependency, get_container
from investment_research.api.errors import ApiError
from investment_research.infrastructure.evidence.sec_history import SecCitation, SecCitationHistory
from investment_research.modules.evidence.application import EvidenceSpanUnavailableError
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.sec.html_extraction import ExtractBlock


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
        omitted_images=source.omitted_images,
        withheld_blocks=source.withheld_blocks,
        gap_before=source.gap_before,
        gap_after=source.gap_after,
    )


def create_sec_evidence_router(history: SecCitationHistory | None = None) -> APIRouter:
    """Resolve HTML spans only in runtimes with explicit SEC research capability."""
    router = APIRouter(
        prefix="/api/v1", tags=["evidence"], responses={404: {"model": ErrorResponse}}
    )

    def resolve(
        request: Request,
        context: WorkspaceContext,
        response: Response,
        reference: UUID,
        answer_id: UUID | None,
    ) -> SecSourceResult:
        try:
            reader = history
            if reader is None:
                container = get_container(request)
                reader = SecCitationHistory(
                    container.session_factory,
                    container.object_storage,
                    container.resolve_evidence_span_service,
                )
            source = (
                reader.saved(context, answer_id, reference)
                if answer_id is not None
                else reader.incognito(context, reference)
            )
            response.headers["cache-control"] = "private, no-store"
            response.headers["x-content-type-options"] = "nosniff"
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

    return router
