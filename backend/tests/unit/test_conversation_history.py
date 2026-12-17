"""Unit tests for provider-free history reads and the worker-thread turn runner."""

from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from uuid import UUID

import pytest

from investment_research.modules.evidence.domain import EvidenceRelationship
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.domain import (
    ProviderOperationKind,
    ResearchModelUse,
    ResearchUsageReport,
    ResearchUsageSummary,
)
from investment_research.modules.research.citable_unit_contracts import CitableUnitLimitError
from investment_research.modules.research.contracts import ResearchRetrievalInput
from investment_research.modules.research.conversation_history import (
    ConversationTurnOutcome,
    ReadConversationHistoryService,
    RestoredContextGap,
    UsageAvailability,
)
from investment_research.modules.research.conversation_records import (
    ConversationCitationRecord,
    ConversationStatementRecord,
    ResearchTurnRecord,
)
from investment_research.modules.research.conversation_service import (
    ConversationSubmission,
    submission_fingerprint,
)
from investment_research.modules.research.conversations import (
    CONVERSATION_TURN_STALE_AFTER,
    ConversationNotFoundError,
    ConversationStaleHistoryError,
    ConversationSubmissionConflictError,
    ConversationTurn,
    ConversationTurnAdmission,
    ConversationTurnFailure,
    ConversationTurnState,
)
from investment_research.modules.research.domain import (
    Answer,
    AnswerState,
    CoverageStatus,
    ResearchOutputMode,
    ResearchRequest,
    TemporalMode,
)
from investment_research.modules.research.errors import (
    ResearchProviderUnavailableError,
    ResearchSourceIneligibleError,
)
from investment_research.modules.search.domain import FocusVersion, RetrievalFilters
from tests.research_fakes import NOW, QUESTION, WORKSPACE_ID, make_context
from tests.unit.test_conversations import (
    CONVERSATION_ID,
    FINGERPRINT,
    KEY,
    REQUEST_ID,
    FakeConversations,
    FakeDeletion,
    FakeResearch,
    make_conversation,
    make_service,
    make_turn,
)

DOCUMENT_ID = UUID("30000000-0000-4000-8000-000000000001")
OTHER_DOCUMENT_ID = UUID("30000000-0000-4000-8000-000000000002")
VERSION_ID = UUID("30000000-0000-4000-8000-000000000003")
COMPANY_ID = UUID("30000000-0000-4000-8000-000000000004")
SPAN_ID = UUID("30000000-0000-4000-8000-000000000005")
STATEMENT_ID = UUID("30000000-0000-4000-8000-000000000006")
ANSWER_ID = UUID("30000000-0000-4000-8000-000000000007")
RUN_ID = UUID("30000000-0000-4000-8000-000000000008")
SUMMARY = ResearchUsageSummary(
    generation_model="synthetic-model",
    input_tokens=10,
    output_tokens=5,
    estimated_cost_micro_usd=3,
    conservative_cost_micro_usd=0,
    unknown_usage_attempts=0,
)
MODELS = (
    ResearchModelUse(
        operation=ProviderOperationKind.ANSWER_GENERATION,
        provider="openai",
        model="synthetic-model",
    ),
)


def make_answer(state: AnswerState = AnswerState.STREAMED) -> Answer:
    coverage = {
        AnswerState.STREAMED: CoverageStatus.COMPLETE,
        AnswerState.INSUFFICIENT: CoverageStatus.INSUFFICIENT,
    }.get(state)
    text = {
        AnswerState.STREAMED: "Synthetic statement.",
        AnswerState.INSUFFICIENT: "The archive does not contain enough evidence.",
    }.get(state)
    return Answer(
        id=ANSWER_ID,
        workspace_id=WORKSPACE_ID,
        research_request_id=REQUEST_ID,
        retrieval_run_id=RUN_ID,
        version_number=1,
        state=state,
        coverage_status=coverage,
        generator_version="deterministic-fixture-v1",
        generation_config_version="synthetic-generation-v1",
        prompt_version="synthetic-prompt-v1",
        rendered_text=text,
        created_at=NOW,
        completed_at=NOW,
    )


