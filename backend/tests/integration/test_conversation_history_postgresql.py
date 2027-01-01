"""PostgreSQL tests for reading stored conversation history without provider calls."""

from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine

from investment_research.infrastructure.database.document_deletion import (
    create_document_deletion_unit_of_work_factory,
)
from investment_research.infrastructure.database.research_timing import PostgresResearchTimings
from investment_research.infrastructure.database.session import (
    create_session_factory,
    transactional_session,
)
from investment_research.infrastructure.database.unit_of_work import (
    create_conversation_unit_of_work_factory,
    create_provider_operation_unit_of_work_factory,
)
from investment_research.infrastructure.object_storage.local import LocalObjectStorage
from investment_research.modules.documents.deletion import (
    PurgeDocumentService,
    RequestDocumentDeletionService,
)
from investment_research.modules.documents.deletion_contracts import DeleteDocumentsCommand
from investment_research.modules.evidence.domain import EvidenceRelationship, StatementEvidence
from investment_research.modules.evidence.persistence import SqlAlchemyEvidenceRepository
from investment_research.modules.operations.application import ReadResearchUsageService
from investment_research.modules.operations.domain import (
    ProviderOperation,
    ProviderOperationKind,
    ProviderOperationState,
)
from investment_research.modules.operations.persistence import (
    SqlAlchemyProviderOperationRepository,
)
from investment_research.modules.research.conversation_history import (
    ConversationTurnOutcome,
    ReadConversationHistoryService,
    RestoredContextGap,
    UsageAvailability,
)
from investment_research.modules.research.conversation_records import SupportWarning, WarningRange
from investment_research.modules.research.conversations import ConversationNotFoundError
from investment_research.modules.research.domain import (
    AnswerState,
    ResearchOutputMode,
    ResearchRequest,
)
from investment_research.modules.research.persistence import SqlAlchemyResearchRepository
from tests.integration.factories import (
    FIXTURE_TIME,
    AnswerResultFixture,
    ResearchSource,
    make_answer_result,
    make_retrieval_result,
    persist_answer_result,
    persist_retrieval_result,
)
from tests.integration.test_conversations_postgresql import (
    LATER,
    admission,
    admit,
    finish,
    make_request,
    seeded,
)
from tests.integration.test_evidence_postgresql import make_span


def reader(engine: Engine) -> ReadConversationHistoryService:
    factory = create_session_factory(engine)
    return ReadConversationHistoryService(
        create_conversation_unit_of_work_factory(factory),
        usage_reader=ReadResearchUsageService(
            create_provider_operation_unit_of_work_factory(factory),
            windows=PostgresResearchTimings(factory),
        ),
        clock=lambda: LATER,
    )


def persist_cited_answer(
    engine: Engine,
    source: ResearchSource,
    request: ResearchRequest,
    *,
    uncited: frozenset[int] = frozenset(),
) -> tuple[AnswerResultFixture, UUID]:
    """Store a validated answer whose statements cite exact spans, except ``uncited`` ordinals."""

    owned = replace(source, request=request)
    retrieval = make_retrieval_result(owned)
    persist_retrieval_result(engine, owned, retrieval)
    answer = make_answer_result(owned, retrieval)
    persist_answer_result(engine, owned, answer)
    span_ids: list[UUID] = []
    with transactional_session(create_session_factory(engine)) as session:
        repository = SqlAlchemyEvidenceRepository(session)
        for statement in answer.statements:
            if statement.ordinal in uncited:
                continue
            span = make_span(source, block_index=statement.ordinal)
            span_ids.append(span.id)
            repository.add_span(source.context, span)
            session.flush()
            repository.add_statement_evidence(
                source.context,
                statement.id,
                (
                    StatementEvidence(
                        id=uuid4(),
                        workspace_id=source.context.workspace_id,
                        answer_statement_id=statement.id,
                        evidence_span_id=span.id,
                        relationship=EvidenceRelationship.SUPPORTS,
                        display_order=0,
                        created_at=FIXTURE_TIME,
                    ),
                ),
            )
    return answer, span_ids[0]


def record_ledger_attempt(
    engine: Engine,
    source: ResearchSource,
    request_id: UUID,
    *,
    owned: bool = True,
    operation: ProviderOperationKind = ProviderOperationKind.ANSWER_GENERATION,
) -> None:
    with transactional_session(create_session_factory(engine)) as session:
        SqlAlchemyProviderOperationRepository(session).add(
            source.context,
            ProviderOperation(
                id=uuid4(),
                workspace_id=source.context.workspace_id,
                correlation_id=request_id,
                research_request_id=request_id if owned else None,
                owner_deleted=not owned,
                operation=operation,
                provider="openai",
                model="synthetic-model",
                configuration_version="conversation-history-v1",
                state=ProviderOperationState.STARTED,
                reserved_cost_micro_usd=100,
                started_at=FIXTURE_TIME,
                trace_id=uuid4().hex,
            ),
        )


