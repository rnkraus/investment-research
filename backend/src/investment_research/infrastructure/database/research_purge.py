"""Shared physical removal of research requests and everything derived from them.

Document deletion (ADR-0019) and chat deletion both remove complete research requests. They share
one dependency order so neither path can leave answers, evidence links, or retrieval history behind.

Every path that touches conversations takes row locks in one global order to avoid deadlocks:
documents (deletion row locks or the source-guard FOR SHARE taken by request inserts), then
conversations (ordered by id), then research requests (ordered by id), then conversation turns.
Turn admission inserts its new request before locking the conversation, chat deletion locks owned
requests before it changes turns, and document deletion locks affected conversations before it
locks the affected requests.
"""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import Select, and_, delete, select, update
from sqlalchemy.orm import Session

from investment_research.modules.evidence.persistence import (
    AnswerValidationRow,
    StatementEvidenceRow,
)
from investment_research.modules.operations.persistence import ProviderOperationRow
from investment_research.modules.research.conversation_persistence import (
    ConversationRow,
    ConversationTurnRow,
)
from investment_research.modules.research.conversations import (
    NEUTRAL_CONVERSATION_TITLE,
    ConversationTitleSource,
    ConversationTurnState,
)
from investment_research.modules.research.persistence import (
    AnswerRow,
    AnswerStatementRow,
    ResearchRequestRow,
)
from investment_research.modules.search.persistence import RetrievalCandidateRow, RetrievalRunRow


def lock_conversations_of_requests(
    session: Session, workspace_id: UUID, request_ids: Select[tuple[UUID]]
) -> None:
    """Lock conversations whose turns reference the requests, before any request lock."""

    owning = select(ConversationTurnRow.conversation_id).where(
        ConversationTurnRow.workspace_id == workspace_id,
        ConversationTurnRow.research_request_id.in_(request_ids),
    )
    session.execute(
        select(ConversationRow.id)
        .where(ConversationRow.workspace_id == workspace_id, ConversationRow.id.in_(owning))
        .order_by(ConversationRow.id)
        .with_for_update()
    ).all()


def including_follow_ups(workspace_id: UUID, affected: Select[tuple[UUID]]) -> Select[tuple[UUID]]:
    """Follow immediate wording dependencies only, stopping at every independent question."""

    turn = ConversationTurnRow
    chain = (
        select(turn.conversation_id, turn.ordinal, turn.research_request_id)
        .where(turn.workspace_id == workspace_id, turn.research_request_id.in_(affected))
        .cte("dependent_turns", recursive=True)
    )
    chain = chain.union(
        select(turn.conversation_id, turn.ordinal, turn.research_request_id)
        .join(
            chain,
            and_(
                turn.conversation_id == chain.c.conversation_id,
                turn.ordinal == chain.c.ordinal + 1,
            ),
        )
        .where(turn.workspace_id == workspace_id, turn.inherits_question.is_(True))
    )
    return select(ResearchRequestRow.id).where(
        ResearchRequestRow.workspace_id == workspace_id,
        ResearchRequestRow.id.in_(affected.union(select(chain.c.research_request_id))),
    )


def purge_research_requests(
    session: Session, workspace_id: UUID, request_ids: Sequence[UUID]
) -> None:
    """Delete locked requests completely; keep content-free accounting and turn placeholders.

    Callers must already hold the locks of the owning conversations and of the requests.
    """

    if not request_ids:
        return
    _remove_conversation_content(session, workspace_id, request_ids)
    answer_ids = tuple(
        session.scalars(
            select(AnswerRow.id).where(
                AnswerRow.workspace_id == workspace_id,
                AnswerRow.research_request_id.in_(request_ids),
            )
        )
    )
    statement_ids = select(AnswerStatementRow.id).where(
        AnswerStatementRow.workspace_id == workspace_id,
        AnswerStatementRow.answer_id.in_(answer_ids),
    )
    retrieval_ids = select(RetrievalRunRow.id).where(
        RetrievalRunRow.workspace_id == workspace_id,
        RetrievalRunRow.research_request_id.in_(request_ids),
    )
    session.execute(
        update(ProviderOperationRow)
        .where(
            ProviderOperationRow.workspace_id == workspace_id,
            ProviderOperationRow.research_request_id.in_(request_ids),
        )
        .values(owner_deleted=True, research_request_id=None, processing_run_id=None)
    )
    for model, condition in (
        (AnswerValidationRow, AnswerValidationRow.answer_id.in_(answer_ids)),
        (StatementEvidenceRow, StatementEvidenceRow.answer_statement_id.in_(statement_ids)),
        (AnswerStatementRow, AnswerStatementRow.answer_id.in_(answer_ids)),
        (AnswerRow, AnswerRow.id.in_(answer_ids)),
        (RetrievalCandidateRow, RetrievalCandidateRow.retrieval_run_id.in_(retrieval_ids)),
        (RetrievalRunRow, RetrievalRunRow.research_request_id.in_(request_ids)),
        (ResearchRequestRow, ResearchRequestRow.id.in_(request_ids)),
    ):
        session.execute(
            delete(model)
            .where(model.workspace_id == workspace_id, condition)
            .execution_options(synchronize_session=False)
        )


def _remove_conversation_content(
    session: Session, workspace_id: UUID, request_ids: Sequence[UUID]
) -> None:
    """Turn surviving turns into content-free placeholders and neutralize derived titles."""

    removed = session.execute(
        update(ConversationTurnRow)
        .where(
            ConversationTurnRow.workspace_id == workspace_id,
            ConversationTurnRow.research_request_id.in_(request_ids),
        )
        .values(
            state=ConversationTurnState.REMOVED,
            research_request_id=None,
            input_fingerprint=None,
            inherits_question=False,
        )
        .returning(ConversationTurnRow.conversation_id, ConversationTurnRow.ordinal)
        .execution_options(synchronize_session=False)
    ).all()
    # Titles are derived from the first question only; later turns never feed the title.
    titled = {conversation_id for conversation_id, ordinal in removed if ordinal == 0}
    if not titled:
        return
    session.execute(
        update(ConversationRow)
        .where(
            ConversationRow.workspace_id == workspace_id,
            ConversationRow.id.in_(titled),
            ConversationRow.title_source.in_(
                [ConversationTitleSource.DERIVED, ConversationTitleSource.EDITED]
            ),
        )
        .values(title=NEUTRAL_CONVERSATION_TITLE, title_source=ConversationTitleSource.NEUTRAL)
        .execution_options(synchronize_session=False)
    )