def make_record(
    *,
    answer: Answer | None = None,
    filters: RetrievalFilters | None = None,
    cited: frozenset[UUID] = frozenset({DOCUMENT_ID}),
) -> ResearchTurnRecord:
    return ResearchTurnRecord(
        request=ResearchRequest(
            id=REQUEST_ID,
            workspace_id=WORKSPACE_ID,
            question=QUESTION,
            document_ids=(DOCUMENT_ID, OTHER_DOCUMENT_ID),
            temporal_mode=TemporalMode.CURRENT,
            created_at=NOW,
        ),
        filters=filters
        if filters is not None
        else RetrievalFilters(
            document_ids=(DOCUMENT_ID, OTHER_DOCUMENT_ID),
            focus_versions=(FocusVersion(document_id=DOCUMENT_ID, document_version_id=VERSION_ID),),
            company_id=COMPANY_ID,
        ),
        answer=answer if answer is not None else make_answer(),
        statements=(
            ConversationStatementRecord(
                statement_id=STATEMENT_ID,
                ordinal=0,
                text="Synthetic statement.",
                citations=(
                    ConversationCitationRecord(
                        evidence_span_id=SPAN_ID,
                        relationship=EvidenceRelationship.SUPPORTS,
                        display_order=0,
                    ),
                ),
            ),
        ),
        cited_document_ids=cited,
    )


@dataclass
class FakeHistory:
    records: dict[UUID, ResearchTurnRecord] = field(default_factory=dict)
    active: frozenset[UUID] = frozenset({DOCUMENT_ID, OTHER_DOCUMENT_ID})
    reads: list[tuple[UUID, ...]] = field(default_factory=list)

    def read_turns(
        self, context: WorkspaceContext, research_request_ids: Sequence[UUID]
    ) -> Mapping[UUID, ResearchTurnRecord]:
        self.reads.append(tuple(research_request_ids))
        return {key: value for key, value in self.records.items() if key in research_request_ids}

    def active_document_ids(
        self, context: WorkspaceContext, document_ids: Collection[UUID]
    ) -> frozenset[UUID]:
        return frozenset(document_ids) & self.active


@dataclass
class FakeUsage:
    report_value: ResearchUsageReport = field(
        default_factory=lambda: ResearchUsageReport(summary=SUMMARY, models=MODELS)
    )
    error: Exception | None = None
    calls: list[tuple[UUID, ...]] = field(default_factory=list)

    def reports(
        self,
        context: WorkspaceContext,
        research_request_ids: Collection[UUID],
        *,
        submission_keys: Mapping[UUID, UUID] | None = None,
    ) -> Mapping[UUID, ResearchUsageReport]:
        assert submission_keys is not None and set(submission_keys) == set(research_request_ids)
        self.calls.append(tuple(research_request_ids))
        if self.error is not None:
            raise self.error
        return {request_id: self.report_value for request_id in research_request_ids}


@dataclass
class HistoryUnitOfWork:
    conversations: FakeConversations = field(default_factory=FakeConversations)
    research: FakeResearch = field(default_factory=FakeResearch)
    deletion: FakeDeletion = field(default_factory=FakeDeletion)
    history: FakeHistory = field(default_factory=FakeHistory)


def make_history_service(
    unit_of_work: HistoryUnitOfWork,
    *,
    usage: FakeUsage | None = None,
    now: object = NOW,
) -> ReadConversationHistoryService:
    @contextmanager
    def factory() -> Iterator[HistoryUnitOfWork]:
        yield unit_of_work

    return ReadConversationHistoryService(
        unit_of_work_factory=factory,  # type: ignore[arg-type]
        usage_reader=usage,
        clock=lambda: now,  # type: ignore[arg-type,return-value]
    )


def history_with(
    turn: ConversationTurn, record: ResearchTurnRecord | None = None
) -> HistoryUnitOfWork:
    unit_of_work = HistoryUnitOfWork()
    unit_of_work.conversations.conversations[CONVERSATION_ID] = make_conversation()
    unit_of_work.conversations.turns.append(turn)
    if record is not None:
        unit_of_work.history.records[record.request.id] = record
    return unit_of_work


