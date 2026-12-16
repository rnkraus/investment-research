"""Unit tests for conversation domain rules, retry semantics, and lifecycle services."""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from itertools import count
from unittest.mock import create_autospec
from uuid import UUID

import pytest
from psycopg.errors import UniqueViolation
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.research.contracts import ResearchRetrievalInput
from investment_research.modules.research.conversation_persistence import (
    ConversationRow,
    ConversationTurnRow,
)
from investment_research.modules.research.conversation_service import (
    ConversationSubmission,
    ManageConversationsService,
    submission_fingerprint,
)
from investment_research.modules.research.conversations import (
    CONVERSATION_TURN_LIMIT,
    CONVERSATION_TURN_STALE_AFTER,
    DERIVED_TITLE_MAX_LENGTH,
    Conversation,
    ConversationBusyError,
    ConversationNotFoundError,
    ConversationStaleHistoryError,
    ConversationSubmissionConflictError,
    ConversationTitleSource,
    ConversationTurn,
    ConversationTurnAdmission,
    ConversationTurnFailure,
    ConversationTurnLimitError,
    ConversationTurnState,
    derive_conversation_title,
    title_shares_question_content,
)
from investment_research.modules.research.domain import (
    ResearchOutputMode,
    ResearchRequest,
    TemporalMode,
)
from investment_research.modules.research.persistence import (
    ResearchRequestRow,
    SqlAlchemyResearchRepository,
)
from tests.research_fakes import NOW, QUESTION, WORKSPACE_ID, make_context

CONVERSATION_ID = UUID("20000000-0000-4000-8000-000000000001")
KEY = UUID("20000000-0000-4000-8000-000000000002")
OTHER_KEY = UUID("20000000-0000-4000-8000-000000000003")
REQUEST_ID = UUID("20000000-0000-4000-8000-000000000004")
FINGERPRINT = "a" * 64


def make_turn(
    ordinal: int = 0,
    *,
    state: ConversationTurnState = ConversationTurnState.COMPLETED,
    created_at: datetime = NOW,
    submission_key: UUID = KEY,
    fingerprint: str | None = FINGERPRINT,
    research_request_id: UUID | None = REQUEST_ID,
) -> ConversationTurn:
    terminal = state in {ConversationTurnState.COMPLETED, ConversationTurnState.FAILED}
    return ConversationTurn(
        id=UUID(int=1_000 + ordinal),
        workspace_id=WORKSPACE_ID,
        conversation_id=CONVERSATION_ID,
        ordinal=ordinal,
        mode=ResearchOutputMode.ANSWER,
        state=state,
        failure=ConversationTurnFailure.INTERNAL_ERROR
        if state is ConversationTurnState.FAILED
        else None,
        research_request_id=research_request_id,
        submission_key=submission_key,
        input_fingerprint=fingerprint,
        created_at=created_at,
        completed_at=created_at if terminal else None,
    )


def make_conversation() -> Conversation:
    return Conversation(
        id=CONVERSATION_ID,
        workspace_id=WORKSPACE_ID,
        title="Synthetic chat",
        title_source=ConversationTitleSource.DERIVED,
        created_at=NOW,
        last_activity_at=NOW,
    )


