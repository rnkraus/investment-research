"""Estimate one PDF layout from existing source blocks without publishing or embedding."""

from math import ceil
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.operations.application import ProviderCostPolicy
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.search.contracts import (
    M1_EMBEDDING_BATCH_LIMIT,
    M1_EMBEDDING_CHARACTER_LIMIT,
    M1_PROVIDER_MAX_ATTEMPTS,
)
from investment_research.modules.search.indexing import (
    document_embedding_batches,
    embedding_input_bytes,
)

from .application import M1_PROCESSING_PROFILE, ProcessingProfile
from .chunk_layout import PackedChunk
from .domain import StructureBlock
from .pdf_reread import reread_allowance
from .preview_layout import PREVIEW_CHUNKER, build_preview_layout, preview_config


class ConfirmPdfUpgrade(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    request_id: UUID
    expected_run: UUID
    preview_config: str = Field(min_length=1, max_length=128)
    embedding_config_version: str = Field(min_length=1, max_length=128)
    with_retries_micro_usd: int = Field(strict=True, gt=0)
    confirmed: Literal[True]

    @field_validator("confirmed", mode="before")
    @classmethod
    def require_consent(cls, value: object) -> bool:
        if value is not True:
            raise ValueError("Explicit confirmation required")
        return True


class PdfLayoutPreview(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    document_version_id: UUID
    active_run_id: UUID
    can_submit: bool = False
    pending_run_id: UUID | None = None
    preview_chunker: str
    preview_config: str
    embedding_config_version: str
    action: Literal["layout", "embedding", "reread"] = "layout"
    dense_index_config_version: str = M1_PROCESSING_PROFILE.dense_index_config_version
    current_chunks: int = Field(gt=0)
    # Unknown before a PDF is read again.
    projected_chunks: int | None = Field(gt=0)
    embedding_bytes: int = Field(gt=0)
    batches: int = Field(gt=0)
    single_pass_micro_usd: int = Field(ge=0)
    with_retries_micro_usd: int = Field(ge=0)
    remaining_micro_usd: int = Field(ge=0)
    preview_cost_micro_usd: Literal[0] = 0


def estimate_pdf_layout(
    blocks: tuple[StructureBlock, ...],
    *,
    document_type: str,
    remaining_micro_usd: int,
    cost_policy: ProviderCostPolicy,
) -> PdfLayoutPreview:
    """Budget for all inputs, without assuming reuse or a particular tokenizer."""
    chunks = build_preview_layout(
        blocks, locator=SourceLocatorKind.PDF_PAGE, document_type=document_type
    )
    return estimate_pdf_chunks(
        blocks[0],
        chunks,
        current_chunks=len(blocks),
        config=preview_config(document_type),
        remaining_micro_usd=remaining_micro_usd,
        cost_policy=cost_policy,
        embedding_only=False,
    )


def estimate_pdf_chunks(
    first: StructureBlock,
    chunks: tuple[PackedChunk, ...],
    *,
    current_chunks: int,
    config: str,
    remaining_micro_usd: int,
    cost_policy: ProviderCostPolicy,
    embedding_only: bool,
) -> PdfLayoutPreview:
    sizes = [embedding_input_bytes(batch) for batch in document_embedding_batches(chunks)]
    single = sum(
        cost_policy.cost_for(ProviderUsage(input_units=size, output_units=0)) for size in sizes
    )
    return PdfLayoutPreview(
        document_version_id=first.document_version_id,
        active_run_id=first.processing_run_id,
        preview_chunker=PREVIEW_CHUNKER,
        preview_config=config,
        action="embedding" if embedding_only else "layout",
        embedding_config_version=M1_PROCESSING_PROFILE.embedding_config_version,
        current_chunks=current_chunks,
        projected_chunks=len(chunks),
        embedding_bytes=sum(sizes),
        batches=len(sizes),
        single_pass_micro_usd=single,
        with_retries_micro_usd=single * M1_PROVIDER_MAX_ATTEMPTS,
        remaining_micro_usd=remaining_micro_usd,
    )


def reread_target(
    parser_version: str, parser_config_version: str, chunking_config_version: str
) -> str:
    """Name everything that decides the new text, so a confirmation covers exactly one target."""
    return "/".join((parser_version, parser_config_version, chunking_config_version))


def estimate_reread(
    *,
    version: UUID,
    active_run: UUID,
    profile: ProcessingProfile,
    stored_bytes: int,
    current_chunks: int,
    remaining_micro_usd: int,
    cost_policy: ProviderCostPolicy,
) -> PdfLayoutPreview:
    """Price the largest allowed text. Processing stops before any request if it is exceeded."""
    allowance = reread_allowance(stored_bytes)
    batches = max(
        ceil(allowance / M1_EMBEDDING_CHARACTER_LIMIT),
        ceil(current_chunks / M1_EMBEDDING_BATCH_LIMIT),
    )
    # Each batch rounds its cost up by less than one micro-US dollar.
    single = cost_policy.cost_for(ProviderUsage(input_units=allowance, output_units=0)) + batches
    return PdfLayoutPreview(
        document_version_id=version,
        active_run_id=active_run,
        preview_chunker=profile.chunker_version,
        preview_config=reread_target(
            profile.parser_version, profile.parser_config_version, profile.chunking_config_version
        ),
        action="reread",
        embedding_config_version=profile.embedding_config_version,
        dense_index_config_version=profile.dense_index_config_version,
        current_chunks=current_chunks,
        projected_chunks=None,
        embedding_bytes=allowance,
        batches=batches,
        single_pass_micro_usd=single,
        with_retries_micro_usd=single * M1_PROVIDER_MAX_ATTEMPTS,
        remaining_micro_usd=remaining_micro_usd,
    )