def test_answered_turn_restores_statements_citation_references_context_and_usage() -> None:
    unit_of_work = history_with(make_turn(), make_record())
    usage = FakeUsage()

    history = make_history_service(unit_of_work, usage=usage).read(make_context(), CONVERSATION_ID)

    view = history.turns[0]
    assert view.outcome is ConversationTurnOutcome.ANSWERED
    assert view.question == QUESTION
    assert view.answer is not None
    assert view.answer.coverage is CoverageStatus.COMPLETE
    assert view.answer.statements[0].citations[0].evidence_span_id == SPAN_ID
    assert view.context is not None
    assert view.context.document_ids == (DOCUMENT_ID, OTHER_DOCUMENT_ID)
    assert view.context.focus_document_ids == (DOCUMENT_ID,)
    assert view.context.company_id == COMPANY_ID
    assert view.context.gaps == ()
    assert view.usage_availability is UsageAvailability.RECORDED
    assert view.usage == ResearchUsageReport(summary=SUMMARY, models=MODELS)
    assert usage.calls == [(REQUEST_ID,)]
    assert unit_of_work.history.reads == [(REQUEST_ID,)]


def test_statements_citing_an_inactive_document_are_hidden_and_scope_is_flagged() -> None:
    unit_of_work = history_with(make_turn(), make_record())
    unit_of_work.history.active = frozenset({OTHER_DOCUMENT_ID})

    view = make_history_service(unit_of_work).read(make_context(), CONVERSATION_ID).turns[0]

    assert view.outcome is ConversationTurnOutcome.ANSWER_UNAVAILABLE
    assert view.answer is None
    assert view.context is not None
    assert view.context.document_ids == (OTHER_DOCUMENT_ID,)
    assert view.context.focus_document_ids == ()
    assert view.context.gaps == (RestoredContextGap.DOCUMENTS_UNAVAILABLE,)


@pytest.mark.parametrize(
    ("state", "outcome", "statement_count"),
    [
        (AnswerState.INSUFFICIENT, ConversationTurnOutcome.INSUFFICIENT, 0),
        (AnswerState.REJECTED, ConversationTurnOutcome.REJECTED, 0),
    ],
)
def test_insufficient_and_rejected_answers_keep_their_validation_without_statements(
    state: AnswerState, outcome: ConversationTurnOutcome, statement_count: int
) -> None:
    unit_of_work = history_with(make_turn(), make_record(answer=make_answer(state)))

    view = make_history_service(unit_of_work).read(make_context(), CONVERSATION_ID).turns[0]

    assert view.outcome is outcome
    assert view.answer is not None
    assert view.answer.state is state
    assert len(view.answer.statements) == statement_count
    assert (view.answer.insufficient_message is not None) is (state is AnswerState.INSUFFICIENT)


@pytest.mark.parametrize(
    "mode", [ResearchOutputMode.PROMPT_EXPORT, ResearchOutputMode.SOURCES_ONLY]
)
def test_prompt_export_and_sources_only_are_marked_not_retained(mode: ResearchOutputMode) -> None:
    turn = make_turn().model_copy(update={"mode": mode})
    unit_of_work = history_with(turn, make_record())

    view = make_history_service(unit_of_work).read(make_context(), CONVERSATION_ID).turns[0]

    assert view.outcome is ConversationTurnOutcome.OUTPUT_NOT_RETAINED
    assert view.answer is None
    assert view.question == QUESTION
    assert view.context is not None


def test_removed_turn_is_a_content_free_placeholder_and_reads_no_records() -> None:
    turn = make_turn(
        state=ConversationTurnState.REMOVED, fingerprint=None, research_request_id=None
    )
    unit_of_work = history_with(turn)
    usage = FakeUsage()

    view = make_history_service(unit_of_work, usage=usage).read(make_context(), CONVERSATION_ID)

    placeholder = view.turns[0]
    assert placeholder.outcome is ConversationTurnOutcome.REMOVED
    assert (placeholder.question, placeholder.answer, placeholder.context) == (None, None, None)
    assert placeholder.usage_availability is None
    assert usage.calls == []
    assert unit_of_work.history.reads == [()]