def test_saved_answer_timing_is_workspace_scoped(integration_database_engine: Engine) -> None:
    engine = integration_database_engine
    source = seeded(engine, "Timed history")
    foreign = seeded(engine, "Other history")
    turn = admission(uuid4(), 0)
    request = admit(engine, source, turn, make_request(source, on_document=True))
    persist_cited_answer(engine, source, request)
    with transactional_session(create_session_factory(engine)) as session:
        repository = SqlAlchemyProviderOperationRepository(session)
        operation = ProviderOperation(
            id=uuid4(),
            workspace_id=source.context.workspace_id,
            correlation_id=request.id,
            research_request_id=request.id,
            operation=ProviderOperationKind.ANSWER_GENERATION,
            provider="openai",
            model="synthetic",
            configuration_version="test-v1",
            state=ProviderOperationState.STARTED,
            reserved_cost_micro_usd=1,
            started_at=FIXTURE_TIME + timedelta(seconds=6),
            trace_id=uuid4().hex,
        )
        repository.add(source.context, operation)
        completed = operation.model_copy(
            update={
                "state": ProviderOperationState.SUCCEEDED,
                "actual_cost_micro_usd": 1,
                "input_units": 1,
                "output_units": 2,
                "completed_at": FIXTURE_TIME + timedelta(seconds=7),
                "duration_ms": 950,
            }
        )
        assert repository.finalize(source.context, completed)
    finish(engine, source, turn.turn_id, FIXTURE_TIME)
    history = reader(engine).read(source.context, turn.conversation_id)
    usage = history.turns[0].usage
    assert usage and usage.summary and usage.summary.timing
    timing = usage.summary.timing
    assert timing.total_ms == 3000
    assert timing.stages_ms == {"RETRIEVAL": 1000, "ANSWER_GENERATION": 950, "OTHER": 1050}
    windows = PostgresResearchTimings(create_session_factory(engine))
    assert windows(foreign.context, (request.id,)) == {}


