"""Assign archive categories to SEC documents without replacing a choice of the owner."""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import exists, select, update
from sqlalchemy.orm import Session

from investment_research.modules.documents.domain import DocumentCategory, DocumentLifecycleState
from investment_research.modules.documents.persistence import DocumentRow, DocumentVersionRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.domain import StructureBlockType
from investment_research.modules.processing.persistence import ChunkSetRow, StructureBlockRow
from investment_research.modules.sec.categories import is_classified_by_text, sec_document_category
from investment_research.modules.sec.persistence import SecDocumentSourceRow, SecHtmlExtractionRow

from .document_titles import display_title
from .session import SessionFactory, transactional_session

# The only categories that an application before this change can read.
_LEGACY = (DocumentCategory.EARNINGS_BRIEF, DocumentCategory.TRANSCRIPT)


def classify_first_extraction(
    session: Session, workspace_id: UUID, version_id: UUID, run_id: UUID, texts: Sequence[str]
) -> None:
    """Replace the capture default once, inside the transaction that stores the first text."""

    source, extraction = SecDocumentSourceRow, SecHtmlExtractionRow
    row = session.execute(
        select(source.document_id, source.document_type).where(
            source.workspace_id == workspace_id,
            source.document_version_id == version_id,
            ~exists().where(
                extraction.workspace_id == workspace_id,
                extraction.document_version_id == version_id,
                extraction.processing_run_id != run_id,
            ),
        )
    ).one_or_none()
    if row is None or not is_classified_by_text(row.document_type):
        return
    _replace(
        session,
        workspace_id,
        row.document_id,
        expected=DocumentCategory.REGULATORY_FILING,
        category=sec_document_category(row.document_type, texts),
    )


@dataclass(frozen=True, slots=True)
class SecCategoryChange:
    document_id: UUID
    title: str
    category: DocumentCategory


@dataclass(frozen=True, slots=True)
class PostgresSecCategoryStore:
    """Work on documents that still have the fixed category of earlier imports."""

    sessions: SessionFactory

    def preview(self, context: WorkspaceContext) -> tuple[SecCategoryChange, ...]:
        with transactional_session(self.sessions) as session:
            return self._changes(session, context)

    def apply(self, context: WorkspaceContext) -> tuple[SecCategoryChange, ...]:
        with transactional_session(self.sessions) as session:
            return tuple(
                change
                for change in self._changes(session, context)
                if _replace(
                    session,
                    context.workspace_id,
                    change.document_id,
                    expected=DocumentCategory.EARNINGS_BRIEF,
                    category=change.category,
                )
            )

    def restore_legacy(self, context: WorkspaceContext) -> int:
        """Return every document to a category that the previous application version can read."""

        with transactional_session(self.sessions) as session:
            return len(
                session.scalars(
                    update(DocumentRow)
                    .where(
                        DocumentRow.workspace_id == context.workspace_id,
                        DocumentRow.document_type.not_in(_LEGACY),
                    )
                    .values(document_type=DocumentCategory.EARNINGS_BRIEF.value)
                    .returning(DocumentRow.id)
                ).all()
            )

    def _changes(
        self, session: Session, context: WorkspaceContext
    ) -> tuple[SecCategoryChange, ...]:
        scope = context.workspace_id
        document, version, source = DocumentRow, DocumentVersionRow, SecDocumentSourceRow
        rows = session.execute(
            select(document.id, version.id.label("version_id"), source.document_type)
            .add_columns(display_title())
            .select_from(document)
            .join(
                version,
                (version.workspace_id == document.workspace_id)
                & (version.id == document.current_version_id),
            )
            .join(
                source,
                (source.workspace_id == version.workspace_id)
                & (source.document_version_id == version.id),
            )
            .where(
                document.workspace_id == scope,
                document.lifecycle_state == DocumentLifecycleState.ACTIVE,
                document.document_type == DocumentCategory.EARNINGS_BRIEF,
            )
            .order_by(document.created_at, document.id)
        ).all()
        changes = (
            SecCategoryChange(
                row.id,
                row.title,
                sec_document_category(
                    row.document_type,
                    active_texts(session, scope, row.version_id)
                    if is_classified_by_text(row.document_type)
                    else (),
                ),
            )
            for row in rows
        )
        return tuple(c for c in changes if c.category is not DocumentCategory.EARNINGS_BRIEF)


def active_texts(
    session: Session, workspace_id: UUID, version_id: UUID, *, tables: bool = False
) -> Sequence[str]:
    """Read the searchable text outside of tables, or only the text inside of them."""
    block, chunks = StructureBlockRow, ChunkSetRow
    return session.scalars(
        select(block.text)
        .where(
            block.workspace_id == workspace_id,
            block.document_version_id == version_id,
            (block.block_type == StructureBlockType.TABLE) == tables,
            exists().where(
                chunks.workspace_id == workspace_id,
                chunks.document_version_id == version_id,
                chunks.processing_run_id == block.processing_run_id,
                chunks.is_active.is_(True),
            ),
        )
        .order_by(block.ordinal)
    ).all()


def _replace(
    session: Session,
    workspace_id: UUID,
    document_id: UUID,
    *,
    expected: DocumentCategory,
    category: DocumentCategory,
) -> bool:
    """Write only while the expected value is still stored, so an edit by the owner wins."""

    return (
        session.scalar(
            update(DocumentRow)
            .where(
                DocumentRow.workspace_id == workspace_id,
                DocumentRow.id == document_id,
                DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
                DocumentRow.document_type == expected.value,
            )
            .values(document_type=category.value)
            .returning(DocumentRow.id)
        )
        is not None
    )
