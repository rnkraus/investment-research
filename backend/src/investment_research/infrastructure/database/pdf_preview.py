"""Read one complete active PDF layout under a caller-owned repeatable snapshot."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from investment_research.infrastructure.search.openai import (
    OPENAI_EMBEDDING_INPUT_MICRO_USD_PER_MILLION_TOKENS,
)
from investment_research.modules.documents.domain import DocumentLifecycleState, OriginalMediaType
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
    ProcessingRunUnavailableError,
)
from investment_research.modules.processing.contracts import (
    M1_MAX_BLOCK_CHARACTERS,
    MAX_CONFIGURABLE_EXTRACTED_CHARACTERS,
)
from investment_research.modules.processing.domain import ProcessingState, StructureBlock
from investment_research.modules.processing.pdf_preview import PdfLayoutPreview, estimate_pdf_layout
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ProcessingRunRow,
    StructureBlockRow,
)

# Bound ORM allocation even for documents packed with single-character blocks.
_MAX_PREVIEW_BLOCKS = 20_000


def read_pdf_blocks(
    db: Session,
    context: WorkspaceContext,
    version: UUID,
    expected_run: UUID,
) -> tuple[str, tuple[StructureBlock, ...]]:
    scope = context.workspace_id
    d, v, a = DocumentRow, DocumentVersionRow, OriginalArtifactRow
    r, s = ProcessingRunRow, ChunkSetRow
    profile = M1_PROCESSING_PROFILE
    source = db.execute(
        select(d.document_type, s.id)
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
            r.embedding_config_version == profile.embedding_config_version,
            r.chunker_version == profile.chunker_version,
            r.dense_index_config_version == profile.dense_index_config_version,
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
    category, chunk_set = source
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
        or db.scalar(select(func.count(c.id)).where(*chunk_scope)) != count
    ):
        raise ProcessingRunUnavailableError
    # Only the single-block layout has a one-to-one mapping at identical ordinals.
    rows = db.scalars(
        select(b)
        .join(c, c.structure_block_id == b.id)
        .where(*block_scope, *chunk_scope, c.ordinal == b.ordinal, c.text == b.text)
        .order_by(b.ordinal)
    )
    try:
        blocks = tuple(StructureBlock.model_validate(row, from_attributes=True) for row in rows)
        if len(blocks) != count:
            raise ProcessingRunUnavailableError
        return category, blocks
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
) -> PdfLayoutPreview:
    category, blocks = read_pdf_blocks(db, context, version, expected_run)
    pending = db.scalar(
        select(ProcessingRunRow.id).where(
            ProcessingRunRow.workspace_id == context.workspace_id,
            ProcessingRunRow.document_version_id == version,
            ProcessingRunRow.state.not_in((ProcessingState.SEARCHABLE, ProcessingState.FAILED)),
        )
    )
    start, end = utc_month_window(datetime.now(UTC))
    usage = SqlAlchemyProviderOperationRepository(db).summarize_cost(
        context, started_at_from=start, started_at_before=end
    )
    try:
        quote = estimate_pdf_layout(
            blocks,
            document_type=category,
            remaining_micro_usd=max(
                0, budget.monthly_limit_micro_usd - usage.accounted_cost_micro_usd
            ),
            cost_policy=ProviderCostPolicy(
                input_micro_usd_per_million_units=OPENAI_EMBEDDING_INPUT_MICRO_USD_PER_MILLION_TOKENS,
                output_micro_usd_per_million_units=0,
            ),
        )
    except ValueError:
        raise ProcessingRunUnavailableError from None
    return quote.model_copy(
        update={
            "can_submit": enabled
            and pending is None
            and quote.remaining_micro_usd >= quote.with_retries_micro_usd,
            "pending_run_id": pending,
        }
    )