def test_running_failed_and_expired_turns_report_their_state_without_answers() -> None:
    running = make_turn(0, state=ConversationTurnState.PENDING)
    unit_of_work = history_with(running, make_record())

    fresh = make_history_service(unit_of_work).read(make_context(), CONVERSATION_ID)
    assert fresh.turns[0].outcome is ConversationTurnOutcome.RUNNING

    later = NOW + CONVERSATION_TURN_STALE_AFTER + CONVERSATION_TURN_STALE_AFTER
    expired = make_history_service(unit_of_work, now=later).read(make_context(), CONVERSATION_ID)
    assert expired.turns[0].outcome is ConversationTurnOutcome.INTERRUPTED
    assert expired.turns[0].answer is None

    failed = history_with(make_turn(state=ConversationTurnState.FAILED), make_record())
    view = make_history_service(failed).read(make_context(), CONVERSATION_ID).turns[0]
    assert view.outcome is ConversationTurnOutcome.FAILED
    assert view.answer is None


def test_missing_retrieval_record_marks_the_context_as_not_restorable() -> None:
    record = make_record()
    record = ResearchTurnRecord(
        request=record.request,
        filters=None,
        answer=record.answer,
        statements=record.statements,
        cited_document_ids=record.cited_document_ids,
    )
    unit_of_work = history_with(make_turn(), record)

    view = make_history_service(unit_of_work).read(make_context(), CONVERSATION_ID).turns[0]

    assert view.context is not None
    assert view.context.gaps == (RestoredContextGap.RETRIEVAL_NOT_RECORDED,)
    assert view.context.company_id is None


def test_usage_is_unknown_on_failure_or_without_reader_and_never_zero() -> None:
    unit_of_work = history_with(make_turn(), make_record())

    broken = FakeUsage(error=RuntimeError("ledger unavailable"))
    view = make_history_service(unit_of_work, usage=broken).read(make_context(), CONVERSATION_ID)
    assert view.turns[0].usage_availability is UsageAvailability.UNAVAILABLE
    assert view.turns[0].usage is None

    view = make_history_service(unit_of_work).read(make_context(), CONVERSATION_ID)
    assert view.turns[0].usage_availability is UsageAvailability.UNAVAILABLE

    empty = FakeUsage(report_value=ResearchUsageReport(summary=None, models=()))
    view = make_history_service(unit_of_work, usage=empty).read(make_context(), CONVERSATION_ID)
    assert view.turns[0].usage_availability is UsageAvailability.NONE_RECORDED


def test_unknown_or_foreign_conversation_reads_nothing() -> None:
    unit_of_work = history_with(make_turn(), make_record())
    foreign = WorkspaceContext(user_id=make_context().user_id, workspace_id=UUID(int=99))

    with pytest.raises(ConversationNotFoundError):
        make_history_service(unit_of_work).read(foreign, CONVERSATION_ID)
    assert unit_of_work.history.reads == []


ADMITTED_TURN_ID = UUID(int=500)


def make_admission(turn_id: UUID = ADMITTED_TURN_ID) -> ConversationTurnAdmission:
    return ConversationTurnAdmission(
        turn_id=turn_id,
        conversation_id=CONVERSATION_ID,
        starts_conversation=False,
        ordinal=1,
        mode=ResearchOutputMode.ANSWER,
        submission_key=KEY,
        input_fingerprint=FINGERPRINT,
    )


def staged(unit_of_work: HistoryUnitOfWork, admission: ConversationTurnAdmission) -> None:
    unit_of_work.conversations.turns.append(
        make_turn(1, state=ConversationTurnState.PENDING).model_copy(
            update={"id": admission.turn_id}
        )
    )


def test_run_turn_completes_the_turn_after_successful_research() -> None:
    unit_of_work = HistoryUnitOfWork()
    admission = make_admission()
    service = make_service(unit_of_work)  # type: ignore[arg-type]

    def research() -> str:
        staged(unit_of_work, admission)
        return "result"

    assert service.run_turn(make_context(), admission, research) == "result"
    assert unit_of_work.conversations.turns[0].state is ConversationTurnState.COMPLETED