@dataclass
class FakeConversations:
    conversations: dict[UUID, Conversation] = field(default_factory=dict)
    turns: list[ConversationTurn] = field(default_factory=list)
    renamed_with: list[tuple[str, str | None]] = field(default_factory=list)

    def get(self, context: WorkspaceContext, conversation_id: UUID) -> Conversation | None:
        found = self.conversations.get(conversation_id)
        return found if found and found.workspace_id == context.workspace_id else None

    def list_page(
        self, context: WorkspaceContext, *, limit: int, after: tuple[datetime, UUID] | None = None
    ) -> Sequence[Conversation]:
        return tuple(self.conversations.values())[:limit]

    def latest_turn(
        self, context: WorkspaceContext, conversation_id: UUID
    ) -> ConversationTurn | None:
        return max(
            self.list_turns(context, conversation_id), key=lambda turn: turn.ordinal, default=None
        )

    def list_turns(
        self, context: WorkspaceContext, conversation_id: UUID
    ) -> Sequence[ConversationTurn]:
        return tuple(turn for turn in self.turns if turn.conversation_id == conversation_id)

    def find_turn_by_submission_key(
        self, context: WorkspaceContext, submission_key: UUID
    ) -> ConversationTurn | None:
        return next((turn for turn in self.turns if turn.submission_key == submission_key), None)

    def find_turn_by_request(
        self, context: WorkspaceContext, research_request_id: UUID
    ) -> ConversationTurn | None:
        return None

    def finish_turn(
        self,
        context: WorkspaceContext,
        turn_id: UUID,
        *,
        state: ConversationTurnState,
        failure: ConversationTurnFailure | None,
        completed_at: datetime,
    ) -> ConversationTurn | None:
        for index, turn in enumerate(self.turns):
            if turn.id == turn_id and turn.state.can_transition_to(state):
                self.turns[index] = turn.model_copy(
                    update={"state": state, "failure": failure, "completed_at": completed_at}
                )
                return self.turns[index]
        return None

    def expire_stale_turns(
        self, context: WorkspaceContext, conversation_id: UUID, now: datetime
    ) -> None:
        self.turns = [
            turn.model_copy(
                update={
                    "state": ConversationTurnState.FAILED,
                    "failure": ConversationTurnFailure.INTERRUPTED,
                    "completed_at": now,
                }
            )
            if turn.conversation_id == conversation_id
            and turn.state is ConversationTurnState.PENDING
            and not turn.is_running(now)
            else turn
            for turn in self.turns
        ]

    def rename(
        self,
        context: WorkspaceContext,
        conversation_id: UUID,
        title: str,
        first_question: str | None,
    ) -> Conversation | None:
        self.renamed_with.append((title, first_question))
        found = self.get(context, conversation_id)
        return None if found is None else found.model_copy(update={"title": title})


@dataclass
class FakeResearch:
    question: str = QUESTION

    def get_request_by_id(
        self, context: WorkspaceContext, research_request_id: UUID
    ) -> ResearchRequest | None:
        return ResearchRequest(
            id=research_request_id,
            workspace_id=context.workspace_id,
            question=self.question,
            temporal_mode=TemporalMode.CURRENT,
            created_at=NOW,
        )


@dataclass
class FakeDeletion:
    deleted: list[UUID] = field(default_factory=list)

    def delete(self, context: WorkspaceContext, conversation_id: UUID, now: datetime) -> bool:
        self.deleted.append(conversation_id)
        return conversation_id == CONVERSATION_ID


@dataclass
class FakeUnitOfWork:
    conversations: FakeConversations = field(default_factory=FakeConversations)
    research: FakeResearch = field(default_factory=FakeResearch)
    deletion: FakeDeletion = field(default_factory=FakeDeletion)


def make_service(
    unit_of_work: FakeUnitOfWork, *, now: datetime = NOW
) -> ManageConversationsService:
    identifiers = count(1)

    @contextmanager
    def factory() -> Iterator[FakeUnitOfWork]:
        yield unit_of_work

    return ManageConversationsService(
        unit_of_work_factory=factory,  # type: ignore[arg-type]
        identifier_factory=lambda: UUID(int=next(identifiers)),
        clock=lambda: now,
    )


def retrieval_input(question: str = QUESTION) -> ResearchRetrievalInput:
    return ResearchRetrievalInput(question=question)


def start(mode: ResearchOutputMode = ResearchOutputMode.ANSWER) -> ConversationSubmission:
    return ConversationSubmission(submission_key=KEY, mode=mode)


def continue_at(ordinal: int, key: UUID = OTHER_KEY) -> ConversationSubmission:
    return ConversationSubmission(
        submission_key=key,
        mode=ResearchOutputMode.ANSWER,
        conversation_id=CONVERSATION_ID,
        expected_ordinal=ordinal,
    )


def test_derived_title_is_single_line_and_bounded() -> None:
    assert derive_conversation_title("  Vertiv\n demand   in 2026? ") == "Vertiv demand in 2026?"
    long_title = derive_conversation_title("word " * 60)
    assert len(long_title) <= DERIVED_TITLE_MAX_LENGTH
    assert long_title.endswith("…")
    assert "\n" not in long_title


