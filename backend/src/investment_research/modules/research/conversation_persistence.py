"""SQLAlchemy mappings and scoped repository for research conversations."""

from collections.abc import Sequence
from datetime import datetime
from typing import Self
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ColumnElement,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Select,
    String,
    UniqueConstraint,
    and_,
    false,
    func,
    or_,
    select,
    update,
)
from sqlalchemy import Enum as SqlEnum
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, Session, mapped_column

from investment_research.infrastructure.database.base import Base
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.research.conversations import (
    CONVERSATION_TITLE_MAX_LENGTH,
    CONVERSATION_TURN_STALE_AFTER,
    NEUTRAL_CONVERSATION_TITLE,
    Conversation,
    ConversationBusyError,
    ConversationNotFoundError,
    ConversationStaleHistoryError,
    ConversationStatus,
    ConversationTitleSource,
    ConversationTurn,
    ConversationTurnAdmission,
    ConversationTurnFailure,
    ConversationTurnState,
    title_shares_question_content,
)
from investment_research.modules.research.domain import ResearchOutputMode


def _enum(enum_type: type, name: str) -> SqlEnum:
    return SqlEnum(
        enum_type,
        name=name,
        native_enum=False,
        create_constraint=False,
        validate_strings=True,
        values_callable=lambda members: [member.value for member in members],
        length=32,
    )


