"""Read a stored PDF again with another processing profile. The original never changes."""

from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from investment_research.modules.documents.domain import DocumentLifecycleState, OriginalMediaType
from investment_research.modules.documents.persistence import (
    DocumentRow,
    DocumentVersionRow,
    OriginalArtifactRow,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import ProviderCostPolicy
from investment_research.modules.processing.application import (
    ProcessingProfile,
    ProcessingRunUnavailableError,
)
from investment_research.modules.processing.domain import ProcessingState
from investment_research.modules.processing.pdf_preview import PdfLayoutPreview, estimate_reread
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ProcessingRunRow,
    StructureBlockRow,
)


def pdf_original(scope: UUID, version: UUID) -> Select[tuple[OriginalArtifactRow]]:
    """Select the PDF only while its document is active and this version is current."""
    d, v, a = DocumentRow, DocumentVersionRow, OriginalArtifactRow
    return (
        select(a)
        .join(v, v.id == a.document_version_id)
        .join(d, (d.id == v.document_id) & (d.current_version_id == v.id))
        .where(
            a.workspace_id == scope,
            v.workspace_id == scope,
            d.workspace_id == scope,
            v.id == version,
            d.lifecycle_state == DocumentLifecycleState.ACTIVE,
            a.media_type == OriginalMediaType.PDF,
            a.checksum_sha256 == v.content_sha256,
        )
    )


def quote_reread(
    db: Session,
    context: WorkspaceContext,
    version: UUID,
    expected_run: UUID,
    profile: ProcessingProfile,
    *,
    remaining_micro_usd: int,
    cost_policy: ProviderCostPolicy,
) -> PdfLayoutPreview:
    """Estimate one outdated PDF from its stored text. Current PDFs are unavailable."""
    scope = context.workspace_id
    r, s, b, c = ProcessingRunRow, ChunkSetRow, StructureBlockRow, ChunkRow
    if db.scalar(pdf_original(scope, version)) is None:
        raise ProcessingRunUnavailableError
    active = db.scalar(
        select(r)
        .join(s, (s.processing_run_id == r.id) & (s.document_version_id == r.document_version_id))
        .where(
            r.workspace_id == scope,
            r.document_version_id == version,
            r.id == expected_run,
            r.state == ProcessingState.SEARCHABLE,
            # The switch replaces the active set of this keyword index only.
            r.lexical_config_version == profile.lexical_config_version,
            s.workspace_id == scope,
            s.is_active.is_(True),
            s.lexical_config_version == r.lexical_config_version,
        )
    )
    if active is None or _versions(active) == _versions(profile):
        raise ProcessingRunUnavailableError
    stored = db.scalar(
        select(func.sum(func.octet_length(b.text))).where(
            b.workspace_id == scope, b.processing_run_id == active.id
        )
    )
    chunks = db.scalar(
        select(func.count(c.id)).where(c.workspace_id == scope, c.processing_run_id == active.id)
    )
    if not stored or not chunks:
        raise ProcessingRunUnavailableError
    return estimate_reread(
        version=version,
        active_run=active.id,
        profile=profile,
        stored_bytes=stored,
        current_chunks=chunks,
        remaining_micro_usd=remaining_micro_usd,
        cost_policy=cost_policy,
    )


def _versions(source: ProcessingRunRow | ProcessingProfile) -> tuple[str, ...]:
    return (
        source.parser_version,
        source.parser_config_version,
        source.chunker_version,
        source.chunking_config_version,
        source.embedding_config_version,
        source.dense_index_config_version,
    )