OVERLAP_QUESTION = "How did AMD's data center demand develop in Q3 FY2026?"


@pytest.mark.parametrize(
    "title",
    [
        "AMD Q3",
        "amd",
        "Q3 notes",
        "2026 review",
        "AMD\u2019s outlook",
        "\uff21\uff4d\uff44",  # full-width "Amd"
        "Data center",
        "fy2026",
    ],
)
def test_title_with_question_tickers_periods_or_words_counts_as_carried_over(title: str) -> None:
    assert title_shares_question_content(title, OVERLAP_QUESTION)


@pytest.mark.parametrize(
    "title",
    ["My research notes", "How did it go", "Semiconductor watchlist", "Q4 plan", "NVDA"],
)
def test_independent_manual_title_is_not_treated_as_question_content(title: str) -> None:
    assert not title_shares_question_content(title, OVERLAP_QUESTION)


def test_single_letter_ticker_counts_but_function_words_do_not() -> None:
    assert title_shares_question_content("F margins", "Did F raise guidance?")
    assert not title_shares_question_content("A plan", "Is a cut likely?")


def test_turn_states_allow_only_forward_transitions() -> None:
    pending = ConversationTurnState.PENDING
    assert pending.can_transition_to(ConversationTurnState.COMPLETED)
    assert pending.can_transition_to(ConversationTurnState.REMOVED)
    assert not ConversationTurnState.COMPLETED.can_transition_to(ConversationTurnState.FAILED)
    assert not ConversationTurnState.REMOVED.can_transition_to(ConversationTurnState.COMPLETED)


