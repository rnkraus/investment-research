"""Read one complete active PDF layout under a caller-owned repeatable snapshot."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from investment_research.infrastructure.search.openai import (
    OPENAI_EMBEDDING_INPUT_MICRO_USD_PER_MILLION_TOKENS,
)
from investment_research.modules.documents.domain import (
    DocumentLifecycleState,
    OriginalMediaType,
    SourceLocatorKind,
)
from investment_research.modules.documents.persistence import (
    DocumentRow,
    DocumentVersionRow,
    OriginalArtifactRow,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import (
    ProviderBudgetPolicy,
    ProviderCostPolicy,
    utc_month_window,
)
from investment_research.modules.operations.persistence import SqlAlchemyProviderOperationRepository
from investment_research.modules.processing.application import (
    M1_PROCESSING_PROFILE,
    ProcessingProfile,
    ProcessingRunUnavailableError,
)
from investment_research.modules.processing.chunk_layout import MEMBERS, Member, PackedChunk
from investment_research.modules.processing.contracts import (
    M1_MAX_BLOCK_CHARACTERS,
    MAX_CONFIGURABLE_EXTRACTED_CHARACTERS,
)
from investment_research.modules.processing.domain import ProcessingState, StructureBlock
from investment_research.modules.processing.image_evidence import IMAGE_EVIDENCE_CHUNKER
from investment_research.modules.processing.pdf_preview import (
    PdfLayoutPreview,
    estimate_pdf_chunks,
    estimate_pdf_layout,
)
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ChunkSourceRangeRow,
    ProcessingRunRow,
    StructureBlockRow,
)
from investment_research.modules.processing.preview_layout import PREVIEW_CHUNKER, preview_config

from .chunk_membership import verify_layout
from .pdf_reread import quote_reread

# Bound ORM allocation even for documents packed with single-character blocks.
_MAX_PREVIEW_BLOCKS = 20_000


# Only an explicitly trusted historical model/index pair can be re-embedded.
PreviousSpaces = frozenset[tuple[str, str]]


@dataclass(frozen=True)
class PdfInputs:
    category: str
    blocks: tuple[StructureBlock, ...]
    existing: tuple[PackedChunk, ...] | None = None


def saved_chunks(
    db: Session, batch: ChunkSetRow, blocks: tuple[StructureBlock, ...]
) -> tuple[PackedChunk, ...]:
    """Recover the exact existing partition, without running a new grouping policy."""
    c, r = ChunkRow, ChunkSourceRangeRow
    sizes = db.scalars(
        select(func.count(r.ordinal))
        .join(c, c.id == r.chunk_id)
        .where(
            r.workspace_id == batch.workspace_id,
            r.chunk_set_id == batch.id,
            r.document_version_id == batch.document_version_id,
            r.processing_run_id == batch.processing_run_id,
        )
        .group_by(c.ordinal)
        .order_by(c.ordinal)
    ).all()
    if sum(sizes) != len(blocks) or any(not 1 <= size <= MEMBERS for size in sizes):
        raise ProcessingRunUnavailableError
    offset = 0
    plans = []
    for size in sizes:
        group = blocks[offset : offset + size]
        if len({b.page_number for b in group}) != 1:
            raise ProcessingRunUnavailableError
        members = []
        start = 0
        for b in group:
            members.append(Member(b.id, start, start + len(b.text)))
            start += len(b.text) + 1
        plans.append(PackedChunk("\n".join(b.text for b in group), tuple(members)))
        offset += size
    result = tuple(plans)
    verify_layout(db, batch, result)
    return result


def read_pdf_blocks(
    db: Session,
    context: WorkspaceContext,
    version: UUID,
    expected_run: UUID,
    previous_spaces: PreviousSpaces = frozenset(),
) -> PdfInputs:
    scope = context.workspace_id
    d, v, a = DocumentRow, DocumentVersionRow, OriginalArtifactRow
    r, s = ProcessingRunRow, ChunkSetRow
    profile = M1_PROCESSING_PROFILE
    source = db.execute(
        select(d.document_type, s, r.embedding_config_version, r.dense_index_config_version)
        .select_from(d)
        .join(v, and_(v.id == d.current_version_id, v.document_id == d.id))
        .join(a, a.document_version_id == v.id)
        .join(r, r.document_version_id == v.id)
        .join(s, and_(s.processing_run_id == r.id, s.document_version_id == v.id))
        .where(
            d.workspace_id == scope,
            d.lifecycle_state == DocumentLifecycleState.ACTIVE,
            v.workspace_id == scope,
            v.id == version,
            a.workspace_id == scope,
            a.media_type == OriginalMediaType.PDF,
            a.checksum_sha256 == v.content_sha256,
            r.workspace_id == scope,
            r.id == expected_run,
            r.state == ProcessingState.SEARCHABLE,
            r.lexical_config_version == profile.lexical_config_version,
            s.workspace_id == scope,
            s.is_active.is_(True),
            s.chunker_version == r.chunker_version,
            s.chunking_config_version == r.chunking_config_version,
            s.lexical_config_version == r.lexical_config_version,
        )
    ).one_or_none()
    if source is None:
        raise ProcessingRunUnavailableError
    category, batch, embedding, index = source
    chunk_set = batch.id
    if batch.chunker_version == PREVIEW_CHUNKER:
        if (
            batch.chunking_config_version != preview_config(category)
            or (embedding, index) not in previous_spaces
            or embedding == profile.embedding_config_version
            or index == profile.dense_index_config_version
        ):
            raise ProcessingRunUnavailableError
    elif (
        batch.chunker_version != profile.chunker_version
        or embedding != profile.embedding_config_version
        or index != profile.dense_index_config_version
    ):
        raise ProcessingRunUnavailableError
    b, c = StructureBlockRow, ChunkRow
    block_scope = (
        b.workspace_id == scope,
        b.document_version_id == version,
        b.processing_run_id == expected_run,
    )
    chunk_scope = (
        c.workspace_id == scope,
        c.document_version_id == version,
        c.processing_run_id == expected_run,
        c.chunk_set_id == chunk_set,
    )
    count, chars, longest = db.execute(
        select(
            func.count(b.id), func.sum(func.length(b.text)), func.max(func.length(b.text))
        ).where(*block_scope)
    ).one()
    if (
        not 0 < count <= _MAX_PREVIEW_BLOCKS
        or chars > MAX_CONFIGURABLE_EXTRACTED_CHARACTERS
        or longest > M1_MAX_BLOCK_CHARACTERS
        or (
            batch.chunker_version != PREVIEW_CHUNKER
            and db.scalar(select(func.count(c.id)).where(*chunk_scope)) != count
        )
    ):
        raise ProcessingRunUnavailableError
    statement = select(b).where(*block_scope).order_by(b.ordinal)
    if batch.chunker_version != PREVIEW_CHUNKER:
        statement = statement.join(c, c.structure_block_id == b.id).where(
            *chunk_scope, c.ordinal == b.ordinal, c.text == b.text
        )
    try:
        blocks = tuple(
            StructureBlock.model_validate(row, from_attributes=True)
            for row in db.scalars(statement)
        )
        if len(blocks) != count or any(
            b.ordinal != i or b.source_locator_kind != SourceLocatorKind.PDF_PAGE
            for i, b in enumerate(blocks)
        ):
            raise ProcessingRunUnavailableError
        existing = (
            saved_chunks(db, batch, blocks) if batch.chunker_version == PREVIEW_CHUNKER else None
        )
        return PdfInputs(category, blocks, existing)
    except ValueError:
        raise ProcessingRunUnavailableError from None


def preview_pdf(
    db: Session,
    context: WorkspaceContext,
    version: UUID,
    expected_run: UUID,
    budget: ProviderBudgetPolicy,
    *,
    enabled: bool = False,
    previous_spaces: PreviousSpaces = frozenset(),
    balance: int | None = None,
    reread: ProcessingProfile | None = None,
) -> PdfLayoutPreview:
    """Estimate one update. With a profile, read the original again instead of regrouping text."""
    pending = db.scalar(
        select(ProcessingRunRow.id).where(
            ProcessingRunRow.workspace_id == context.workspace_id,
            ProcessingRunRow.document_version_id == version,
            ProcessingRunRow.state.not_in((ProcessingState.SEARCHABLE, ProcessingState.FAILED)),
            # Text read from images is complete without the dense index.
            ProcessingRunRow.chunker_version != IMAGE_EVIDENCE_CHUNKER,
        )
    )
    remaining = pdf_balance(db, context, budget) if balance is None else balance
    policy = ProviderCostPolicy(
        input_micro_usd_per_million_units=OPENAI_EMBEDDING_INPUT_MICRO_USD_PER_MILLION_TOKENS,
        output_micro_usd_per_million_units=0,
    )
    if reread is not None:
        quote = quote_reread(
            db,
            context,
            version,
            expected_run,
            reread,
            remaining_micro_usd=remaining,
            cost_policy=policy,
        )
    else:
        inputs = read_pdf_blocks(db, context, version, expected_run, previous_spaces)
        quote = _quote_layout(inputs, remaining, policy)
    return quote.model_copy(
        update={
            "can_submit": enabled
            and pending is None
            and quote.remaining_micro_usd >= quote.with_retries_micro_usd,
            "pending_run_id": pending,
        }
    )


def _quote_layout(
    inputs: PdfInputs, remaining: int, policy: ProviderCostPolicy
) -> PdfLayoutPreview:
    try:
        if inputs.existing is not None:
            return estimate_pdf_chunks(
                inputs.blocks[0],
                inputs.existing,
                current_chunks=len(inputs.existing),
                config=preview_config(inputs.category),
                remaining_micro_usd=remaining,
                cost_policy=policy,
                embedding_only=True,
            )
        return estimate_pdf_layout(
            inputs.blocks,
            document_type=inputs.category,
            remaining_micro_usd=remaining,
            cost_policy=policy,
        )
    except ValueError:
        raise ProcessingRunUnavailableError from None


def pdf_balance(db: Session, context: WorkspaceContext, budget: ProviderBudgetPolicy) -> int:
    start, end = utc_month_window(datetime.now(UTC))
    usage = SqlAlchemyProviderOperationRepository(db).summarize_cost(
        context, started_at_from=start, started_at_before=end
    )
    return max(0, budget.monthly_limit_micro_usd - usage.accounted_cost_micro_usd)
