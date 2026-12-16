"""PostgreSQL tests for conversation admission, isolation, retries, and deletion retention."""

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, func, select, text

from investment_research.infrastructure.database.conversation_deletion import (
    PostgresConversationDeletionRepository,
)
from investment_research.infrastructure.database.document_deletion import (
    create_document_deletion_unit_of_work_factory,
)
from investment_research.infrastructure.database.session import (
    create_session_factory,
    transactional_session,
)
from investment_research.infrastructure.database.unit_of_work import (
    create_conversation_unit_of_work_factory,
)
from investment_research.infrastructure.object_storage.local import LocalObjectStorage
from investment_research.modules.documents.deletion import (
    PurgeDocumentService,
    RequestDocumentDeletionService,
)
from investment_research.modules.documents.deletion_contracts import (
    DeleteDocumentsCommand,
    DocumentDeletionState,
)
from investment_research.modules.operations.domain import (
    ProviderOperation,
    ProviderOperationKind,
    ProviderOperationState,
)
from investment_research.modules.operations.persistence import (
    SqlAlchemyProviderOperationRepository,
)
from investment_research.modules.research.conversation_persistence import (
    ConversationRow,
    ConversationTurnRow,
    SqlAlchemyConversationRepository,
)
from investment_research.modules.research.conversation_service import ManageConversationsService
from investment_research.modules.research.conversations import (
    CONVERSATION_TURN_STALE_AFTER,
    NEUTRAL_CONVERSATION_TITLE,
    ConversationBusyError,
    ConversationError,
    ConversationNotFoundError,
    ConversationStaleHistoryError,
    ConversationSubmissionConflictError,
    ConversationTitleSource,
    ConversationTurnAdmission,
    ConversationTurnFailure,
    ConversationTurnState,
)
from investment_research.modules.research.domain import (
    ResearchOutputMode,
    ResearchRequest,
    ResearchScopeError,
)
from investment_research.modules.research.follow_up import ResearchScope
from investment_research.modules.research.follow_up_service import ResolveConversationService
from investment_research.modules.research.persistence import (
    AnswerRow,
    ResearchRequestRow,
    SqlAlchemyResearchRepository,
)
from investment_research.modules.search.domain import RetrievalFilters
from investment_research.modules.search.persistence import RetrievalRunRow
from tests.integration.factories import (
    FIXTURE_TIME,
    ResearchSource,
    make_answer_result,
    make_research_source,
    make_retrieval_result,
    persist_answer_result,
    persist_research_source,
    persist_retrieval_result,
)

FINGERPRINT = "b" * 64
LATER = FIXTURE_TIME + CONVERSATION_TURN_STALE_AFTER * 2


def make_request(
    source: ResearchSource, *, at: datetime = FIXTURE_TIME, on_document: bool = False
) -> ResearchRequest:
    return source.request.model_copy(
        update={
            "id": uuid4(),
            "question": "How did synthetic deployments develop?",
            "document_ids": (source.document.id,) if on_document else (),
            "created_at": at,
        }
    )


def admission(
    conversation_id: UUID,
    ordinal: int,
    *,
    key: UUID | None = None,
    mode: ResearchOutputMode = ResearchOutputMode.ANSWER,
) -> ConversationTurnAdmission:
    return ConversationTurnAdmission(
        turn_id=uuid4(),
        conversation_id=conversation_id,
        starts_conversation=ordinal == 0,
        title="How did synthetic deployments develop?" if ordinal == 0 else None,
        ordinal=ordinal,
        mode=mode,
        submission_key=key or uuid4(),
        input_fingerprint=FINGERPRINT,
    )


def admit(
    engine: Engine,
    source: ResearchSource,
    turn: ConversationTurnAdmission,
    request: ResearchRequest | None = None,
) -> ResearchRequest:
    request = request or make_request(source)
    with transactional_session(create_session_factory(engine)) as session:
        SqlAlchemyResearchRepository(session).add_request(source.context, request, turn)
    return request