@pytest.mark.parametrize(
    ("update", "message"),
    [
        ({"research_request_id": None}, "only a removed turn has no research request"),
        ({"input_fingerprint": None}, "only a removed turn has no input fingerprint"),
        ({"completed_at": None}, "a terminal turn requires completed_at"),
        ({"failure": ConversationTurnFailure.INTERRUPTED}, "only a failed turn"),
        ({"ordinal": CONVERSATION_TURN_LIMIT}, "less than"),
    ],
)
def test_turn_rejects_inconsistent_snapshots(update: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ConversationTurn.model_validate(make_turn().model_dump() | update)


def test_removed_turn_is_content_free_placeholder() -> None:
    removed = make_turn(
        state=ConversationTurnState.REMOVED, fingerprint=None, research_request_id=None
    )
    assert removed.research_request_id is None
    assert removed.input_fingerprint is None


def test_running_turn_expires_after_the_stale_bound() -> None:
    pending = make_turn(state=ConversationTurnState.PENDING)
    assert pending.is_running(NOW + CONVERSATION_TURN_STALE_AFTER - timedelta(seconds=1))
    assert not pending.is_running(NOW + CONVERSATION_TURN_STALE_AFTER)
    assert not make_turn().is_running(NOW)


def test_admission_requires_title_exactly_for_the_first_turn() -> None:
    with pytest.raises(ValidationError, match="only the first turn starts"):
        ConversationTurnAdmission(
            turn_id=REQUEST_ID,
            conversation_id=CONVERSATION_ID,
            starts_conversation=True,
            title="Chat",
            ordinal=1,
            mode=ResearchOutputMode.ANSWER,
            submission_key=KEY,
            input_fingerprint=FINGERPRINT,
        )
    with pytest.raises(ValidationError, match="derived title is required"):
        ConversationTurnAdmission(
            turn_id=REQUEST_ID,
            conversation_id=CONVERSATION_ID,
            starts_conversation=False,
            title="Chat",
            ordinal=1,
            mode=ResearchOutputMode.ANSWER,
            submission_key=KEY,
            input_fingerprint=FINGERPRINT,
        )


def test_fingerprint_is_stable_and_covers_input_mode_and_position() -> None:
    base = submission_fingerprint(retrieval_input(), start())
    assert base == submission_fingerprint(retrieval_input(), start())
    assert len(base) == 64
    assert base != submission_fingerprint(retrieval_input("Another question?"), start())
    assert base != submission_fingerprint(retrieval_input(), start(ResearchOutputMode.SOURCES_ONLY))
    assert base != submission_fingerprint(retrieval_input(), continue_at(0, KEY))


def test_fingerprint_preserves_existing_filters_and_distinguishes_explicit_clear() -> None:
    submission = continue_at(1)
    explicit = replace(submission, context_fields=("company_id",))
    scoped = retrieval_input().model_copy(update={"company_id": UUID(int=1)})
    assert submission_fingerprint(scoped, submission) == submission_fingerprint(scoped, explicit)
    cleared = scoped.model_copy(update={"company_id": None})
    assert submission_fingerprint(cleared, submission) != submission_fingerprint(cleared, explicit)


def test_fingerprint_ignores_the_server_prepared_admission() -> None:
    admission = make_service(FakeUnitOfWork()).prepare_turn(
        make_context(), retrieval_input(), start()
    )
    assert isinstance(admission, ConversationTurnAdmission)
    with_turn = retrieval_input().model_copy(update={"conversation_turn": admission})
    assert submission_fingerprint(with_turn, start()) == admission.input_fingerprint


def test_first_submission_prepares_a_new_conversation_with_derived_title() -> None:
    admission = make_service(FakeUnitOfWork()).prepare_turn(
        make_context(), retrieval_input(), start()
    )

    assert isinstance(admission, ConversationTurnAdmission)
    assert admission.starts_conversation
    assert admission.ordinal == 0
    assert admission.title == QUESTION
    assert admission.turn_id != admission.conversation_id


def test_retry_with_same_key_and_input_returns_existing_turn_without_new_run() -> None:
    unit_of_work = FakeUnitOfWork()
    service = make_service(unit_of_work)
    fingerprint = submission_fingerprint(retrieval_input(), start())
    existing = make_turn(state=ConversationTurnState.PENDING, fingerprint=fingerprint)
    unit_of_work.conversations.turns.append(existing)

    assert service.prepare_turn(make_context(), retrieval_input(), start()) == existing


def test_same_key_with_changed_input_conflicts() -> None:
    unit_of_work = FakeUnitOfWork()
    unit_of_work.conversations.turns.append(
        make_turn(fingerprint=submission_fingerprint(retrieval_input(), start()))
    )

    with pytest.raises(ConversationSubmissionConflictError):
        make_service(unit_of_work).prepare_turn(
            make_context(), retrieval_input("Changed question?"), start()
        )


def test_retry_of_a_removed_turn_replays_the_placeholder_instead_of_rerunning() -> None:
    unit_of_work = FakeUnitOfWork()
    removed = make_turn(
        state=ConversationTurnState.REMOVED, fingerprint=None, research_request_id=None
    )
    unit_of_work.conversations.turns.append(removed)

    assert (
        make_service(unit_of_work).prepare_turn(make_context(), retrieval_input(), start())
        == removed
    )


def test_new_conversation_must_start_at_ordinal_zero() -> None:
    submission = ConversationSubmission(
        submission_key=KEY, mode=ResearchOutputMode.ANSWER, expected_ordinal=1
    )
    with pytest.raises(ConversationStaleHistoryError):
        make_service(FakeUnitOfWork()).prepare_turn(make_context(), retrieval_input(), submission)


def test_follow_up_requires_current_history_and_no_running_turn() -> None:
    unit_of_work = FakeUnitOfWork()
    unit_of_work.conversations.conversations[CONVERSATION_ID] = make_conversation()
    unit_of_work.conversations.turns.append(make_turn())
    service = make_service(unit_of_work)

    admission = service.prepare_turn(make_context(), retrieval_input(), continue_at(1))
    assert isinstance(admission, ConversationTurnAdmission)
    assert not admission.starts_conversation
    assert admission.title is None
    assert admission.ordinal == 1

    with pytest.raises(ConversationStaleHistoryError):
        service.prepare_turn(make_context(), retrieval_input(), continue_at(0))

    unit_of_work.conversations.turns.append(
        make_turn(1, state=ConversationTurnState.PENDING, submission_key=OTHER_KEY)
    )
    with pytest.raises(ConversationBusyError):
        service.prepare_turn(make_context(), retrieval_input(), continue_at(2, UUID(int=9)))


def test_stale_pending_turn_no_longer_blocks_a_follow_up() -> None:
    unit_of_work = FakeUnitOfWork()
    unit_of_work.conversations.conversations[CONVERSATION_ID] = make_conversation()
    unit_of_work.conversations.turns.append(make_turn(state=ConversationTurnState.PENDING))
    service = make_service(unit_of_work, now=NOW + CONVERSATION_TURN_STALE_AFTER)

    admission = service.prepare_turn(make_context(), retrieval_input(), continue_at(1))
    assert isinstance(admission, ConversationTurnAdmission)


def test_follow_up_respects_turn_limit() -> None:
    unit_of_work = FakeUnitOfWork()
    unit_of_work.conversations.conversations[CONVERSATION_ID] = make_conversation()
    unit_of_work.conversations.turns.extend(
        make_turn(ordinal, submission_key=UUID(int=10_000 + ordinal))
        for ordinal in range(CONVERSATION_TURN_LIMIT)
    )
    with pytest.raises(ConversationTurnLimitError):
        make_service(unit_of_work).prepare_turn(
            make_context(), retrieval_input(), continue_at(CONVERSATION_TURN_LIMIT)
        )


def test_unknown_or_foreign_conversation_is_not_found() -> None:
    unit_of_work = FakeUnitOfWork()
    foreign = make_conversation().model_copy(update={"workspace_id": UUID(int=77)})
    unit_of_work.conversations.conversations[CONVERSATION_ID] = foreign
    service = make_service(unit_of_work)

    with pytest.raises(ConversationNotFoundError):
        service.prepare_turn(make_context(), retrieval_input(), continue_at(0))
    with pytest.raises(ConversationNotFoundError):
        service.get(make_context(), CONVERSATION_ID)
    with pytest.raises(ConversationNotFoundError):
        service.rename(make_context(), CONVERSATION_ID, "Renamed")


def test_finish_turn_records_outcome_once() -> None:
    unit_of_work = FakeUnitOfWork()
    unit_of_work.conversations.turns.append(make_turn(state=ConversationTurnState.PENDING))
    service = make_service(unit_of_work)
    turn_id = unit_of_work.conversations.turns[0].id

    failed = service.finish_turn(make_context(), turn_id, ConversationTurnFailure.CONTEXT_LIMIT)
    assert failed is not None
    assert failed.state is ConversationTurnState.FAILED
    assert failed.failure is ConversationTurnFailure.CONTEXT_LIMIT
    assert service.finish_turn(make_context(), turn_id) is None


def test_rename_passes_first_question_for_content_tracking() -> None:
    unit_of_work = FakeUnitOfWork()
    unit_of_work.conversations.conversations[CONVERSATION_ID] = make_conversation()
    unit_of_work.conversations.turns.append(make_turn())

    renamed = make_service(unit_of_work).rename(make_context(), CONVERSATION_ID, "Deployments")

    assert renamed.title == "Deployments"
    assert unit_of_work.conversations.renamed_with == [("Deployments", QUESTION)]


def test_rename_after_first_turn_removal_has_no_question_to_compare() -> None:
    unit_of_work = FakeUnitOfWork()
    unit_of_work.conversations.conversations[CONVERSATION_ID] = make_conversation()
    unit_of_work.conversations.turns.append(
        make_turn(state=ConversationTurnState.REMOVED, fingerprint=None, research_request_id=None)
    )

    make_service(unit_of_work).rename(make_context(), CONVERSATION_ID, "Notes")

    assert unit_of_work.conversations.renamed_with == [("Notes", None)]


def test_delete_reports_unknown_conversation() -> None:
    unit_of_work = FakeUnitOfWork()
    service = make_service(unit_of_work)

    service.delete(make_context(), CONVERSATION_ID)
    with pytest.raises(ConversationNotFoundError):
        service.delete(make_context(), UUID(int=5))
    assert unit_of_work.deletion.deleted == [CONVERSATION_ID, UUID(int=5)]


class _Diagnostic:
    def __init__(self, constraint_name: str) -> None:
        self.constraint_name = constraint_name


class _UniqueViolation(UniqueViolation):
    def __init__(self, constraint_name: str) -> None:
        super().__init__("synthetic unique violation")
        self._synthetic_diag = _Diagnostic(constraint_name)

    @property
    def diag(self) -> _Diagnostic:  # type: ignore[override]
        return self._synthetic_diag


def make_request() -> ResearchRequest:
    return ResearchRequest(
        id=REQUEST_ID,
        workspace_id=WORKSPACE_ID,
        question=QUESTION,
        temporal_mode=TemporalMode.CURRENT,
        created_at=NOW,
    )


def start_admission() -> ConversationTurnAdmission:
    return ConversationTurnAdmission(
        turn_id=UUID(int=31),
        conversation_id=CONVERSATION_ID,
        starts_conversation=True,
        title="Synthetic chat",
        ordinal=0,
        mode=ResearchOutputMode.PROMPT_EXPORT,
        submission_key=KEY,
        input_fingerprint=FINGERPRINT,
    )


def test_legacy_request_is_staged_without_conversation_side_effects() -> None:
    session = create_autospec(Session, instance=True)

    SqlAlchemyResearchRepository(session).add_request(make_context(), make_request())

    session.begin_nested.assert_not_called()
    assert [type(call.args[0]) for call in session.add.call_args_list] == [ResearchRequestRow]


def test_first_turn_stages_request_before_conversation_and_turn_in_one_savepoint() -> None:
    session = create_autospec(Session, instance=True)

    SqlAlchemyResearchRepository(session).add_request(
        make_context(), make_request(), start_admission()
    )

    session.begin_nested.assert_called_once()
    staged = [call.args[0] for call in session.add.call_args_list]
    assert [type(row) for row in staged] == [
        ResearchRequestRow,
        ConversationRow,
        ConversationTurnRow,
    ]
    _, conversation, turn = staged
    assert conversation.title_source is ConversationTitleSource.DERIVED
    assert turn.research_request_id == REQUEST_ID
    assert turn.state is ConversationTurnState.PENDING
    assert turn.mode is ResearchOutputMode.PROMPT_EXPORT
    assert session.flush.call_count == 3


@pytest.mark.parametrize(
    ("constraint", "expected"),
    [
        ("uq_conversation_turns_workspace_id_submission_key", ConversationSubmissionConflictError),
        ("pk_conversations", ConversationSubmissionConflictError),
        (
            "uq_conversation_turns_workspace_id_conversation_id_ordinal",
            ConversationStaleHistoryError,
        ),
    ],
)
def test_known_admission_races_map_to_conversation_errors(
    constraint: str, expected: type[Exception]
) -> None:
    session = create_autospec(Session, instance=True)
    session.flush.side_effect = IntegrityError("INSERT", {}, _UniqueViolation(constraint))

    with pytest.raises(expected):
        SqlAlchemyResearchRepository(session).add_request(
            make_context(), make_request(), start_admission()
        )


def test_unrelated_integrity_errors_stay_visible() -> None:
    session = create_autospec(Session, instance=True)
    error = IntegrityError("INSERT", {}, _UniqueViolation("pk_research_requests"))
    session.flush.side_effect = error

    with pytest.raises(IntegrityError):
        SqlAlchemyResearchRepository(session).add_request(
            make_context(), make_request(), start_admission()
        )


def test_reading_a_conversation_records_expired_pending_turns_as_interrupted() -> None:
    unit_of_work = FakeUnitOfWork()
    unit_of_work.conversations.conversations[CONVERSATION_ID] = make_conversation()
    unit_of_work.conversations.turns.append(make_turn(state=ConversationTurnState.PENDING))

    fresh = make_service(unit_of_work).get(make_context(), CONVERSATION_ID)
    assert fresh.turns[0].state is ConversationTurnState.PENDING

    late = make_service(unit_of_work, now=NOW + CONVERSATION_TURN_STALE_AFTER).get(
        make_context(), CONVERSATION_ID
    )
    (turn,) = late.turns
    assert turn.state is ConversationTurnState.FAILED
    assert turn.failure is ConversationTurnFailure.INTERRUPTED
