"""Conversation lifecycle use cases without provider calls.

Retry semantics: a client sends one random submission key per intended turn. Reusing the key with
the same input returns the turn already admitted and never starts another paid run; reusing it with
different input is a conflict. The final uniqueness and history checks run again inside the
request transaction, so a race between the pre-check here and admission cannot create two turns.
"""

import hashlib
import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.research.citable_unit_contracts import CitableUnitLimitError
from investment_research.modules.research.contracts import ResearchRetrievalInput
from investment_research.modules.research.conversations import (
    CONVERSATION_TURN_LIMIT,
    Conversation,
    ConversationBusyError,
    ConversationError,
    ConversationNotFoundError,
    ConversationStaleHistoryError,
    ConversationSubmissionConflictError,
    ConversationTurn,
    ConversationTurnAdmission,
    ConversationTurnFailure,
    ConversationTurnLimitError,
    ConversationTurnState,
    derive_conversation_title,
)
from investment_research.modules.research.domain import ResearchOutputMode
from investment_research.modules.research.errors import (
    ResearchProviderUnavailableError,
    ResearchSourceIneligibleError,
)
from investment_research.modules.research.ports import (
    ConversationUnitOfWork,
    ConversationUnitOfWorkFactory,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ConversationSubmission:
    """Client intent for one turn: start a chat (no id) or continue one at an expected position."""

    submission_key: UUID
    mode: ResearchOutputMode
    conversation_id: UUID | None = None
    expected_ordinal: int = 0
    # Distinguish an explicit clear from an omitted filter even when both parse to defaults.
    context_fields: tuple[str, ...] = ()
    reset_context: bool = False
    ai_assisted: bool = False


@dataclass(frozen=True, slots=True)
class ConversationDetail:
    """One conversation and its ordered turns; content stays in the research records."""

    conversation: Conversation
    turns: tuple[ConversationTurn, ...]


@dataclass(frozen=True, slots=True)
class ConversationPage:
    """One page of conversations and the position after its last item, if more exist."""

    items: tuple[Conversation, ...]
    next_after: tuple[datetime, UUID] | None


def submission_fingerprint(
    retrieval_input: ResearchRetrievalInput, submission: ConversationSubmission
) -> str:
    """Hash the complete submitted intent; only equal input may replay a submission key."""

    payload: dict[str, object] = {
        "conversation_id": None
        if submission.conversation_id is None
        else str(submission.conversation_id),
        "expected_ordinal": submission.expected_ordinal,
        "mode": submission.mode.value,
        "input": retrieval_input.model_dump(mode="json", exclude={"conversation_turn"}),
    }
    # Non-default filters are already in the legacy fingerprint. Only explicit defaults
    # can change inheritance without changing that payload.
    if submission.expected_ordinal and submission.context_fields:
        defaults = set(submission.context_fields).difference(
            retrieval_input.model_dump(exclude_defaults=True)
        )
        if defaults:
            payload["explicit_defaults"] = sorted(defaults)
    if submission.reset_context:
        payload["reset_context"] = True
    if submission.ai_assisted:
        payload["ai_assisted"] = True
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def turn_failure_for(error: BaseException) -> ConversationTurnFailure:
    """Classify a failed run by content-free category only."""

    if isinstance(error, ResearchProviderUnavailableError):
        return ConversationTurnFailure.PROVIDER_UNAVAILABLE
    if isinstance(error, CitableUnitLimitError):
        return ConversationTurnFailure.CONTEXT_LIMIT
    if isinstance(error, ResearchSourceIneligibleError):
        return ConversationTurnFailure.SOURCE_CONFLICT
    if isinstance(error, Exception):
        return ConversationTurnFailure.INTERNAL_ERROR
    # Cancellation or shutdown stopped the run before it could finish.
    return ConversationTurnFailure.INTERRUPTED


def _aware_utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class ManageConversationsService:
    """Prepare, finish, read, rename, and delete conversations in short transactions."""

    unit_of_work_factory: ConversationUnitOfWorkFactory
    identifier_factory: Callable[[], UUID] = uuid4
    clock: Callable[[], datetime] = _aware_utc_now

    def prepare_turn(
        self,
        context: WorkspaceContext,
        retrieval_input: ResearchRetrievalInput,
        submission: ConversationSubmission,
    ) -> ConversationTurnAdmission | ConversationTurn:
        """Return an admission for a new turn, or the existing turn for a replayed key."""

        fingerprint = submission_fingerprint(retrieval_input, submission)
        with self.unit_of_work_factory() as unit_of_work:
            existing = unit_of_work.conversations.find_turn_by_submission_key(
                context, submission.submission_key
            )
            if existing is not None:
                # A removed placeholder no longer has a fingerprint; it is never re-run.
                if existing.input_fingerprint not in (None, fingerprint):
                    raise ConversationSubmissionConflictError("submission key reused")
                return self._current(unit_of_work, context, existing)
            if submission.conversation_id is None:
                if submission.expected_ordinal != 0:
                    raise ConversationStaleHistoryError("a new conversation starts at zero")
                return ConversationTurnAdmission(
                    turn_id=self.identifier_factory(),
                    conversation_id=self.identifier_factory(),
                    starts_conversation=True,
                    title=derive_conversation_title(retrieval_input.question),
                    ordinal=0,
                    mode=submission.mode,
                    submission_key=submission.submission_key,
                    input_fingerprint=fingerprint,
                )
            self.checked_latest(
                unit_of_work, context, submission.conversation_id, submission.expected_ordinal
            )

        return ConversationTurnAdmission(
            turn_id=self.identifier_factory(),
            conversation_id=submission.conversation_id,
            starts_conversation=False,
            ordinal=submission.expected_ordinal,
            mode=submission.mode,
            submission_key=submission.submission_key,
            input_fingerprint=fingerprint,
        )

    def checked_latest(
        self,
        unit_of_work: ConversationUnitOfWork,
        context: WorkspaceContext,
        conversation_id: UUID,
        expected_ordinal: int,
    ) -> ConversationTurn | None:
        """Check the head without expiring turns or fetching the entire history."""
        if unit_of_work.conversations.get(context, conversation_id) is None:
            raise ConversationNotFoundError("conversation not found")
        latest = unit_of_work.conversations.latest_turn(context, conversation_id)
        count = 0 if latest is None else latest.ordinal + 1
        if count != expected_ordinal:
            raise ConversationStaleHistoryError("conversation history changed")
        if latest is not None and latest.is_running(self.clock()):
            raise ConversationBusyError("a turn of this conversation is still running")
        if count >= CONVERSATION_TURN_LIMIT:
            raise ConversationTurnLimitError("conversation reached its turn limit")
        return latest

    def run_turn[T](
        self,
        context: WorkspaceContext,
        admission: ConversationTurnAdmission,
        operation: Callable[[], T],
    ) -> T | ConversationTurn:
        """Run one admitted turn's research and record its terminal state.

        Call this in the thread that runs the research, so the turn still finishes when the
        client disconnects. A conflicting admission whose submission already landed with equal
        input returns that turn as a replay; no research ran for this call in that case.
        """

        try:
            result = operation()
        except ConversationError:
            # Admission failed inside the request transaction, so this call created no turn.
            replay = self._replay(context, admission)
            if replay is None:
                raise
            return replay
        except BaseException as error:
            self._finish_quietly(context, admission.turn_id, turn_failure_for(error))
            raise
        self._finish_quietly(context, admission.turn_id, None)
        return result

    def _replay(
        self, context: WorkspaceContext, admission: ConversationTurnAdmission
    ) -> ConversationTurn | None:
        with self.unit_of_work_factory() as unit_of_work:
            existing = unit_of_work.conversations.find_turn_by_submission_key(
                context, admission.submission_key
            )
            if existing is None or existing.id == admission.turn_id:
                return None
            if existing.input_fingerprint not in (None, admission.input_fingerprint):
                return None
            return self._current(unit_of_work, context, existing)

    def _current(
        self,
        unit_of_work: ConversationUnitOfWork,
        context: WorkspaceContext,
        turn: ConversationTurn,
    ) -> ConversationTurn:
        """Apply the stale bound before a replay reports a turn, exactly as reads do."""

        now = self.clock()
        if turn.state is not ConversationTurnState.PENDING or turn.is_running(now):
            return turn
        unit_of_work.conversations.expire_stale_turns(context, turn.conversation_id, now)
        refreshed = unit_of_work.conversations.find_turn_by_submission_key(
            context, turn.submission_key
        )
        return turn if refreshed is None else refreshed

    def _finish_quietly(
        self,
        context: WorkspaceContext,
        turn_id: UUID,
        failure: ConversationTurnFailure | None,
    ) -> None:
        """Record the outcome without masking the run's own result or error.

        A turn that cannot be finished here (for example because its transaction never
        committed) stays absent or expires to INTERRUPTED through the stale bound.
        """

        try:
            self.finish_turn(context, turn_id, failure)
        except Exception as error:
            logger.warning(
                "conversation.turn_finish_failed",
                extra={"exception_type": type(error).__name__},
            )

    def finish_turn(
        self,
        context: WorkspaceContext,
        turn_id: UUID,
        failure: ConversationTurnFailure | None = None,
    ) -> ConversationTurn | None:
        """Record COMPLETED, or FAILED with a content-free reason, in its own transaction."""

        state = ConversationTurnState.COMPLETED if failure is None else ConversationTurnState.FAILED
        with self.unit_of_work_factory() as unit_of_work:
            return unit_of_work.conversations.finish_turn(
                context, turn_id, state=state, failure=failure, completed_at=self.clock()
            )

    def get(self, context: WorkspaceContext, conversation_id: UUID) -> ConversationDetail:
        """Return one scoped conversation with its ordered turns, stale runs as interrupted."""

        with self.unit_of_work_factory() as unit_of_work:
            conversation = unit_of_work.conversations.get(context, conversation_id)
            if conversation is None:
                raise ConversationNotFoundError("conversation not found")
            # Readers see the same interrupted state that admission and deletion apply.
            unit_of_work.conversations.expire_stale_turns(context, conversation_id, self.clock())
            turns = unit_of_work.conversations.list_turns(context, conversation_id)
        return ConversationDetail(conversation=conversation, turns=tuple(turns))

    def list_page(
        self,
        context: WorkspaceContext,
        *,
        limit: int,
        after: tuple[datetime, UUID] | None = None,
    ) -> Sequence[Conversation]:
        """Return one page of conversations by latest activity."""

        with self.unit_of_work_factory() as unit_of_work:
            return unit_of_work.conversations.list_page(context, limit=limit, after=after)

    def page(
        self,
        context: WorkspaceContext,
        *,
        page_size: int,
        after: tuple[datetime, UUID] | None = None,
    ) -> ConversationPage:
        """Return one page and a continuation only when another conversation follows."""

        items = tuple(self.list_page(context, limit=page_size + 1, after=after))
        if len(items) <= page_size:
            return ConversationPage(items=items, next_after=None)
        last = items[page_size - 1]
        return ConversationPage(
            items=items[:page_size], next_after=(last.last_activity_at, last.id)
        )

    def rename(self, context: WorkspaceContext, conversation_id: UUID, title: str) -> Conversation:
        """Store a user title; overlap with the first question is tracked for later purges."""

        with self.unit_of_work_factory() as unit_of_work:
            turns = self._turns(unit_of_work, context, conversation_id)
            first_question = None
            if turns and turns[0].ordinal == 0 and turns[0].research_request_id is not None:
                request = unit_of_work.research.get_request_by_id(
                    context, turns[0].research_request_id
                )
                first_question = None if request is None else request.question
            renamed = unit_of_work.conversations.rename(
                context, conversation_id, title, first_question
            )
        if renamed is None:
            raise ConversationNotFoundError("conversation not found")
        return renamed

    def delete(self, context: WorkspaceContext, conversation_id: UUID) -> None:
        """Permanently delete the conversation and only the research records it owns."""

        with self.unit_of_work_factory() as unit_of_work:
            deleted = unit_of_work.deletion.delete(context, conversation_id, self.clock())
        if not deleted:
            raise ConversationNotFoundError("conversation not found")

    @staticmethod
    def _turns(
        unit_of_work: ConversationUnitOfWork, context: WorkspaceContext, conversation_id: UUID
    ) -> tuple[ConversationTurn, ...]:
        if unit_of_work.conversations.get(context, conversation_id) is None:
            raise ConversationNotFoundError("conversation not found")
        return tuple(unit_of_work.conversations.list_turns(context, conversation_id))