class ConversationRow(Base):
    """Persisted workspace-scoped conversation container without question or answer text."""

    __tablename__ = "conversations"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="RESTRICT"),
        CheckConstraint(
            f"title ~ '[^[:space:]]' AND char_length(title) <= {CONVERSATION_TITLE_MAX_LENGTH}",
            name="bounded_title",
        ),
        CheckConstraint(
            "title_source IN ('DERIVED', 'EDITED', 'USER', 'NEUTRAL')",
            name="conversation_title_source",
        ),
        CheckConstraint("status IN ('ACTIVE')", name="conversation_status"),
        CheckConstraint("last_activity_at >= created_at", name="ordered_activity_time"),
        Index(
            "ix_conversations_workspace_activity",
            "workspace_id",
            "last_activity_at",
            "id",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(String(CONVERSATION_TITLE_MAX_LENGTH), nullable=False)
    title_source: Mapped[ConversationTitleSource] = mapped_column(
        _enum(ConversationTitleSource, "conversation_title_source"), nullable=False
    )
    status: Mapped[ConversationStatus] = mapped_column(
        _enum(ConversationStatus, "conversation_status"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_activity_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    @classmethod
    def from_domain(cls, conversation: Conversation) -> Self:
        return cls(**conversation.model_dump())

    def to_domain(self) -> Conversation:
        return Conversation(
            id=self.id,
            workspace_id=self.workspace_id,
            title=self.title,
            title_source=self.title_source,
            status=self.status,
            created_at=self.created_at,
            last_activity_at=self.last_activity_at,
        )


class ConversationTurnRow(Base):
    """Ordered link from a conversation to one existing immutable research request."""

    __tablename__ = "conversation_turns"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        UniqueConstraint("workspace_id", "conversation_id", "ordinal"),
        UniqueConstraint("workspace_id", "submission_key"),
        UniqueConstraint("workspace_id", "research_request_id"),
        ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["workspace_id", "conversation_id"],
            ["conversations.workspace_id", "conversations.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "research_request_id"],
            ["research_requests.workspace_id", "research_requests.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "NOT inherits_question OR (ordinal > 0 AND research_request_id IS NOT NULL)",
            name="valid_question_origin",
        ),
        CheckConstraint("ordinal >= 0", name="non_negative_ordinal"),
        CheckConstraint(
            "mode IN ('answer', 'prompt_export', 'sources_only')", name="conversation_turn_mode"
        ),
        CheckConstraint(
            "state IN ('PENDING', 'COMPLETED', 'FAILED', 'REMOVED')",
            name="conversation_turn_state",
        ),
        CheckConstraint(
            "failure IS NULL OR failure IN ('PROVIDER_UNAVAILABLE', 'CONTEXT_LIMIT', "
            "'SOURCE_CONFLICT', 'INTERRUPTED', 'INTERNAL_ERROR')",
            name="conversation_turn_failure",
        ),
        CheckConstraint(
            "input_fingerprint IS NULL OR input_fingerprint ~ '^[0-9a-f]{64}$'",
            name="input_fingerprint_format",
        ),
        CheckConstraint(
            "(state = 'REMOVED' AND research_request_id IS NULL "
            "AND input_fingerprint IS NULL) OR "
            "(state <> 'REMOVED' AND research_request_id IS NOT NULL "
            "AND input_fingerprint IS NOT NULL)",
            name="removed_turn_is_content_free",
        ),
        CheckConstraint(
            "(state = 'PENDING' AND completed_at IS NULL AND failure IS NULL) OR "
            "(state = 'COMPLETED' AND completed_at IS NOT NULL AND failure IS NULL) OR "
            "(state = 'FAILED' AND completed_at IS NOT NULL AND failure IS NOT NULL) OR "
            "state = 'REMOVED'",
            name="consistent_turn_completion",
        ),
        CheckConstraint(
            "completed_at IS NULL OR completed_at >= created_at",
            name="ordered_turn_completion",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    conversation_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    mode: Mapped[ResearchOutputMode] = mapped_column(
        _enum(ResearchOutputMode, "conversation_turn_mode"), nullable=False
    )
    state: Mapped[ConversationTurnState] = mapped_column(
        _enum(ConversationTurnState, "conversation_turn_state"), nullable=False
    )
    failure: Mapped[ConversationTurnFailure | None] = mapped_column(
        _enum(ConversationTurnFailure, "conversation_turn_failure")
    )
    research_request_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    submission_key: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    inherits_question: Mapped[bool] = mapped_column(Boolean, server_default=false())
    input_fingerprint: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def to_domain(self) -> ConversationTurn:
        return ConversationTurn(
            inherits_question=self.inherits_question,
            id=self.id,
            workspace_id=self.workspace_id,
            conversation_id=self.conversation_id,
            ordinal=self.ordinal,
            mode=self.mode,
            state=self.state,
            failure=self.failure,
            research_request_id=self.research_request_id,
            submission_key=self.submission_key,
            input_fingerprint=self.input_fingerprint,
            created_at=self.created_at,
            completed_at=self.completed_at,
        )


def _stale_pending(workspace_id: UUID, now: datetime) -> ColumnElement[bool]:
    return and_(
        ConversationTurnRow.workspace_id == workspace_id,
        ConversationTurnRow.state == ConversationTurnState.PENDING,
        ConversationTurnRow.created_at <= now - CONVERSATION_TURN_STALE_AFTER,
    )


class SqlAlchemyConversationRepository:
    """Conversation repository bound to one caller-owned SQLAlchemy session."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, context: WorkspaceContext, conversation_id: UUID) -> Conversation | None:
        """Return a conversation from the trusted workspace only."""

        row = self._session.scalar(self._scoped(context, conversation_id))
        return None if row is None else row.to_domain()

    def list_page(
        self,
        context: WorkspaceContext,
        *,
        limit: int,
        after: tuple[datetime, UUID] | None = None,
    ) -> Sequence[Conversation]:
        """Return conversations by latest activity, newest first, with id as tie breaker."""

        statement = select(ConversationRow).where(
            ConversationRow.workspace_id == context.workspace_id
        )
        if after is not None:
            activity, conversation_id = after
            statement = statement.where(
                or_(
                    ConversationRow.last_activity_at < activity,
                    and_(
                        ConversationRow.last_activity_at == activity,
                        ConversationRow.id < conversation_id,
                    ),
                )
            )
        rows = self._session.scalars(
            statement.order_by(
                ConversationRow.last_activity_at.desc(), ConversationRow.id.desc()
            ).limit(limit)
        )
        return tuple(row.to_domain() for row in rows)

    def latest_turn(
        self, context: WorkspaceContext, conversation_id: UUID
    ) -> ConversationTurn | None:
        row = self._session.scalar(
            select(ConversationTurnRow)
            .where(
                ConversationTurnRow.workspace_id == context.workspace_id,
                ConversationTurnRow.conversation_id == conversation_id,
            )
            .order_by(ConversationTurnRow.ordinal.desc())
            .limit(1)
        )
        return None if row is None else row.to_domain()

    def list_turns(
        self, context: WorkspaceContext, conversation_id: UUID
    ) -> Sequence[ConversationTurn]:
        """Return turns of one scoped conversation in submission order."""

        rows = self._session.scalars(
            select(ConversationTurnRow)
            .where(
                ConversationTurnRow.workspace_id == context.workspace_id,
                ConversationTurnRow.conversation_id == conversation_id,
            )
            .order_by(ConversationTurnRow.ordinal)
        )
        return tuple(row.to_domain() for row in rows)

    def find_turn_by_submission_key(
        self, context: WorkspaceContext, submission_key: UUID
    ) -> ConversationTurn | None:
        """Return the turn already admitted for a client submission key, if any."""

        row = self._session.scalar(
            select(ConversationTurnRow).where(
                ConversationTurnRow.workspace_id == context.workspace_id,
                ConversationTurnRow.submission_key == submission_key,
            )
        )
        return None if row is None else row.to_domain()

    def find_turn_by_request(
        self, context: WorkspaceContext, research_request_id: UUID
    ) -> ConversationTurn | None:
        """Return the turn that owns a research request; legacy requests have none."""

        row = self._session.scalar(
            select(ConversationTurnRow).where(
                ConversationTurnRow.workspace_id == context.workspace_id,
                ConversationTurnRow.research_request_id == research_request_id,
            )
        )
        return None if row is None else row.to_domain()

    def lock_for_admission(
        self,
        context: WorkspaceContext,
        admission: ConversationTurnAdmission,
        now: datetime,
    ) -> None:
        """Create or lock the conversation and check the expected history before a request."""

        if admission.starts_conversation:
            if admission.title is None:  # guarded by the admission contract
                raise ValueError("a starting admission requires a title")
            self._session.add(
                ConversationRow(
                    id=admission.conversation_id,
                    workspace_id=context.workspace_id,
                    title=admission.title,
                    title_source=ConversationTitleSource.DERIVED,
                    status=ConversationStatus.ACTIVE,
                    created_at=now,
                    last_activity_at=now,
                )
            )
            return

        row = self._session.scalar(
            self._scoped(context, admission.conversation_id).with_for_update()
        )
        if row is None:
            raise ConversationNotFoundError("conversation not found")
        self.expire_stale_turns(context, admission.conversation_id, now)
        turns = self.list_turns(context, admission.conversation_id)
        if len(turns) != admission.ordinal:
            raise ConversationStaleHistoryError("conversation history changed")
        if any(turn.is_running(now) for turn in turns):
            raise ConversationBusyError("a turn of this conversation is still running")
        if admission.previous_request_id is not None and (
            not turns or turns[-1].research_request_id != admission.previous_request_id
        ):
            raise ConversationStaleHistoryError("the preceding question was removed")
        row.last_activity_at = max(row.last_activity_at, now)

    def stage_turn(
        self,
        context: WorkspaceContext,
        admission: ConversationTurnAdmission,
        research_request_id: UUID,
        created_at: datetime,
    ) -> None:
        """Stage the turn after its request; the caller flushes inside one savepoint."""

        self._session.add(
            ConversationTurnRow(
                id=admission.turn_id,
                workspace_id=context.workspace_id,
                conversation_id=admission.conversation_id,
                ordinal=admission.ordinal,
                mode=admission.mode,
                state=ConversationTurnState.PENDING,
                failure=None,
                research_request_id=research_request_id,
                submission_key=admission.submission_key,
                input_fingerprint=admission.input_fingerprint,
                inherits_question=admission.resolved_question is not None,
                created_at=created_at,
                completed_at=None,
            )
        )

    def finish_turn(
        self,
        context: WorkspaceContext,
        turn_id: UUID,
        *,
        state: ConversationTurnState,
        failure: ConversationTurnFailure | None,
        completed_at: datetime,
    ) -> ConversationTurn | None:
        """Record a terminal outcome once; a removed or finished turn is left unchanged.

        A turn finishing after the stale bound is recorded as interrupted, matching what readers
        and admission already treat it as.
        """

        if state not in {ConversationTurnState.COMPLETED, ConversationTurnState.FAILED}:
            raise ValueError("a turn can only finish as COMPLETED or FAILED")
        row = self._session.scalar(
            select(ConversationTurnRow)
            .where(
                ConversationTurnRow.workspace_id == context.workspace_id,
                ConversationTurnRow.id == turn_id,
            )
            .with_for_update()
        )
        if row is None or not row.state.can_transition_to(state):
            return None
        if not row.to_domain().is_running(completed_at):
            # Past the stale bound the turn is interrupted, whether or not it was read before.
            state, failure = ConversationTurnState.FAILED, ConversationTurnFailure.INTERRUPTED
        row.state = state
        row.failure = failure
        row.completed_at = max(completed_at, row.created_at)
        return row.to_domain()

    def expire_stale_turns(
        self, context: WorkspaceContext, conversation_id: UUID, now: datetime
    ) -> None:
        """Mark abandoned PENDING turns as interrupted instead of leaving them running."""

        self._session.execute(
            update(ConversationTurnRow)
            .where(
                _stale_pending(context.workspace_id, now),
                ConversationTurnRow.conversation_id == conversation_id,
            )
            .values(
                state=ConversationTurnState.FAILED,
                failure=ConversationTurnFailure.INTERRUPTED,
                completed_at=func.greatest(ConversationTurnRow.created_at, now),
            )
            .execution_options(synchronize_session=False)
        )

    def rename(
        self,
        context: WorkspaceContext,
        conversation_id: UUID,
        title: str,
        first_question: str | None,
    ) -> Conversation | None:
        """Store a user title and remember whether it may still carry question content."""

        row = self._session.scalar(self._scoped(context, conversation_id).with_for_update())
        if row is None:
            return None
        carries_question = first_question is not None and title_shares_question_content(
            title, first_question
        )
        validated = Conversation.model_validate(row.to_domain().model_dump() | {"title": title})
        row.title = validated.title
        row.title_source = (
            ConversationTitleSource.EDITED if carries_question else ConversationTitleSource.USER
        )
        return row.to_domain()

    @staticmethod
    def neutral_title_values() -> dict[str, object]:
        """Return the column values of a title that no longer carries question content."""

        return {
            "title": NEUTRAL_CONVERSATION_TITLE,
            "title_source": ConversationTitleSource.NEUTRAL,
        }

    @staticmethod
    def _scoped(context: WorkspaceContext, conversation_id: UUID) -> Select[tuple[ConversationRow]]:
        return select(ConversationRow).where(
            ConversationRow.workspace_id == context.workspace_id,
            ConversationRow.id == conversation_id,
        )
