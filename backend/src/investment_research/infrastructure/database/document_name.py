"""PostgreSQL writes for the owner's display name of an archive document."""

from uuid import UUID

from sqlalchemy import select, update

from investment_research.infrastructure.database.document_titles import display_title
from investment_research.infrastructure.database.session import (
    SessionFactory,
    transactional_session,
)
from investment_research.modules.documents.domain import DocumentLifecycleState, DocumentTitle
from investment_research.modules.documents.persistence import DocumentRow, DocumentVersionRow
from investment_research.modules.identity.domain import WorkspaceContext


class PostgresDocumentNameWriter:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def rename(
        self, context: WorkspaceContext, document_id: UUID, name: DocumentTitle | None
    ) -> str | None:
        with transactional_session(self._session_factory) as session:
            version_id = session.scalar(
                update(DocumentRow)
                .where(
                    DocumentRow.workspace_id == context.workspace_id,
                    DocumentRow.id == document_id,
                    DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
                )
                .values(display_name=name)
                .returning(DocumentRow.current_version_id)
            )
            if version_id is None:
                return None
            return session.scalar(
                select(display_title()).where(
                    DocumentVersionRow.workspace_id == context.workspace_id,
                    DocumentVersionRow.id == version_id,
                )
            )
