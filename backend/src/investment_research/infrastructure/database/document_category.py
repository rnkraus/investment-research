"""PostgreSQL writes for logical archive document categories."""

from uuid import UUID

from sqlalchemy import update

from investment_research.infrastructure.database.session import (
    SessionFactory,
    transactional_session,
)
from investment_research.modules.documents.domain import DocumentCategory, DocumentLifecycleState
from investment_research.modules.documents.persistence import DocumentRow
from investment_research.modules.identity.domain import WorkspaceContext


class PostgresDocumentCategoryWriter:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def replace(
        self, context: WorkspaceContext, document_id: UUID, category: DocumentCategory
    ) -> bool:
        with transactional_session(self._session_factory) as session:
            updated_id = session.scalar(
                update(DocumentRow)
                .where(
                    DocumentRow.workspace_id == context.workspace_id,
                    DocumentRow.id == document_id,
                    DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
                )
                .values(document_type=category.value)
                .returning(DocumentRow.id)
            )
        return updated_id is not None
