"""Find runs with unused vectors and store the receipt of their removal."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import ColumnElement, and_, select, update

from investment_research.infrastructure.database.session import SessionFactory
from investment_research.modules.documents.domain import DocumentLifecycleState
from investment_research.modules.documents.persistence import DocumentRow, DocumentVersionRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.domain import (
    M0_DISABLED_EMBEDDING_CONFIG_VERSION,
    ProcessingState,
)
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ProcessingRunRow,
)
from investment_research.modules.search.application import dense_vector_id
from investment_research.modules.search.contracts import DenseVectorId
from investment_research.modules.search.vector_cleanup import UnusedRunVectors


def _unused(context: WorkspaceContext) -> ColumnElement[bool]:
    """Only an indexing run can become active, so a finished run without active text stays unused.

    A waiting or running replacement is not finished and therefore keeps its vectors.
    """
    run, chunks = ProcessingRunRow, ChunkSetRow
    of_run = (
        select(chunks.id)
        .where(chunks.workspace_id == run.workspace_id, chunks.processing_run_id == run.id)
        .correlate(run)
    )
    return and_(
        run.workspace_id == context.workspace_id,
        run.state.in_((ProcessingState.SEARCHABLE, ProcessingState.FAILED)),
        run.embedding_config_version != M0_DISABLED_EMBEDDING_CONFIG_VERSION,
        run.vectors_removed_at.is_(None),
        of_run.exists(),
        ~of_run.where(chunks.is_active.is_(True)).exists(),
    )


def _active_document() -> ColumnElement[bool]:
    """Leave a document to its own purge as soon as the deletion was requested."""
    return and_(
        DocumentVersionRow.workspace_id == ProcessingRunRow.workspace_id,
        DocumentVersionRow.id == ProcessingRunRow.document_version_id,
        DocumentRow.workspace_id == DocumentVersionRow.workspace_id,
        DocumentRow.id == DocumentVersionRow.document_id,
        DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
    )


@dataclass(frozen=True, slots=True)
class PostgresUnusedVectorStore:
    """Lock the document before the run, in the same order as a deletion."""

    sessions: SessionFactory

    def list_unused(
        self, context: WorkspaceContext, *, finished_before: datetime, limit: int
    ) -> Sequence[UnusedRunVectors]:
        run = ProcessingRunRow
        with self.sessions.begin() as db:
            runs = db.execute(
                select(run.id, run.embedding_config_version)
                .where(_unused(context), _active_document(), run.completed_at < finished_before)
                .order_by(run.completed_at, run.id)
                .limit(limit)
            ).all()
            chunks: defaultdict[UUID, list[UUID]] = defaultdict(list)
            for run_id, chunk_id in db.execute(
                select(ChunkRow.processing_run_id, ChunkRow.id)
                .where(
                    ChunkRow.workspace_id == context.workspace_id,
                    ChunkRow.processing_run_id.in_([run_id for run_id, _ in runs]),
                )
                .order_by(ChunkRow.id)
            ):
                chunks[run_id].append(chunk_id)
        return [
            UnusedRunVectors(run_id, _vector_ids(context, chunks[run_id], configuration))
            for run_id, configuration in runs
        ]

    def record_removed(
        self, context: WorkspaceContext, processing_run_id: UUID, removed_at: datetime
    ) -> bool:
        run = ProcessingRunRow
        with self.sessions.begin() as db:
            document = db.scalar(
                select(DocumentRow.id)
                .where(
                    run.workspace_id == context.workspace_id,
                    run.id == processing_run_id,
                    _active_document(),
                )
                .with_for_update(read=True, of=DocumentRow)
            )
            if document is None:
                return False
            changed = db.scalar(
                update(run)
                .where(_unused(context), run.id == processing_run_id)
                .values(vectors_removed_at=removed_at)
                .returning(run.id)
                .execution_options(synchronize_session=False)
            )
            return changed is not None


def _vector_ids(
    context: WorkspaceContext, chunks: list[UUID], configuration: str
) -> tuple[DenseVectorId, ...]:
    return tuple(
        dense_vector_id(context, chunk_id=chunk, embedding_config_version=configuration)
        for chunk in chunks
    )