def finish(engine: Engine, source: ResearchSource, turn_id: UUID, at: datetime) -> None:
    with transactional_session(create_session_factory(engine)) as session:
        finished = SqlAlchemyConversationRepository(session).finish_turn(
            source.context,
            turn_id,
            state=ConversationTurnState.COMPLETED,
            failure=None,
            completed_at=at,
        )
    assert finished is not None


def service(engine: Engine, now: datetime = LATER) -> ManageConversationsService:
    return ManageConversationsService(
        create_conversation_unit_of_work_factory(create_session_factory(engine)),
        clock=lambda: now,
    )


def count(engine: Engine, source: ResearchSource, model: type) -> int:
    with create_session_factory(engine)() as session:
        return (
            session.scalar(
                select(func.count())
                .select_from(model)
                .where(
                    model.workspace_id == source.context.workspace_id  # type: ignore[attr-defined]
                )
            )
            or 0
        )


def seeded(engine: Engine, label: str) -> ResearchSource:
    source = make_research_source(label=label)
    persist_research_source(engine, source)
    return source


def test_turns_order_existing_requests_and_stay_workspace_scoped(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    source = seeded(engine, "Conversation order")
    foreign = seeded(engine, "Foreign conversation")
    conversation_id = uuid4()
    first = admission(conversation_id, 0)
    first_request = admit(engine, source, first)
    finish(engine, source, first.turn_id, FIXTURE_TIME)
    second = admission(conversation_id, 1, mode=ResearchOutputMode.SOURCES_ONLY)
    second_request = admit(engine, source, second, make_request(source, at=LATER))

    detail = service(engine).get(source.context, conversation_id)
    assert detail.conversation.title_source is ConversationTitleSource.DERIVED
    assert detail.conversation.last_activity_at == LATER
    assert [turn.ordinal for turn in detail.turns] == [0, 1]
    assert [turn.research_request_id for turn in detail.turns] == [
        first_request.id,
        second_request.id,
    ]
    assert [turn.mode for turn in detail.turns] == [
        ResearchOutputMode.ANSWER,
        ResearchOutputMode.SOURCES_ONLY,
    ]
    with pytest.raises(ConversationNotFoundError):
        service(engine).get(foreign.context, conversation_id)
    with create_session_factory(engine)() as session:
        repository = SqlAlchemyConversationRepository(session)
        assert repository.list_turns(foreign.context, conversation_id) == ()
        assert repository.find_turn_by_submission_key(foreign.context, first.submission_key) is None
        # Legacy requests stay readable and are never wrapped into a fabricated conversation.
        assert repository.find_turn_by_request(source.context, source.request.id) is None
        legacy = SqlAlchemyResearchRepository(session).get_request_by_id(
            source.context, source.request.id
        )
        assert legacy == source.request


def test_turn_cannot_reference_another_workspace_request(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    source = seeded(engine, "Scoped turn")
    foreign = seeded(engine, "Foreign request")
    with pytest.raises(ResearchScopeError):
        admit(engine, source, admission(uuid4(), 0), foreign.request)
    assert count(engine, source, ConversationRow) == 0


def test_duplicate_key_and_stale_history_create_no_request(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    source = seeded(engine, "Duplicate submission")
    conversation_id = uuid4()
    first = admission(conversation_id, 0)
    admit(engine, source, first)
    finish(engine, source, first.turn_id, FIXTURE_TIME)
    requests_before = count(engine, source, ResearchRequestRow)

    with pytest.raises(ConversationSubmissionConflictError):
        admit(engine, source, admission(conversation_id, 1, key=first.submission_key))
    with pytest.raises(ConversationStaleHistoryError):
        admit(engine, source, admission(conversation_id, 2))
    with pytest.raises(ConversationNotFoundError):
        admit(engine, source, admission(uuid4(), 1))

    assert count(engine, source, ResearchRequestRow) == requests_before
    assert count(engine, source, ConversationTurnRow) == 1


def test_concurrent_follow_ups_admit_exactly_one_turn(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    source = seeded(engine, "Concurrent follow-ups")
    conversation_id = uuid4()
    first = admission(conversation_id, 0)
    admit(engine, source, first)
    finish(engine, source, first.turn_id, FIXTURE_TIME)
    barrier = Barrier(2)

    def submit() -> str:
        barrier.wait()
        try:
            admit(engine, source, admission(conversation_id, 1), make_request(source, at=LATER))
        except ConversationError as error:
            return type(error).__name__
        return "admitted"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = sorted(executor.map(lambda _: submit(), range(2)))

    assert outcomes == ["ConversationStaleHistoryError", "admitted"]
    assert count(engine, source, ConversationTurnRow) == 2


def test_concurrent_starts_with_one_key_create_one_conversation(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    source = seeded(engine, "Concurrent starts")
    key = uuid4()
    barrier = Barrier(2)

    def submit() -> str:
        barrier.wait()
        try:
            admit(engine, source, admission(uuid4(), 0, key=key))
        except ConversationError as error:
            return type(error).__name__
        return "admitted"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = sorted(executor.map(lambda _: submit(), range(2)))

    assert outcomes == ["ConversationSubmissionConflictError", "admitted"]
    assert count(engine, source, ConversationRow) == 1


def test_running_turn_blocks_follow_up_and_deletion_until_stale(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    source = seeded(engine, "Running turn")
    conversation_id = uuid4()
    first = admission(conversation_id, 0)
    admit(engine, source, first)
    soon = FIXTURE_TIME + timedelta(minutes=1)

    with pytest.raises(ConversationBusyError):
        admit(engine, source, admission(conversation_id, 1), make_request(source, at=soon))
    with pytest.raises(ConversationBusyError):
        service(engine, now=soon).delete(source.context, conversation_id)

    # An abandoned turn is recorded as interrupted instead of blocking forever.
    admit(engine, source, admission(conversation_id, 1), make_request(source, at=LATER))
    turns = service(engine).get(source.context, conversation_id).turns
    assert turns[0].state is ConversationTurnState.FAILED
    assert turns[0].failure is ConversationTurnFailure.INTERRUPTED


def test_listing_orders_by_activity_with_deterministic_ties(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    source = seeded(engine, "Listing order")
    ids = sorted((uuid4() for _ in range(3)), reverse=True)
    for conversation_id in ids:
        admit(engine, source, admission(conversation_id, 0))
    newest = uuid4()
    admit(engine, source, admission(newest, 0), make_request(source, at=LATER))

    conversations = service(engine)
    first_page = conversations.list_page(source.context, limit=2)
    assert [item.id for item in first_page] == [newest, ids[0]]
    cursor = (first_page[-1].last_activity_at, first_page[-1].id)
    second_page = conversations.list_page(source.context, limit=2, after=cursor)
    assert [item.id for item in second_page] == ids[1:]


def test_rename_records_whether_title_still_carries_question_words(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    source = seeded(engine, "Rename")
    conversation_id = uuid4()
    admit(engine, source, admission(conversation_id, 0))
    conversations = service(engine)

    edited = conversations.rename(source.context, conversation_id, "Synthetic deployments, Q3")
    assert edited.title_source is ConversationTitleSource.EDITED
    own = conversations.rename(source.context, conversation_id, "My research notes")
    assert own.title_source is ConversationTitleSource.USER


def persist_owned_answer(engine: Engine, source: ResearchSource, request: ResearchRequest) -> UUID:
    owned = replace(source, request=request)
    retrieval = make_retrieval_result(owned)
    persist_retrieval_result(engine, owned, retrieval)
    answer = make_answer_result(owned, retrieval)
    persist_answer_result(engine, owned, answer)
    return answer.answer.id


def test_chat_deletion_removes_only_owned_research_and_keeps_accounting(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    source = seeded(engine, "Chat deletion")
    deleted_id, kept_id = uuid4(), uuid4()
    first = admission(deleted_id, 0)
    owned_request = admit(engine, source, first)
    owned_answer = persist_owned_answer(engine, source, owned_request)
    finish(engine, source, first.turn_id, FIXTURE_TIME)
    kept_request = admit(engine, source, admission(kept_id, 0))
    operation = ProviderOperation(
        id=uuid4(),
        workspace_id=source.context.workspace_id,
        correlation_id=uuid4(),
        research_request_id=owned_request.id,
        operation=ProviderOperationKind.ANSWER_GENERATION,
        provider="openai",
        model="synthetic-model",
        configuration_version="conversation-deletion-v1",
        state=ProviderOperationState.STARTED,
        reserved_cost_micro_usd=100,
        started_at=FIXTURE_TIME,
        trace_id=uuid4().hex,
    )
    factory = create_session_factory(engine)
    with transactional_session(factory) as session:
        SqlAlchemyProviderOperationRepository(session).add(source.context, operation)

    service(engine).delete(source.context, deleted_id)

    with factory() as session:
        assert session.get(ConversationRow, deleted_id) is None
        assert session.get(ConversationRow, kept_id) is not None
        assert session.get(ResearchRequestRow, owned_request.id) is None
        assert session.get(AnswerRow, owned_answer) is None
        assert session.get(ResearchRequestRow, kept_request.id) is not None
        assert session.get(ResearchRequestRow, source.request.id) is not None
        assert not tuple(
            session.scalars(
                select(RetrievalRunRow).where(
                    RetrievalRunRow.workspace_id == source.context.workspace_id,
                    RetrievalRunRow.research_request_id == owned_request.id,
                )
            )
        )
        stored = SqlAlchemyProviderOperationRepository(session).get_by_id(
            source.context, operation.id
        )
        assert stored is not None and stored.owner_deleted
        assert stored.research_request_id is None
        summary = SqlAlchemyProviderOperationRepository(session).summarize_cost(
            source.context, started_at_from=FIXTURE_TIME, started_at_before=LATER
        )
        assert summary.active_reserved_cost_micro_usd == 100
    with pytest.raises(ConversationNotFoundError):
        service(engine).delete(source.context, deleted_id)


def test_document_deletion_leaves_content_free_turn_placeholders(
    integration_database_engine: Engine,
    tmp_path: Path,
) -> None:
    engine = integration_database_engine
    source = seeded(engine, "Source deletion")
    derived_id, user_id, edited_id = uuid4(), uuid4(), uuid4()
    for conversation_id in (derived_id, user_id, edited_id):
        first = admission(conversation_id, 0)
        admit(engine, source, first, make_request(source, on_document=True))
        finish(engine, source, first.turn_id, FIXTURE_TIME)
    conversations = service(engine)
    conversations.rename(source.context, user_id, "My research notes")
    conversations.rename(source.context, edited_id, "Synthetic deployments review")
    storage = LocalObjectStorage(tmp_path)
    storage.store_immutable(source.context, source.original.storage_key, BytesIO(b"synthetic"))
    factory = create_session_factory(engine)
    uow = create_document_deletion_unit_of_work_factory(factory)
    command = DeleteDocumentsCommand(document_ids=(source.document.id,))
    RequestDocumentDeletionService(uow, clock=lambda: LATER).request(source.context, command)
    PurgeDocumentService(uow, storage, clock=lambda: LATER).purge(
        source.context, source.document.id
    )

    titles = {}
    for conversation_id in (derived_id, user_id, edited_id):
        detail = conversations.get(source.context, conversation_id)
        titles[conversation_id] = detail.conversation.title
        (turn,) = detail.turns
        assert turn.state is ConversationTurnState.REMOVED
        assert turn.research_request_id is None
        assert turn.input_fingerprint is None
        assert turn.ordinal == 0
        assert turn.mode is ResearchOutputMode.ANSWER
        assert turn.created_at == FIXTURE_TIME
    assert titles == {
        derived_id: NEUTRAL_CONVERSATION_TITLE,
        user_id: "My research notes",
        edited_id: NEUTRAL_CONVERSATION_TITLE,
    }
    # A placeholder keeps its position; the next turn continues after it.
    follow_up = admission(derived_id, 1)
    admit(engine, source, follow_up, make_request(source, at=LATER))
    finish(engine, source, follow_up.turn_id, LATER)
    conversations.delete(source.context, derived_id)
    assert count(engine, source, ConversationRow) == 2


def wait_for_lock_waiter(engine: Engine, timeout_seconds: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    with engine.connect() as connection:
        while time.monotonic() < deadline:
            waiting = connection.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            )
            if waiting:
                return
            connection.rollback()
            time.sleep(0.05)
    pytest.fail("document purge never waited for the conversation lock")


def test_document_purge_waits_for_conversation_before_locking_requests(
    integration_database_engine: Engine,
    tmp_path: Path,
) -> None:
    engine = integration_database_engine
    source = seeded(engine, "Lock order")
    conversation_id = uuid4()
    first = admission(conversation_id, 0)
    request = admit(engine, source, first, make_request(source, on_document=True))
    finish(engine, source, first.turn_id, FIXTURE_TIME)
    storage = LocalObjectStorage(tmp_path)
    storage.store_immutable(source.context, source.original.storage_key, BytesIO(b"synthetic"))
    factory = create_session_factory(engine)
    uow = create_document_deletion_unit_of_work_factory(factory)
    RequestDocumentDeletionService(uow, clock=lambda: LATER).request(
        source.context, DeleteDocumentsCommand(document_ids=(source.document.id,))
    )

    with ThreadPoolExecutor(1) as executor:
        with transactional_session(factory) as chat_deletion:
            # First step of chat deletion: the conversation lock.
            chat_deletion.execute(
                select(ConversationRow.id)
                .where(ConversationRow.id == conversation_id)
                .with_for_update()
            ).one()
            purge = executor.submit(
                PurgeDocumentService(uow, storage, clock=lambda: LATER).purge,
                source.context,
                source.document.id,
            )
            wait_for_lock_waiter(engine)
            # The waiting purge must not hold the request lock that chat deletion needs next.
            with engine.connect() as probe:
                probe.execute(
                    text("SELECT id FROM research_requests WHERE id = :id FOR UPDATE NOWAIT"),
                    {"id": request.id},
                ).one()
                probe.rollback()
            assert PostgresConversationDeletionRepository(chat_deletion).delete(
                source.context, conversation_id, LATER
            )
        receipt = purge.result(timeout=30)

    assert receipt.state is DocumentDeletionState.COMPLETED
    with factory() as session:
        assert session.get(ConversationRow, conversation_id) is None
        assert session.get(ResearchRequestRow, request.id) is None


def test_reads_and_late_finishes_record_expired_turns_as_interrupted(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    source = seeded(engine, "Expired turn reads")
    read_id, finished_id = uuid4(), uuid4()
    read_turn = admission(read_id, 0)
    admit(engine, source, read_turn)
    late_turn = admission(finished_id, 0)
    admit(engine, source, late_turn)

    assert service(engine, now=FIXTURE_TIME).get(source.context, read_id).turns[0].state is (
        ConversationTurnState.PENDING
    )
    (expired,) = service(engine).get(source.context, read_id).turns
    assert expired.state is ConversationTurnState.FAILED
    assert expired.failure is ConversationTurnFailure.INTERRUPTED
    # A run that finishes after the bound cannot flip an interrupted turn to completed later.
    late = service(engine).finish_turn(source.context, late_turn.turn_id)
    assert late is not None
    assert late.state is ConversationTurnState.FAILED
    assert late.failure is ConversationTurnFailure.INTERRUPTED
    assert service(engine).finish_turn(source.context, read_turn.turn_id) is None


def test_turn_admission_takes_document_locks_before_the_conversation_lock(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    source = seeded(engine, "Admission lock order")
    conversation_id = uuid4()
    first = admission(conversation_id, 0)
    admit(engine, source, first)
    finish(engine, source, first.turn_id, FIXTURE_TIME)
    factory = create_session_factory(engine)

    with ThreadPoolExecutor(1) as executor:
        with factory() as document_lock:
            # Document deletion locks the document first, as complete() does.
            document_lock.execute(
                text("SELECT id FROM documents WHERE id = :id FOR UPDATE"),
                {"id": source.document.id},
            ).one()
            follow_up = executor.submit(
                admit,
                engine,
                source,
                admission(conversation_id, 1),
                make_request(source, at=LATER, on_document=True),
            )
            wait_for_lock_waiter(engine)
            # The waiting admission must not hold the conversation lock deletion needs next.
            with engine.connect() as probe:
                probe.execute(
                    text("SELECT id FROM conversations WHERE id = :id FOR UPDATE NOWAIT"),
                    {"id": conversation_id},
                ).one()
                probe.rollback()
            document_lock.rollback()
        follow_up.result(timeout=30)

    assert [
        turn.ordinal for turn in service(engine).get(source.context, conversation_id).turns
    ] == [
        0,
        1,
    ]


def test_follow_up_chain_survives_reload_and_is_purged_until_independent_turn(
    integration_database_engine: Engine,
    tmp_path: Path,
) -> None:
    engine = integration_database_engine
    source = seeded(engine, "Follow-up deletion")
    conversation_id = uuid4()
    mode = ResearchOutputMode.SOURCES_ONLY
    first = admission(conversation_id, 0, mode=mode)
    previous = admit(engine, source, first, make_request(source, on_document=True))
    finish(engine, source, first.turn_id, FIXTURE_TIME)
    # No direct document references on these turns. Only their wording depends on the source.
    for ordinal, year in enumerate((2027, 2028), start=1):
        effective = f"How did synthetic deployments develop in {year}?"
        turn = admission(conversation_id, ordinal, mode=mode).model_copy(
            update={"previous_request_id": previous.id, "resolved_question": effective}
        )
        request = make_request(source).model_copy(update={"question": f"And in {year}?"})
        previous = admit(engine, source, turn, request)
        owned = replace(source, request=previous)
        retrieval = make_retrieval_result(owned)
        run = retrieval.run.model_copy(
            update={
                "query_text": effective,
                "normalized_query": effective.lower(),
                "filters": RetrievalFilters(),
            }
        )
        persist_retrieval_result(engine, owned, replace(retrieval, run=run, candidates=()))
        finish(engine, source, turn.turn_id, FIXTURE_TIME)
    preview = ResolveConversationService(service(engine)).preview(
        source.context, conversation_id, 3, "And in 2029?", ResearchScope(), (), False
    )
    assert preview.resolution.search_question == "How did synthetic deployments develop in 2029?"
    independent = admission(conversation_id, 3, mode=mode)
    admit(engine, source, independent)
    finish(engine, source, independent.turn_id, FIXTURE_TIME)
    storage = LocalObjectStorage(tmp_path)
    storage.store_immutable(source.context, source.original.storage_key, BytesIO(b"synthetic"))
    factory = create_session_factory(engine)
    uow = create_document_deletion_unit_of_work_factory(factory)
    command = DeleteDocumentsCommand(document_ids=(source.document.id,))
    RequestDocumentDeletionService(uow, clock=lambda: LATER).request(source.context, command)
    PurgeDocumentService(uow, storage, clock=lambda: LATER).purge(
        source.context, source.document.id
    )

    turns = service(engine).get(source.context, conversation_id).turns
    assert len(turns) == 4
    assert all(t.state is ConversationTurnState.REMOVED for t in turns[:3])
    assert turns[3].state is ConversationTurnState.COMPLETED