@pytest.mark.parametrize(
    ("error", "failure"),
    [
        (
            ResearchProviderUnavailableError(REQUEST_ID, retriable=True),
            ConversationTurnFailure.PROVIDER_UNAVAILABLE,
        ),
        (CitableUnitLimitError("too large"), ConversationTurnFailure.CONTEXT_LIMIT),
        (ResearchSourceIneligibleError("changed"), ConversationTurnFailure.SOURCE_CONFLICT),
        (RuntimeError("unexpected"), ConversationTurnFailure.INTERNAL_ERROR),
        (KeyboardInterrupt(), ConversationTurnFailure.INTERRUPTED),
    ],
)
def test_run_turn_records_a_content_free_failure_and_reraises(
    error: BaseException, failure: ConversationTurnFailure
) -> None:
    unit_of_work = HistoryUnitOfWork()
    admission = make_admission()
    service = make_service(unit_of_work)  # type: ignore[arg-type]

    def research() -> None:
        staged(unit_of_work, admission)
        raise error

    with pytest.raises(type(error)):
        service.run_turn(make_context(), admission, research)
    turn = unit_of_work.conversations.turns[0]
    assert (turn.state, turn.failure) == (ConversationTurnState.FAILED, failure)


def test_run_turn_does_not_mask_a_result_when_finishing_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unit_of_work = HistoryUnitOfWork()

    def broken_finish(*_: object, **__: object) -> None:
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(unit_of_work.conversations, "finish_turn", broken_finish)
    service = make_service(unit_of_work)  # type: ignore[arg-type]

    assert service.run_turn(make_context(), make_admission(), lambda: "result") == "result"


def test_run_turn_replays_a_concurrent_duplicate_instead_of_failing() -> None:
    unit_of_work = HistoryUnitOfWork()
    winner = make_turn(1, state=ConversationTurnState.PENDING).model_copy(
        update={"id": UUID(int=600)}
    )
    service = make_service(unit_of_work)  # type: ignore[arg-type]

    def lose_admission_race() -> None:
        unit_of_work.conversations.turns.append(winner)
        raise ConversationStaleHistoryError("conversation history changed")

    assert service.run_turn(make_context(), make_admission(), lose_admission_race) == winner


def test_run_turn_reraises_an_admission_race_for_different_input() -> None:
    unit_of_work = HistoryUnitOfWork()
    other = make_turn(1, fingerprint="b" * 64).model_copy(update={"id": UUID(int=600)})
    service = make_service(unit_of_work)  # type: ignore[arg-type]

    def lose_admission_race() -> None:
        unit_of_work.conversations.turns.append(other)
        raise ConversationSubmissionConflictError("submission key reused")

    with pytest.raises(ConversationSubmissionConflictError):
        service.run_turn(make_context(), make_admission(), lose_admission_race)

    def lose_without_turn() -> None:
        raise ConversationStaleHistoryError("conversation history changed")

    empty = HistoryUnitOfWork()
    with pytest.raises(ConversationStaleHistoryError):
        make_service(empty).run_turn(  # type: ignore[arg-type]
            make_context(), make_admission(), lose_without_turn
        )


CONFLICT_ONLY = ConversationCitationRecord(
    evidence_span_id=UUID(int=802),
    relationship=EvidenceRelationship.CONFLICTS,
    display_order=0,
)


@pytest.mark.parametrize("citations", [(), (CONFLICT_ONLY,)])
def test_validated_answer_with_a_statement_lacking_supporting_evidence_is_withheld(
    citations: tuple[ConversationCitationRecord, ...],
) -> None:
    record = make_record()
    uncited = ConversationStatementRecord(
        statement_id=UUID(int=801),
        ordinal=1,
        text="Uncited synthetic statement.",
        citations=citations,
    )
    unit_of_work = history_with(
        make_turn(), replace(record, statements=(*record.statements, uncited))
    )

    view = make_history_service(unit_of_work).read(make_context(), CONVERSATION_ID).turns[0]

    assert view.outcome is ConversationTurnOutcome.ANSWER_UNAVAILABLE
    assert view.answer is None
    assert view.question == QUESTION
    assert view.context is not None


