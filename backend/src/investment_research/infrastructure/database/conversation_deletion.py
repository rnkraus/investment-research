"""PostgreSQL adapter for permanent, transactional chat deletion."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.research_purge import purge_research_requests
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.research.conversation_persistence import (
    ConversationRow,
    ConversationTurnRow,
    SqlAlchemyConversationRepository,
)
from investment_research.modules.research.conversations import ConversationBusyError
from investment_research.modules.research.persistence import ResearchRequestRow


class PostgresConversationDeletionRepository:
    """Delete one conversation and only the research it owns, in the caller's transaction."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def delete(self, context: WorkspaceContext, conversation_id: UUID, now: datetime) -> bool:
        """Return False when the conversation is not visible in the trusted workspace."""

        workspace_id = context.workspace_id
        conversation = self._session.scalar(
            select(ConversationRow.id)
            .where(
                ConversationRow.workspace_id == workspace_id,
                ConversationRow.id == conversation_id,
            )
            .with_for_update()
        )
        if conversation is None:
            return False
        # Global lock order: documents, conversations, requests, turns. Chat deletion takes no
        # document locks, then locks owned requests before it changes any turn.
        owned_requests = select(ConversationTurnRow.research_request_id).where(
            ConversationTurnRow.workspace_id == workspace_id,
            ConversationTurnRow.conversation_id == conversation_id,
            ConversationTurnRow.research_request_id.is_not(None),
        )
        request_ids = tuple(
            self._session.scalars(
                select(ResearchRequestRow.id)
                .where(
                    ResearchRequestRow.workspace_id == workspace_id,
                    ResearchRequestRow.id.in_(owned_requests),
                )
                .order_by(ResearchRequestRow.id)
                .with_for_update()
            )
        )
        conversations = SqlAlchemyConversationRepository(self._session)
        conversations.expire_stale_turns(context, conversation_id, now)
        if any(turn.is_running(now) for turn in conversations.list_turns(context, conversation_id)):
            raise ConversationBusyError("a turn of this conversation is still running")
        for model, condition in (
            (ConversationTurnRow, ConversationTurnRow.conversation_id == conversation_id),
            (ConversationRow, ConversationRow.id == conversation_id),
        ):
            self._session.execute(
                delete(model)
                .where(model.workspace_id == workspace_id, condition)
                .execution_options(synchronize_session=False)
            )
        purge_research_requests(self._session, workspace_id, request_ids)
        return True
