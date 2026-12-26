"""Estimate one PDF layout from existing source blocks without publishing or embedding."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.operations.application import ProviderCostPolicy
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.search.contracts import M1_PROVIDER_MAX_ATTEMPTS
from investment_research.modules.search.indexing import (
    document_embedding_batches,
    embedding_input_bytes,
)

from .application import M1_PROCESSING_PROFILE
from .domain import StructureBlock
from .preview_layout import PREVIEW_CHUNKER, build_preview_layout, preview_config


class PdfLayoutPreview(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    document_version_id: UUID
    active_run_id: UUID
    preview_chunker: str
    preview_config: str
    embedding_config_version: str
    current_chunks: int = Field(gt=0)
    projected_chunks: int = Field(gt=0)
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
    sizes = [embedding_input_bytes(batch) for batch in document_embedding_batches(chunks)]
    single = sum(
        cost_policy.cost_for(ProviderUsage(input_units=size, output_units=0)) for size in sizes
    )
    return PdfLayoutPreview(
        document_version_id=blocks[0].document_version_id,
        active_run_id=blocks[0].processing_run_id,
        preview_chunker=PREVIEW_CHUNKER,
        preview_config=preview_config(document_type),
        embedding_config_version=M1_PROCESSING_PROFILE.embedding_config_version,
        current_chunks=len(blocks),
        projected_chunks=len(chunks),
        embedding_bytes=sum(sizes),
        batches=len(sizes),
        single_pass_micro_usd=single,
        with_retries_micro_usd=single * M1_PROVIDER_MAX_ATTEMPTS,
        remaining_micro_usd=remaining_micro_usd,
    )