def test_history_reads_answers_citations_filters_and_ledger_in_workspace_scope(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    source = seeded(engine, "Conversation history")
    foreign = seeded(engine, "Foreign history")
    conversation_id = uuid4()
    first = admission(conversation_id, 0)
    request = admit(engine, source, first, make_request(source, on_document=True))
    answer, span_id = persist_cited_answer(engine, source, request)
    record_ledger_attempt(engine, source, request.id)
    finish(engine, source, first.turn_id, FIXTURE_TIME)
    export = admission(conversation_id, 1, mode=ResearchOutputMode.PROMPT_EXPORT)
    export_request = admit(engine, source, export, make_request(source, at=FIXTURE_TIME))
    record_ledger_attempt(
        engine, source, export_request.id, operation=ProviderOperationKind.QUERY_EMBEDDING
    )
    finish(engine, source, export.turn_id, FIXTURE_TIME)
    # Another workspace reusing the identifier as correlation must never leak into the batch.
    record_ledger_attempt(engine, foreign, request.id, owned=False)

    history = reader(engine).read(source.context, conversation_id)

    answered, exported = history.turns
    assert answered.outcome is ConversationTurnOutcome.ANSWERED
    assert answered.question == request.question
    assert answered.answer is not None
    assert len(answered.answer.statements) == len(answer.statements)
    citation = answered.answer.statements[0].citations[0]
    assert (citation.evidence_span_id, citation.relationship) == (
        span_id,
        EvidenceRelationship.SUPPORTS,
    )
    assert all(statement.citations for statement in answered.answer.statements)
    assert answered.context is not None
    assert answered.context.document_ids == (source.document.id,)
    assert answered.context.gaps == ()
    assert answered.usage_availability is UsageAvailability.RECORDED
    assert answered.usage is not None
    assert [use.model for use in answered.usage.models] == ["synthetic-model"]
    assert exported.outcome is ConversationTurnOutcome.OUTPUT_NOT_RETAINED
    assert exported.answer is None
    assert exported.context is not None
    assert exported.context.gaps == (RestoredContextGap.RETRIEVAL_NOT_RECORDED,)
    assert exported.usage_availability is UsageAvailability.RECORDED
    assert exported.usage is not None
    assert [use.operation for use in exported.usage.models] == [
        ProviderOperationKind.QUERY_EMBEDDING
    ]
    assert [use.operation for use in answered.usage.models] == [
        ProviderOperationKind.ANSWER_GENERATION
    ]
    with pytest.raises(ConversationNotFoundError):
        reader(engine).read(foreign.context, conversation_id)


def test_history_hides_answers_during_source_deletion_and_shows_placeholders_after(
    integration_database_engine: Engine,
    tmp_path: Path,
) -> None:
    engine = integration_database_engine
    source = seeded(engine, "History deletion")
    conversation_id = uuid4()
    first = admission(conversation_id, 0)
    request = admit(engine, source, first, make_request(source, on_document=True))
    persist_cited_answer(engine, source, request)
    finish(engine, source, first.turn_id, FIXTURE_TIME)
    factory = create_session_factory(engine)
    uow = create_document_deletion_unit_of_work_factory(factory)
    command = DeleteDocumentsCommand(document_ids=(source.document.id,))
    RequestDocumentDeletionService(uow, clock=lambda: LATER).request(source.context, command)

    pending = reader(engine).read(source.context, conversation_id).turns[0]

    assert pending.outcome is ConversationTurnOutcome.ANSWER_UNAVAILABLE
    assert pending.answer is None
    assert pending.context is not None
    assert pending.context.document_ids == ()
    assert pending.context.gaps == (RestoredContextGap.DOCUMENTS_UNAVAILABLE,)

    storage = LocalObjectStorage(tmp_path)
    storage.store_immutable(source.context, source.original.storage_key, BytesIO(b"synthetic"))
    PurgeDocumentService(uow, storage, clock=lambda: LATER).purge(
        source.context, source.document.id
    )

    removed = reader(engine).read(source.context, conversation_id).turns[0]
    assert removed.outcome is ConversationTurnOutcome.REMOVED
    assert (removed.question, removed.answer, removed.context, removed.usage) == (
        None,
        None,
        None,
        None,
    )


def test_history_withholds_a_stored_answer_with_an_uncited_statement(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    source = seeded(engine, "Uncited history")
    conversation_id = uuid4()
    first = admission(conversation_id, 0)
    request = admit(engine, source, first, make_request(source, on_document=True))
    persist_cited_answer(engine, source, request, uncited=frozenset({1}))
    finish(engine, source, first.turn_id, FIXTURE_TIME)

    view = reader(engine).read(source.context, conversation_id).turns[0]

    assert view.outcome is ConversationTurnOutcome.ANSWER_UNAVAILABLE
    assert view.answer is None
    assert view.question == request.question


def test_ledger_batch_read_is_workspace_scoped(integration_database_engine: Engine) -> None:
    engine = integration_database_engine
    source = seeded(engine, "Ledger batch")
    foreign = seeded(engine, "Foreign ledger batch")
    first, second = uuid4(), uuid4()
    record_ledger_attempt(engine, foreign, first, owned=False)
    record_ledger_attempt(engine, source, second, owned=False)

    with create_session_factory(engine)() as session:
        repository = SqlAlchemyProviderOperationRepository(session)
        own = repository.list_by_correlation_ids(source.context, (first, second))
        none = repository.list_by_correlation_ids(source.context, ())

    assert [operation.correlation_id for operation in own] == [second]
    assert none == ()


@pytest.mark.parametrize("valid_hash", [True, False])
def test_history_rechecks_warning_ranges_without_creating_citations(
    integration_database_engine: Engine, valid_hash: bool
) -> None:
    engine = integration_database_engine
    source = seeded(engine, "Warning passage")
    chat_id = uuid4()
    turn = admission(chat_id, 0)
    owned = replace(source, request=admit(engine, source, turn))
    retrieval = make_retrieval_result(owned)
    persist_retrieval_result(engine, owned, retrieval)
    answer = make_answer_result(owned, retrieval)
    excerpt = owned.chunks[0].text[:10]
    pointer = WarningRange(
        candidate_id=retrieval.candidates[0].id,
        start=0,
        end=len(excerpt),
        sha256=sha256(excerpt.encode()).hexdigest() if valid_hash else "0" * 64,
    )
    warning = SupportWarning[WarningRange](
        ordinal=0, text="Unverified claim", reason="Unsupported", passages=(pointer,)
    )
    with transactional_session(create_session_factory(engine)) as session:
        repo = SqlAlchemyResearchRepository(session)
        repo.add_answer(owned.context, answer.snapshots[0])
        session.flush()
        for snapshot in answer.snapshots[1:-1]:
            assert repo.update_answer(owned.context, snapshot)
        rejected = answer.answer.model_copy(
            update={"state": AnswerState.REJECTED, "rendered_text": None, "coverage_status": None}
        )
        assert repo.update_answer(owned.context, rejected, support_warnings=(warning,))
    finish(engine, source, turn.turn_id, FIXTURE_TIME)
    view = reader(engine).read(source.context, chat_id).turns[0]
    assert view.outcome is ConversationTurnOutcome.REJECTED
    assert view.answer is not None and not view.answer.statements
    if valid_hash:
        saved = view.answer.support_warnings[0]
        assert saved.reason == warning.reason
        assert saved.passages[0].text == excerpt
        assert saved.passages[0].title == source.version.title
    else:
        assert not view.answer.support_warnings