def test_validated_answer_without_any_stored_statement_is_withheld() -> None:
    unit_of_work = history_with(make_turn(), replace(make_record(), statements=()))

    view = make_history_service(unit_of_work).read(make_context(), CONVERSATION_ID).turns[0]

    assert view.outcome is ConversationTurnOutcome.ANSWER_UNAVAILABLE
    assert view.answer is None


def test_usage_of_all_turns_is_read_in_one_batch() -> None:
    unit_of_work = HistoryUnitOfWork()
    unit_of_work.conversations.conversations[CONVERSATION_ID] = make_conversation()
    request_ids = tuple(UUID(int=900 + ordinal) for ordinal in range(3))
    for ordinal, request_id in enumerate(request_ids):
        unit_of_work.conversations.turns.append(
            make_turn(
                ordinal, submission_key=UUID(int=950 + ordinal), research_request_id=request_id
            )
        )
        record = make_record()
        unit_of_work.history.records[request_id] = replace(
            record, request=record.request.model_copy(update={"id": request_id})
        )
    usage = FakeUsage()

    history = make_history_service(unit_of_work, usage=usage).read(make_context(), CONVERSATION_ID)

    assert usage.calls == [request_ids]
    assert [view.usage_availability for view in history.turns] == [UsageAvailability.RECORDED] * 3


def replayable_turn(*, created_at: datetime) -> tuple[ConversationTurn, ConversationSubmission]:
    submission = ConversationSubmission(submission_key=KEY, mode=ResearchOutputMode.ANSWER)
    fingerprint = submission_fingerprint(ResearchRetrievalInput(question=QUESTION), submission)
    turn = make_turn(0, state=ConversationTurnState.PENDING, created_at=created_at)
    return turn.model_copy(update={"input_fingerprint": fingerprint}), submission


def test_retry_of_an_expired_turn_replays_it_as_interrupted_like_every_read() -> None:
    turn, submission = replayable_turn(created_at=NOW)
    unit_of_work = history_with(turn, make_record())
    later = NOW + CONVERSATION_TURN_STALE_AFTER * 2
    service = make_service(unit_of_work, now=later)  # type: ignore[arg-type]

    replayed = service.prepare_turn(
        make_context(), ResearchRetrievalInput(question=QUESTION), submission
    )

    assert isinstance(replayed, ConversationTurn)
    assert (replayed.state, replayed.failure) == (
        ConversationTurnState.FAILED,
        ConversationTurnFailure.INTERRUPTED,
    )
    assert service.get(make_context(), CONVERSATION_ID).turns == (replayed,)
    history = make_history_service(unit_of_work, now=later).read(make_context(), CONVERSATION_ID)
    assert history.turns[0].turn == replayed
    assert history.turns[0].outcome is ConversationTurnOutcome.INTERRUPTED


def test_retry_of_a_running_turn_still_replays_it_as_running() -> None:
    turn, submission = replayable_turn(created_at=NOW)
    unit_of_work = history_with(turn, make_record())
    service = make_service(unit_of_work, now=NOW + timedelta(minutes=1))  # type: ignore[arg-type]

    replayed = service.prepare_turn(
        make_context(), ResearchRetrievalInput(question=QUESTION), submission
    )

    assert isinstance(replayed, ConversationTurn)
    assert replayed.state is ConversationTurnState.PENDING


def test_race_replay_of_an_expired_winner_reports_it_as_interrupted() -> None:
    unit_of_work = HistoryUnitOfWork()
    winner = make_turn(1, state=ConversationTurnState.PENDING).model_copy(
        update={"id": UUID(int=600)}
    )
    later = NOW + CONVERSATION_TURN_STALE_AFTER * 2
    service = make_service(unit_of_work, now=later)  # type: ignore[arg-type]

    def lose_admission_race() -> None:
        unit_of_work.conversations.turns.append(winner)
        raise ConversationStaleHistoryError("conversation history changed")

    replayed = service.run_turn(make_context(), make_admission(), lose_admission_race)

    assert isinstance(replayed, ConversationTurn)
    assert (replayed.id, replayed.state, replayed.failure) == (
        winner.id,
        ConversationTurnState.FAILED,
        ConversationTurnFailure.INTERRUPTED,
    )
