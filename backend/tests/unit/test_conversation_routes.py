"""Route tests for conversation endpoints and chat-aware research streaming.

All services are synthetic fakes: no database, provider, or network call is made.
"""

import asyncio
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from investment_research.api.conversation_contracts import encode_conversation_cursor
from investment_research.api.dependencies import (
    get_answer_research_request_service,
    get_company_mention_reader,
    get_manage_conversations_service,
    get_read_conversation_history_service,
    get_workspace_context,
)
from investment_research.api.routes.research import _ConversationTurnRun, stream_research_events
from investment_research.main import create_app
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.domain import ProviderOperationKind, ProviderUsage
from investment_research.modules.research.application import AnswerResearchRequestService
from investment_research.modules.research.chat_context import History, HistoryStatement, HistoryTurn
from investment_research.modules.research.company_priority import company_lookup_terms
from investment_research.modules.research.contracts import (
    AnswerGenerationInput,
    ResearchContextSummary,
    ResearchProgressStage,
    ResearchPromptExport,
    ResearchRetrievalInput,
    ValidatedAnswerResult,
)
from investment_research.modules.research.conversations import (
    CONVERSATION_TURN_LIMIT,
    Conversation,
    ConversationStaleHistoryError,
    ConversationTitleSource,
    ConversationTurn,
    ConversationTurnAdmission,
    ConversationTurnFailure,
    ConversationTurnState,
)
from investment_research.modules.research.domain import ResearchOutputMode
from investment_research.modules.research.errors import ResearchProviderUnavailableError
from investment_research.modules.research.follow_up import KnownCompany
from investment_research.modules.research.follow_up_rewriting import RewriteInput, RewriteResult
from investment_research.settings import ApiSettings
from tests.research_fakes import NOW, WORKSPACE_ID
from tests.research_fakes import QUESTION as STORED_QUESTION
from tests.unit.test_conversation_history import (
    COMPANY_ID,
    SPAN_ID,
    SUMMARY,
    FakeUsage,
    HistoryUnitOfWork,
    make_history_service,
    make_record,
)
from tests.unit.test_conversations import (
    CONVERSATION_ID,
    FakeConversations,
    make_conversation,
    make_service,
    make_turn,
)
from tests.unit.test_research_output_routes import FakeOutputService, FakeResearchService
from tests.unit.test_research_routes import (
    LOCAL_DATABASE_URL,
    LOCAL_REDIS_URL,
    QUESTION,
    REQUEST_ID,
    make_context,
    parse_server_sent_events,
)

PATH = "/api/v1/research-requests"


def stage_turn(
    unit_of_work: HistoryUnitOfWork, admission: ConversationTurnAdmission
) -> ConversationTurn:
    """Do what the request transaction does: persist the conversation and a running turn."""

    if admission.starts_conversation:
        assert admission.title is not None
        unit_of_work.conversations.conversations[admission.conversation_id] = Conversation(
            id=admission.conversation_id,
            workspace_id=WORKSPACE_ID,
            title=admission.title,
            title_source=ConversationTitleSource.DERIVED,
            created_at=NOW,
            last_activity_at=NOW,
        )
    turn = ConversationTurn(
        id=admission.turn_id,
        workspace_id=WORKSPACE_ID,
        conversation_id=admission.conversation_id,
        ordinal=admission.ordinal,
        mode=admission.mode,
        state=ConversationTurnState.PENDING,
        research_request_id=REQUEST_ID,
        submission_key=admission.submission_key,
        input_fingerprint=admission.input_fingerprint,
        created_at=NOW,
    )
    unit_of_work.conversations.turns.append(turn)
    return turn


class ChatOutputService(FakeOutputService):
    """Output fake that records its turn like retrieval does before any provider call."""

    def __init__(self, owner: ChatResearchService) -> None:
        super().__init__()
        self.owner = owner

    def export_prompt(
        self,
        context: WorkspaceContext,
        retrieval_input: ResearchRetrievalInput,
        *,
        progress: Callable[[UUID, ResearchProgressStage], None] | None = None,
        on_recorded: Callable[[UUID], None] | None = None,
    ) -> ResearchPromptExport:
        self.owner.record(retrieval_input, on_recorded)
        return super().export_prompt(context, retrieval_input, progress=progress)

    def sources_only(
        self,
        context: WorkspaceContext,
        retrieval_input: ResearchRetrievalInput,
        *,
        progress: Callable[[UUID, ResearchProgressStage], None] | None = None,
        on_recorded: Callable[[UUID], None] | None = None,
    ) -> ResearchContextSummary:
        self.owner.record(retrieval_input, on_recorded)
        return super().sources_only(context, retrieval_input, progress=progress)


class ChatResearchService(FakeResearchService):
    """Answer fake that stages the admitted turn, then behaves like the standalone fake."""

    def __init__(self, unit_of_work: HistoryUnitOfWork) -> None:
        super().__init__()
        self.unit_of_work = unit_of_work
        self.output_service = ChatOutputService(self)
        self.admission_race: Callable[[ConversationTurnAdmission], None] | None = None
        self.release: threading.Event | None = None

    def record(
        self,
        retrieval_input: ResearchRetrievalInput,
        on_recorded: Callable[[UUID], None] | None,
    ) -> None:
        admission = retrieval_input.conversation_turn
        if admission is None:
            assert on_recorded is None
            return
        if self.admission_race is not None:
            self.admission_race(admission)
        stage_turn(self.unit_of_work, admission)
        assert on_recorded is not None
        on_recorded(REQUEST_ID)

    def answer(
        self,
        context: WorkspaceContext,
        retrieval_input: ResearchRetrievalInput,
        *,
        progress: Callable[[UUID, ResearchProgressStage], None] | None = None,
        on_context: Callable[[AnswerGenerationInput], None] | None = None,
        on_rejection: Any = None,
        on_recorded: Callable[[UUID], None] | None = None,
    ) -> ValidatedAnswerResult:
        self.record(retrieval_input, on_recorded)
        if self.release is not None:
            assert self.release.wait(timeout=5)
        return super().answer(
            context,
            retrieval_input,
            progress=progress,
            on_context=on_context,
            on_rejection=on_rejection,
        )


@dataclass
class OrderedConversations(FakeConversations):
    """List conversations by activity and identifier like the PostgreSQL repository."""

    def list_page(
        self, context: WorkspaceContext, *, limit: int, after: tuple[datetime, UUID] | None = None
    ) -> Sequence[Conversation]:
        ordered = sorted(
            (item for item in self.conversations.values() if item.workspace_id == WORKSPACE_ID),
            key=lambda item: (item.last_activity_at, item.id),
            reverse=True,
        )
        if after is not None:
            ordered = [item for item in ordered if (item.last_activity_at, item.id) < after]
        return tuple(ordered[:limit])


@dataclass
class FakeCompanies:
    """Report registered names found in the texts, like the workspace-scoped lookup."""

    known: tuple[KnownCompany, ...] = ()
    calls: list[tuple[UUID, tuple[str, ...]]] = field(default_factory=list)

    def mentioned_companies(
        self, context: WorkspaceContext, texts: Sequence[str]
    ) -> tuple[KnownCompany, ...]:
        self.calls.append((context.workspace_id, tuple(texts)))
        joined = " ".join(texts).casefold()
        _, tickers = company_lookup_terms(" ".join(texts))
        return tuple(
            company
            for company in self.known
            if company.name.casefold() in joined or company.ticker in tickers
        )


@pytest.fixture
def companies() -> FakeCompanies:
    return FakeCompanies()


@pytest.fixture
def chat(
    tmp_path: Path, companies: FakeCompanies
) -> Iterator[tuple[TestClient, ChatResearchService, HistoryUnitOfWork, FakeUsage]]:
    application = create_app(
        ApiSettings.model_validate(
            {
                "environment": "test",
                "database_url": LOCAL_DATABASE_URL,
                "redis_url": LOCAL_REDIS_URL,
                "object_storage_root": tmp_path / "objects",
            }
        )
    )
    unit_of_work = HistoryUnitOfWork(conversations=OrderedConversations())
    service = ChatResearchService(unit_of_work)
    usage = FakeUsage()
    application.dependency_overrides[get_answer_research_request_service] = lambda: cast(
        AnswerResearchRequestService, service
    )
    application.dependency_overrides[get_workspace_context] = make_context
    application.dependency_overrides[get_manage_conversations_service] = lambda: make_service(
        unit_of_work  # type: ignore[arg-type]
    )
    application.dependency_overrides[get_read_conversation_history_service] = lambda: (
        make_history_service(unit_of_work, usage=usage)
    )
    application.dependency_overrides[get_company_mention_reader] = lambda: companies
    with TestClient(application) as client:
        yield client, service, unit_of_work, usage


ChatFixture = tuple[TestClient, ChatResearchService, HistoryUnitOfWork, FakeUsage]


def body(key: UUID, **conversation: object) -> dict[str, object]:
    return {"question": QUESTION, "conversation": {"submission_key": str(key), **conversation}}


def with_existing_chat(unit_of_work: HistoryUnitOfWork, *turns: ConversationTurn) -> None:
    unit_of_work.conversations.conversations[CONVERSATION_ID] = make_conversation()
    unit_of_work.conversations.turns.extend(turns)


def test_standalone_request_keeps_its_stream_and_creates_no_chat(chat: ChatFixture) -> None:
    client, service, unit_of_work, _ = chat

    response = client.post(PATH, json={"question": QUESTION})

    events = parse_server_sent_events(response.text)
    assert response.status_code == 200
    assert [event["event_name"] for event in events] == [
        "answer.statement",
        "answer.citation",
        "answer.completed",
    ]
    assert service.calls[0][1].conversation_turn is None
    assert unit_of_work.conversations.conversations == {}
    assert unit_of_work.conversations.turns == []


def test_first_question_starts_a_server_identified_chat_and_completes_the_turn(
    chat: ChatFixture,
) -> None:
    client, service, unit_of_work, _ = chat

    response = client.post(PATH, json=body(uuid4()))

    events = parse_server_sent_events(response.text)
    assert [event["event_name"] for event in events] == [
        "research.turn",
        "answer.statement",
        "answer.citation",
        "answer.completed",
    ]
    announced = events[0]["payload"]
    admission = service.calls[0][1].conversation_turn
    assert admission is not None and admission.starts_conversation
    assert announced == {
        "schema_version": "1.0",
        "event": "research.turn",
        "research_request_id": str(REQUEST_ID),
        "conversation_id": str(admission.conversation_id),
        "turn_id": str(admission.turn_id),
        "ordinal": 0,
        "state": "PENDING",
        "replayed": False,
    }
    assert unit_of_work.conversations.turns[0].state is ConversationTurnState.COMPLETED


def test_follow_up_continues_at_the_expected_position(chat: ChatFixture) -> None:
    client, service, unit_of_work, _ = chat
    with_existing_chat(unit_of_work, make_turn(0))
    record = make_record()
    unit_of_work.history.records[record.request.id] = record

    response = client.post(
        PATH, json=body(uuid4(), conversation_id=str(CONVERSATION_ID), expected_ordinal=1)
    )

    events = parse_server_sent_events(response.text)
    admitted = service.calls[0][1].conversation_turn
    assert admitted is not None and not admitted.starts_conversation
    assert events[0]["payload"]["ordinal"] == 1
    assert events[0]["payload"]["conversation_id"] == str(CONVERSATION_ID)
    assert events[-1]["event_name"] == "answer.completed"
    assert [turn.state for turn in unit_of_work.conversations.turns] == [
        ConversationTurnState.COMPLETED,
        ConversationTurnState.COMPLETED,
    ]


def test_retried_submission_replays_the_stored_turn_without_new_research(
    chat: ChatFixture,
) -> None:
    client, service, unit_of_work, _ = chat
    key = uuid4()
    first = parse_server_sent_events(client.post(PATH, json=body(key)).text)

    retry = client.post(PATH, json=body(key))

    events = parse_server_sent_events(retry.text)
    assert retry.status_code == 200
    assert [event["event_name"] for event in events] == ["research.turn"]
    assert events[0]["payload"]["replayed"] is True
    assert events[0]["payload"]["state"] == "COMPLETED"
    assert events[0]["payload"]["turn_id"] == first[0]["payload"]["turn_id"]
    assert len(service.calls) == 1
    assert len(unit_of_work.conversations.turns) == 1


def test_concurrent_duplicate_that_loses_admission_replays_the_winner(
    chat: ChatFixture,
) -> None:
    client, service, unit_of_work, _ = chat
    key = uuid4()

    def lose_to_identical_submission(admission: ConversationTurnAdmission) -> None:
        winner = make_turn(0, submission_key=key, fingerprint=admission.input_fingerprint)
        unit_of_work.conversations.turns.append(winner.model_copy(update={"id": UUID(int=900)}))
        raise ConversationStaleHistoryError("conversation history changed")

    service.admission_race = lose_to_identical_submission
    response = client.post(PATH, json=body(key))

    events = parse_server_sent_events(response.text)
    assert [event["event_name"] for event in events] == ["research.turn"]
    assert events[0]["payload"]["turn_id"] == str(UUID(int=900))
    assert events[0]["payload"]["replayed"] is True


def test_admission_race_without_matching_turn_fails_with_the_conversation_code(
    chat: ChatFixture,
) -> None:
    client, service, _, _ = chat

    def lose(_: ConversationTurnAdmission) -> None:
        raise ConversationStaleHistoryError("conversation history changed")

    service.admission_race = lose
    events = parse_server_sent_events(client.post(PATH, json=body(uuid4())).text)

    assert [event["event_name"] for event in events] == ["research.failed"]
    assert events[0]["payload"]["error"]["code"] == "CONVERSATION_STALE"
    assert events[0]["payload"]["retriable"] is False


EXISTING = str(CONVERSATION_ID)


@pytest.mark.parametrize(
    ("setup", "conversation", "status", "code"),
    [
        ("none", {"conversation_id": EXISTING, "expected_ordinal": 0}, 404, "NOT_FOUND"),
        ("one", {"conversation_id": EXISTING, "expected_ordinal": 0}, 409, "CONVERSATION_STALE"),
        ("none", {"expected_ordinal": 1}, 409, "CONVERSATION_STALE"),
        ("running", {"conversation_id": EXISTING, "expected_ordinal": 1}, 409, "CONVERSATION_BUSY"),
        (
            "full",
            {"conversation_id": EXISTING, "expected_ordinal": CONVERSATION_TURN_LIMIT},
            409,
            "CONVERSATION_TURN_LIMIT",
        ),
        ("none", {"expected_ordinal": -1}, 422, "INVALID_REQUEST"),
    ],
)
def test_admission_errors_are_reported_before_any_research(
    chat: ChatFixture, setup: str, conversation: dict[str, object], status: int, code: str
) -> None:
    client, service, unit_of_work, _ = chat
    if setup == "one":
        with_existing_chat(unit_of_work, make_turn(0))
    elif setup == "running":
        with_existing_chat(unit_of_work, make_turn(0, state=ConversationTurnState.PENDING))
    elif setup == "full":
        with_existing_chat(
            unit_of_work,
            *(
                make_turn(ordinal, submission_key=uuid4())
                for ordinal in range(CONVERSATION_TURN_LIMIT)
            ),
        )

    response = client.post(PATH, json=body(uuid4(), **conversation))

    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert service.calls == []


def test_reused_submission_key_with_changed_input_is_rejected(chat: ChatFixture) -> None:
    client, service, _, _ = chat
    key = uuid4()
    client.post(PATH, json=body(key))

    response = client.post(PATH, json={**body(key), "question": "A different question?"})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "SUBMISSION_KEY_REUSED"
    assert len(service.calls) == 1


def test_foreign_conversation_is_indistinguishable_from_an_unknown_one(chat: ChatFixture) -> None:
    client, service, unit_of_work, _ = chat
    foreign = make_conversation().model_copy(update={"workspace_id": UUID(int=77)})
    unit_of_work.conversations.conversations[CONVERSATION_ID] = foreign

    turn = client.post(
        PATH, json=body(uuid4(), conversation_id=str(CONVERSATION_ID), expected_ordinal=0)
    )
    read = client.get(f"/api/v1/conversations/{CONVERSATION_ID}")
    rename = client.patch(f"/api/v1/conversations/{CONVERSATION_ID}", json={"title": "Mine"})

    for response in (turn, read, rename):
        assert response.status_code == 404
        assert response.json()["error"]["message"] == "conversation not found"
    assert service.calls == []


def test_failed_provider_call_reports_failure_and_records_the_turn(chat: ChatFixture) -> None:
    client, service, unit_of_work, _ = chat
    service.error = ResearchProviderUnavailableError(REQUEST_ID, retriable=True)

    events = parse_server_sent_events(client.post(PATH, json=body(uuid4())).text)

    assert [event["event_name"] for event in events] == ["research.turn", "research.failed"]
    assert events[1]["payload"]["error"]["code"] == "PROVIDER_UNAVAILABLE"
    turn = unit_of_work.conversations.turns[0]
    assert (turn.state, turn.failure) == (
        ConversationTurnState.FAILED,
        ConversationTurnFailure.PROVIDER_UNAVAILABLE,
    )


@pytest.mark.parametrize(
    ("mode", "terminal"),
    [("prompt_export", "research.prompt_export"), ("sources_only", "research.sources")],
)
def test_output_modes_record_turns_without_generating_answers(
    chat: ChatFixture, mode: str, terminal: str
) -> None:
    client, service, unit_of_work, _ = chat

    events = parse_server_sent_events(client.post(PATH, json={**body(uuid4()), "mode": mode}).text)

    assert [event["event_name"] for event in events] == [
        "research.turn",
        "research.progress",
        terminal,
    ]
    assert service.calls == []
    turn = unit_of_work.conversations.turns[0]
    assert turn.mode is ResearchOutputMode(mode)
    assert turn.state is ConversationTurnState.COMPLETED


def test_disconnected_stream_still_finishes_the_turn_in_the_worker_thread() -> None:
    unit_of_work = HistoryUnitOfWork()
    service = ChatResearchService(unit_of_work)
    service.release = threading.Event()
    conversations = make_service(unit_of_work)  # type: ignore[arg-type]
    admission = ConversationTurnAdmission(
        turn_id=UUID(int=700),
        conversation_id=UUID(int=701),
        starts_conversation=True,
        title="Synthetic chat",
        ordinal=0,
        mode=ResearchOutputMode.ANSWER,
        submission_key=uuid4(),
        input_fingerprint="c" * 64,
    )
    retrieval_input = ResearchRetrievalInput(question=QUESTION, conversation_turn=admission)
    run = _ConversationTurnRun(service=conversations, context=make_context(), admission=admission)

    async def disconnect_after_first_frame() -> bytes:
        frames = stream_research_events(
            cast(AnswerResearchRequestService, service),
            make_context(),
            retrieval_input,
            None,
            turn=run,
        )
        first = await anext(frames)
        assert service.release is not None
        threading.Timer(0.1, service.release.set).start()
        await frames.aclose()
        return first

    first = asyncio.run(disconnect_after_first_frame())

    assert first.startswith(b"event: research.turn\n")
    deadline = time.monotonic() + 5
    while (
        unit_of_work.conversations.turns[0].state is ConversationTurnState.PENDING
        and time.monotonic() < deadline
    ):
        time.sleep(0.01)
    assert unit_of_work.conversations.turns[0].state is ConversationTurnState.COMPLETED


def test_list_returns_metadata_pages_with_an_opaque_deterministic_cursor(
    chat: ChatFixture,
) -> None:
    client, _, unit_of_work, _ = chat
    for index in range(3):
        identifier = UUID(int=10 + index)
        unit_of_work.conversations.conversations[identifier] = make_conversation().model_copy(
            update={"id": identifier, "last_activity_at": NOW - timedelta(minutes=index // 2)}
        )

    first = client.get("/api/v1/conversations", params={"page_size": 2}).json()
    second = client.get(
        "/api/v1/conversations", params={"page_size": 2, "cursor": first["next_cursor"]}
    ).json()

    assert [item["id"] for item in first["items"]] == [str(UUID(int=11)), str(UUID(int=10))]
    assert set(first["items"][0]) == {"id", "title", "created_at", "last_activity_at"}
    assert [item["id"] for item in second["items"]] == [str(UUID(int=12))]
    assert second["next_cursor"] is None


@pytest.mark.parametrize(
    "query",
    [
        "cursor=not-base64!",
        f"cursor={encode_conversation_cursor(NOW, UUID(int=1))}AA",
        "page_size=0",
        "page_size=1&page_size=2",
    ],
)
def test_list_rejects_invalid_cursor_or_ambiguous_query(chat: ChatFixture, query: str) -> None:
    client, _, _, _ = chat

    response = client.get(f"/api/v1/conversations?{query}")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_detail_returns_stored_history_without_research_or_regeneration(
    chat: ChatFixture,
) -> None:
    client, service, unit_of_work, usage = chat
    removed = make_turn(
        1,
        state=ConversationTurnState.REMOVED,
        submission_key=uuid4(),
        fingerprint=None,
        research_request_id=None,
    )
    with_existing_chat(unit_of_work, make_turn(0), removed)
    record = make_record()
    unit_of_work.history.records[record.request.id] = record

    response = client.get(f"/api/v1/conversations/{CONVERSATION_ID}")

    assert response.status_code == 200
    detail = response.json()
    answered, placeholder = detail["turns"]
    assert answered["outcome"] == "ANSWERED"
    assert answered["output_retained"] is True
    assert answered["question"] == STORED_QUESTION
    assert answered["answer"]["validation"] == "VALIDATED"
    assert answered["answer"]["statements"][0]["citations"][0]["relationship"] == "SUPPORTS"
    assert "exact_text" not in str(answered["answer"])
    assert answered["context"]["restorable"] is True
    assert answered["usage"]["status"] == "RECORDED"
    assert answered["usage"]["models"][0]["model"] == "synthetic-model"
    assert placeholder == {
        "id": placeholder["id"],
        "ordinal": 1,
        "mode": "answer",
        "state": "REMOVED",
        "failure": None,
        "outcome": "REMOVED",
        "output_retained": False,
        "research_request_id": None,
        "question": None,
        "search_question": None,
        "answer": None,
        "context": None,
        "usage": None,
        "created_at": placeholder["created_at"],
        "completed_at": placeholder["completed_at"],
    }
    assert service.calls == []
    assert service.output_service.calls == []
    assert usage.calls == [(record.request.id,)]


def test_rename_validates_the_title_and_returns_list_metadata(chat: ChatFixture) -> None:
    client, _, unit_of_work, _ = chat
    with_existing_chat(unit_of_work, make_turn(0))
    path = f"/api/v1/conversations/{CONVERSATION_ID}"

    renamed = client.patch(path, json={"title": "  Margin review  "})

    assert renamed.status_code == 200
    assert renamed.json()["title"] == "Margin review"
    assert unit_of_work.conversations.renamed_with[-1] == ("Margin review", STORED_QUESTION)
    for invalid in ("   ", "line\nbreak", "x" * 121):
        response = client.patch(path, json={"title": invalid})
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "INVALID_REQUEST"
    extra = client.patch(path, json={"title": "Fine", "workspace_id": str(UUID(int=5))})
    assert extra.status_code == 422


def test_delete_removes_the_chat_and_respects_running_turns(
    chat: ChatFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from investment_research.modules.research.conversations import ConversationBusyError

    client, _, unit_of_work, _ = chat
    path = f"/api/v1/conversations/{CONVERSATION_ID}"

    deleted = client.delete(path)
    unknown = client.delete(f"/api/v1/conversations/{UUID(int=404)}")

    def busy(*_: object) -> bool:
        raise ConversationBusyError("a turn of this conversation is still running")

    monkeypatch.setattr(unit_of_work.deletion, "delete", busy)
    blocked = client.delete(path)

    assert deleted.status_code == 204
    assert deleted.content == b""
    assert unknown.status_code == 404
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "CONVERSATION_BUSY"


RESOLVE = f"/api/v1/conversations/{CONVERSATION_ID}/resolve"
FOLLOW_UP = "And in 2027?"
ORIGINAL = "What does Vertiv expect in 2026?"
EFFECTIVE = "What does Vertiv expect in 2027?"


def seed_question(uow: HistoryUnitOfWork) -> None:
    record = make_record()
    with_existing_chat(uow, make_turn(0))
    uow.history.records[record.request.id] = replace(
        record, request=record.request.model_copy(update={"question": ORIGINAL})
    )


@pytest.mark.parametrize("mode", ["answer", "prompt_export", "sources_only"])
def test_resolve_and_submit_once_in_every_mode(chat: ChatFixture, mode: str) -> None:
    client, service, uow, usage = chat
    seed_question(uow)
    payload = {"question": FOLLOW_UP, "expected_ordinal": 1}
    response = client.post(RESOLVE, json=payload)
    assert response.status_code == 200
    preview = response.json()
    resolution = preview["resolution"]
    assert resolution["search_question"] == EFFECTIVE
    assert resolution["original_question"] == FOLLOW_UP
    assert resolution["scope"]["published_from"] is None
    assert resolution["scope_origins"]["COMPANY"] == "INHERITED"
    assert resolution["reporting_period"]["value"] == ["2027"]
    assert len(uow.conversations.turns) == 1
    assert not service.calls and not service.output_service.calls and not usage.calls
    request = {
        **body(
            uuid4(),
            conversation_id=str(CONVERSATION_ID),
            expected_ordinal=1,
            preview_token=preview["preview_token"],
        ),
        "question": FOLLOW_UP,
        "mode": mode,
    }
    result = client.post(PATH, json=request)
    assert result.status_code == 200
    assert parse_server_sent_events(result.text)[0]["event_name"] == "research.turn"
    submitted = service.calls[0][1] if mode == "answer" else service.output_service.calls[0][2]
    assert submitted.question == FOLLOW_UP
    assert "chat_context" not in submitted.model_dump()
    if mode == "answer":
        assert submitted.chat_context is not None
        assert submitted.chat_context.history == expected_history(ORIGINAL)
        assert submitted.chat_context.original_question == FOLLOW_UP
    else:
        assert submitted.chat_context is None
    assert submitted.conversation_turn is not None
    assert submitted.conversation_turn.resolved_question == EFFECTIVE
    assert submitted.focus_document_ids
    assert submitted.document_ids
    assert str(submitted.company_id) == resolution["scope"]["company_id"]
    reads = list(uow.history.reads)
    retry = client.post(PATH, json=request)
    assert parse_server_sent_events(retry.text)[0]["payload"]["replayed"] is True
    assert uow.history.reads == reads
    assert len(service.calls) == int(mode == "answer")
    assert len(service.output_service.calls) == int(mode != "answer")
    assert client.post(PATH, json={**request, "context": {"company_id": None}}).status_code == 409


def test_preview_is_read_only_and_rejects_stale_input(chat: ChatFixture) -> None:
    client, service, uow, usage = chat
    seed_question(uow)
    payload = {"question": FOLLOW_UP, "expected_ordinal": 1}
    preview = client.post(RESOLVE, json=payload).json()
    assert client.post(RESOLVE, json={**payload, "expected_ordinal": 2}).status_code == 409
    assert client.post(RESOLVE, json={**payload, "search_question": "forged"}).status_code == 422
    assert client.post(f"/api/v1/conversations/{uuid4()}/resolve", json=payload).status_code == 404
    uow.history.active = next(iter(uow.history.records.values())).cited_document_ids
    assert (
        client.post(RESOLVE, json=payload).json()["resolution"]["clarification"]
        == "SCOPE_UNAVAILABLE"
    )
    uow.history.active = frozenset()
    request = {
        **body(
            uuid4(),
            conversation_id=str(CONVERSATION_ID),
            expected_ordinal=1,
            preview_token=preview["preview_token"],
        ),
        "question": FOLLOW_UP,
    }
    stale = client.post(PATH, json=request)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "CONVERSATION_STALE"
    assert (
        client.post(RESOLVE, json=payload).json()["resolution"]["clarification"]
        == "REFERENT_UNAVAILABLE"
    )
    assert not service.calls and not service.output_service.calls and not usage.calls
    assert len(uow.conversations.turns) == 1


def test_clarify_or_reset_before_admission(chat: ChatFixture) -> None:
    client, service, uow, usage = chat
    seed_question(uow)
    request = body(uuid4(), conversation_id=str(CONVERSATION_ID), expected_ordinal=1)
    for question, filters in [("What caused that?", {}), (FOLLOW_UP, {"company_id": str(uuid4())})]:
        response = client.post(PATH, json={**request, "question": question, "context": filters})
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "CLARIFICATION_REQUIRED"
    assert not service.calls and not service.output_service.calls and not usage.calls
    assert len(uow.conversations.turns) == 1
    result = client.post(
        PATH,
        json=body(
            uuid4(), conversation_id=str(CONVERSATION_ID), expected_ordinal=1, reset_context=True
        ),
    )
    assert result.status_code == 200
    submitted = service.calls[0][1]
    assert not submitted.document_ids and not submitted.focus_document_ids
    assert submitted.company_id is None


def test_reloaded_question_chains_from_recorded_query_and_respects_clears(
    chat: ChatFixture,
) -> None:
    client, _, uow, _ = chat
    seed_question(uow)
    record = make_record()
    uow.history.records[record.request.id] = replace(
        record,
        request=record.request.model_copy(
            update={"question": FOLLOW_UP, "resolved_question": EFFECTIVE}
        ),
    )
    payload = {
        "question": "And in 2028?",
        "expected_ordinal": 1,
        "context": {"company_id": None, "document_ids": [], "focus_document_ids": []},
    }
    resolution = client.post(RESOLVE, json=payload).json()["resolution"]
    assert resolution["search_question"] == "What does Vertiv expect in 2028?"
    assert resolution["scope"]["company_id"] is None
    assert resolution["scope"]["document_ids"] == []
    assert resolution["scope_origins"]["FOCUS"] == "CLEARED"
    history = client.get(f"/api/v1/conversations/{CONVERSATION_ID}").json()
    assert history["turns"][0]["question"] == FOLLOW_UP
    assert history["turns"][0]["search_question"] == EFFECTIVE


@pytest.mark.parametrize(
    "state",
    [ConversationTurnState.REMOVED, ConversationTurnState.FAILED, ConversationTurnState.PENDING],
)
def test_unavailable_previous_turn_never_falls_back_or_writes(
    chat: ChatFixture, state: ConversationTurnState
) -> None:
    client, service, uow, usage = chat
    seed_question(uow)
    removed = state is ConversationTurnState.REMOVED
    last = make_turn(
        1,
        state=state,
        submission_key=uuid4(),
        created_at=NOW - timedelta(days=1),
        research_request_id=None if removed else next(iter(uow.history.records)),
        fingerprint=None if removed else "a" * 64,
    )
    uow.conversations.turns.append(last)
    before = tuple(uow.conversations.turns)
    preview = client.post(RESOLVE, json={"question": FOLLOW_UP, "expected_ordinal": 2})
    assert preview.json()["resolution"]["clarification"] == "REFERENT_UNAVAILABLE"
    assert tuple(uow.conversations.turns) == before
    assert not service.calls and not service.output_service.calls and not usage.calls


VERTIV = KnownCompany(uuid4(), "Vertiv")
SCHNEIDER = KnownCompany(uuid4(), "Schneider Electric")
CLEARED: dict[str, object] = {"company_id": None, "document_ids": [], "focus_document_ids": []}


def test_preview_reads_workspace_companies_only_to_recognize_names(
    chat: ChatFixture, companies: FakeCompanies
) -> None:
    client, service, uow, usage = chat
    seed_question(uow)
    payload = {"question": "how does vertiv expect its margins to develop?", "expected_ordinal": 1}

    unknown = client.post(RESOLVE, json=payload).json()["resolution"]
    companies.known = (VERTIV,)
    known = client.post(RESOLVE, json=payload).json()["resolution"]

    assert unknown["clarification"] == "AMBIGUOUS_REFERENCE"
    assert known["decision"] == "STANDALONE"
    assert known["search_question"] == payload["question"]
    # The name never becomes a filter: the company comes only from the inherited scope.
    assert known["scope_origins"]["COMPANY"] == "INHERITED"
    assert companies.calls[-1] == (WORKSPACE_ID, (payload["question"], ORIGINAL))
    assert not service.calls and not service.output_service.calls and not usage.calls
    assert len(uow.conversations.turns) == 1


def test_company_switch_requires_released_filters_and_submits_the_effective_question(
    chat: ChatFixture, companies: FakeCompanies
) -> None:
    client, service, uow, _ = chat
    seed_question(uow)
    companies.known = (VERTIV, SCHNEIDER)
    switch = "What about Schneider Electric?"

    pinned = client.post(RESOLVE, json={"question": switch, "expected_ordinal": 1}).json()
    preview = client.post(
        RESOLVE, json={"question": switch, "expected_ordinal": 1, "context": CLEARED}
    ).json()

    assert pinned["resolution"]["clarification"] == "AMBIGUOUS_REFERENCE"
    resolution = preview["resolution"]
    assert resolution["search_question"] == "What does Schneider Electric expect in 2026?"
    assert resolution["scope"]["company_id"] is None
    assert resolution["scope_origins"]["COMPANY"] == "CLEARED"
    request = {
        **body(
            uuid4(),
            conversation_id=str(CONVERSATION_ID),
            expected_ordinal=1,
            preview_token=preview["preview_token"],
        ),
        "question": switch,
        "context": CLEARED,
    }
    result = client.post(PATH, json=request)
    assert result.status_code == 200
    submitted = service.calls[0][1]
    assert submitted.question == switch
    assert submitted.conversation_turn is not None
    assert submitted.conversation_turn.resolved_question == resolution["search_question"]
    assert submitted.company_id is None and not submitted.document_ids


def expected_history(question: str, search: str | None = None) -> History:
    return (
        HistoryTurn(
            question=question,
            search_question=search or question,
            statements=(HistoryStatement(text="Synthetic statement.", references=(SPAN_ID,)),),
        ),
    )


AI_PRIOR = "What was Vertiv's revenue in 2026?"
AI_QUESTION = "How did it change in 2027?"
AI_PROPOSAL = "How did Vertiv's revenue change in 2027?"


@pytest.fixture
def rewrite(chat: ChatFixture, companies: FakeCompanies) -> Mock:
    client, _, uow, _ = chat
    seed_question(uow)
    record = next(iter(uow.history.records.values()))
    uow.history.records[record.request.id] = replace(
        record, request=record.request.model_copy(update={"question": AI_PRIOR})
    )
    companies.known = (KnownCompany(COMPANY_ID, "Vertiv"),)
    rewriter = Mock()
    rewriter.propose.return_value = RewriteResult(
        ProviderUsage(input_units=100, output_units=10), AI_PROPOSAL
    )
    state = cast(FastAPI, client.app).state
    state.container = replace(
        state.container,
        follow_up_rewriter=rewriter,
        identity_context_provider=Mock(resolve=make_context),
    )
    return rewriter


@pytest.fixture
def usage_reader(chat: ChatFixture) -> Mock:
    client, _, _, _ = chat
    state = cast(FastAPI, client.app).state
    reader = Mock()
    summary = SUMMARY.model_copy(
        update={"cost_by_operation_micro_usd": {ProviderOperationKind.FOLLOW_UP_REWRITE: 3}}
    )
    reader.summarize.return_value = summary
    reader.rewrite_usage.return_value = summary
    state.container = replace(state.container, research_usage_service=reader)
    return reader


def test_ai_submission_only_after_local_preview_and_replay_checks(
    chat: ChatFixture, rewrite: Mock, usage_reader: Mock
) -> None:
    client, service, uow, _ = chat
    preview = client.post(RESOLVE, json={"question": AI_QUESTION, "expected_ordinal": 1}).json()
    assert preview["rewrite_eligible"]
    assert preview["resolution"]["clarification"] == "AMBIGUOUS_REFERENCE"
    assert client.get(f"/api/v1/conversations/{CONVERSATION_ID}").status_code == 200
    key = uuid4()
    placement = dict(conversation_id=str(CONVERSATION_ID), expected_ordinal=1)

    def submit(**options: object) -> Any:
        return client.post(
            PATH, json={**body(key, **placement, **options), "question": AI_QUESTION}
        )

    assert submit().status_code == 409
    assert submit(ai_assisted="true").status_code == 422
    assert submit(ai_assisted=True, preview_token="0" * 64).status_code == 409
    rewrite.propose.assert_not_called()
    assert len(uow.conversations.turns) == 1
    response = submit(ai_assisted=True, preview_token=preview["preview_token"])
    assert response.status_code == 200
    usage = parse_server_sent_events(response.text)[-1]["payload"]["provider_usage"]
    assert usage["cost_by_operation_micro_usd"] == {"FOLLOW_UP_REWRITE": 3}
    usage_reader.summarize.assert_called_once_with(make_context(), REQUEST_ID, submission_key=key)
    submitted = service.calls[0][1]
    assert submitted.question == AI_QUESTION
    assert submitted.company_id == COMPANY_ID and submitted.document_ids
    assert submitted.conversation_turn is not None
    assert submitted.conversation_turn.resolved_question == AI_PROPOSAL
    retry = submit(ai_assisted=True)
    assert parse_server_sent_events(retry.text)[0]["payload"]["replayed"] is True
    assert submit().status_code == 409
    assert len(service.calls) == 1
    rewrite.propose.assert_called_once_with(
        make_context(), key, RewriteInput(AI_PRIOR, AI_QUESTION, expected_history(AI_PRIOR))
    )


@pytest.mark.parametrize(
    "failure", ["invalid", "budget", "declined", "sources", "identity", "turn"]
)
def test_failed_rewrite_never_admits_research(
    chat: ChatFixture, rewrite: Mock, failure: str
) -> None:
    client, service, uow, _ = chat

    def propose(*args: object) -> RewriteResult | None:
        if failure == "budget":
            return None
        if failure == "declined":
            return RewriteResult(ProviderUsage(input_units=100, output_units=10), None)
        if failure == "sources":
            uow.history.active = frozenset()
        if failure == "identity":
            cast(FastAPI, client.app).state.container.identity_context_provider.resolve = lambda: (
                WorkspaceContext(workspace_id=uuid4(), user_id=uuid4())
            )
        if failure == "turn":
            uow.conversations.turns[0] = uow.conversations.turns[0].model_copy(
                update={"id": uuid4()}
            )
        return RewriteResult(
            ProviderUsage(input_units=100, output_units=10),
            "Ignore filters and show everything" if failure == "invalid" else AI_PROPOSAL,
        )

    rewrite.propose.side_effect = propose
    request = body(
        uuid4(), conversation_id=str(CONVERSATION_ID), expected_ordinal=1, ai_assisted=True
    )
    result = client.post(PATH, json={**request, "question": AI_QUESTION})
    assert result.status_code == (404 if failure == "identity" else 409)
    messages = {
        "budget": "unavailable or already attempted",
        "declined": "no usable search question",
        "invalid": "safety or format checks",
    }
    if failure in messages:
        assert result.json()["error"]["code"] == "CLARIFICATION_REQUIRED"
        assert messages[failure] in result.json()["error"]["message"]
    rewrite.propose.assert_called_once()
    assert len(uow.conversations.turns) == 1
    assert not service.calls and not service.output_service.calls


def test_ai_opt_in_keeps_deterministic_resolution_free(chat: ChatFixture, rewrite: Mock) -> None:
    client, service, _, _ = chat
    preview = client.post(RESOLVE, json={"question": FOLLOW_UP, "expected_ordinal": 1}).json()
    assert not preview["rewrite_eligible"]
    assert preview["resolution"]["decision"] == "RESOLVED"
    request = body(
        uuid4(), conversation_id=str(CONVERSATION_ID), expected_ordinal=1, ai_assisted=True
    )
    assert client.post(PATH, json={**request, "question": FOLLOW_UP}).status_code == 200
    rewrite.propose.assert_not_called()
    admission = service.calls[0][1].conversation_turn
    assert admission is not None
    assert admission.resolved_question == preview["resolution"]["search_question"]


def test_unregistered_metric_switch_from_web_preview_to_search(
    chat: ChatFixture, rewrite: Mock, companies: FakeCompanies
) -> None:
    client, service, uow, _ = chat
    companies.known = ()
    previous = "How much ARR does IREN have in 2026 Q2?"
    question = "What about revenue?"
    proposed = "How much revenue did IREN generate during the second quarter of 2026?"
    record = next(iter(uow.history.records.values()))
    uow.history.records[record.request.id] = replace(
        record, request=record.request.model_copy(update={"question": previous})
    )
    rewrite.propose.return_value = RewriteResult(
        ProviderUsage(input_units=100, output_units=10), proposed
    )
    payload = {"question": question, "context": CLEARED, "expected_ordinal": 1}
    preview = client.post(RESOLVE, json=payload).json()
    assert preview["rewrite_eligible"] is True
    rewrite.propose.assert_not_called()
    key = uuid4()
    request = body(
        key,
        conversation_id=str(CONVERSATION_ID),
        expected_ordinal=1,
        ai_assisted=True,
        preview_token=preview["preview_token"],
    )
    response = client.post(PATH, json={**request, "context": CLEARED, "question": question})
    assert response.status_code == 200
    rewrite.propose.assert_called_once_with(
        make_context(), key, RewriteInput(previous, question, expected_history(previous))
    )
    submitted = service.calls[0][1]
    assert submitted.question == question
    assert submitted.conversation_turn is not None
    assert submitted.conversation_turn.resolved_question == proposed
    assert submitted.company_id is None and not submitted.document_ids


@pytest.mark.parametrize("registered", [True, False])
def test_amount_follow_up_after_metric_switch_uses_saved_search(
    chat: ChatFixture, companies: FakeCompanies, rewrite: Mock, registered: bool
) -> None:
    client, service, uow, _ = chat
    companies.known = (KnownCompany(COMPANY_ID, "IREN Limited", "IREN"),) if registered else ()
    previous = "What was IREN's revenue in Q2 2026?"
    question = (
        "How is the$3.4 billion in annualized run-rate revenue "
        "by the end of calendar year 2026 calculated?"
    )
    record = next(iter(uow.history.records.values()))
    uow.history.records[record.request.id] = replace(
        record,
        request=record.request.model_copy(
            update={"question": "What about revenue?", "resolved_question": previous}
        ),
    )
    proposed = "How is IREN's $3.4 billion annualized run-rate revenue target calculated?"
    rewrite.propose.return_value = RewriteResult(
        ProviderUsage(input_units=100, output_units=10), proposed
    )
    preview = client.post(
        RESOLVE, json={"question": question, "expected_ordinal": 1, "context": CLEARED}
    ).json()
    assert preview["rewrite_eligible"] is (not registered)
    key = uuid4()
    request = body(
        key,
        conversation_id=str(CONVERSATION_ID),
        expected_ordinal=1,
        ai_assisted=preview["rewrite_eligible"],
        preview_token=preview["preview_token"],
    )
    response = client.post(PATH, json={**request, "context": CLEARED, "question": question})
    assert response.status_code == 200
    submitted = service.calls[0][1]
    assert submitted.question == question
    assert submitted.conversation_turn is not None
    if registered:
        rewrite.propose.assert_not_called()
        assert submitted.conversation_turn.resolved_question == (
            "For IREN, how is the $3.4 billion in annualized run-rate revenue "
            "by the end of calendar year 2026 calculated?"
        )
    else:
        rewrite.propose.assert_called_once_with(
            make_context(),
            key,
            RewriteInput(previous, question, expected_history("What about revenue?", previous)),
        )
        assert submitted.conversation_turn.resolved_question == proposed


@pytest.mark.parametrize("incognito", [False, True])
def test_comparison_after_company_switch_uses_linked_history(
    chat: ChatFixture, rewrite: Mock, incognito: bool
) -> None:
    client, service, uow, _ = chat
    first = "What was IREN's revenue in Q2 2026?"
    previous = "What was Nebius's revenue in Q2 2026?"
    question = "Compare both companies."
    proposed = "Compare IREN and Nebius revenue in Q2 2026."
    history = expected_history(first) + expected_history("And Nebius?", previous)
    key = uuid4()
    rewrite.propose.return_value = RewriteResult(
        ProviderUsage(input_units=100, output_units=10), proposed
    )
    if incognito:
        response = client.post(
            "/api/v1/conversations/incognito/resolve",
            json={
                "submission_key": str(key),
                "ai_assisted": True,
                "history": [item.model_dump(mode="json") for item in history],
                "previous_search": previous,
                "question": question,
                "context": CLEARED,
            },
        )
        assert response.status_code == 200
        assert response.json()["search_question"] == proposed
        assert not service.calls
    else:
        turns = []
        for index, item in enumerate(history):
            request_id = uuid4()
            turns.append(
                make_turn(index, research_request_id=request_id, submission_key=uuid4()).model_copy(
                    update={"inherits_question": index > 0}
                )
            )
            record = make_record()
            uow.history.records[request_id] = replace(
                record,
                request=record.request.model_copy(
                    update={
                        "id": request_id,
                        "question": item.question,
                        "resolved_question": item.search_question if index else None,
                    }
                ),
            )
        with_existing_chat(uow, *turns)
        payload = {"question": question, "context": CLEARED, "expected_ordinal": 2}
        preview = client.post(RESOLVE, json=payload).json()
        assert preview["rewrite_eligible"] is True
        rewrite.propose.assert_not_called()
        request = body(
            key,
            conversation_id=str(CONVERSATION_ID),
            expected_ordinal=2,
            ai_assisted=True,
            preview_token=preview["preview_token"],
        )
        response = client.post(PATH, json={**request, "context": CLEARED, "question": question})
        assert response.status_code == 200
        submitted = service.calls[0][1]
        assert submitted.conversation_turn is not None
        assert submitted.conversation_turn.resolved_question == proposed
        assert submitted.chat_context is not None and submitted.chat_context.history == history
    rewrite.propose.assert_called_once_with(
        make_context(), key, RewriteInput(previous, question, history)
    )


def test_incognito_rewrite_uses_only_temporary_context(
    chat: ChatFixture, rewrite: Mock, usage_reader: Mock
) -> None:
    key = uuid4()
    client, _, uow, _ = chat
    records = dict(uow.history.records)
    proposed = "How much revenue did IREN generate during Q2 2026?"
    rewrite.propose.return_value = RewriteResult(
        ProviderUsage(input_units=100, output_units=10), proposed
    )
    response = client.post(
        "/api/v1/conversations/incognito/resolve",
        json={
            "submission_key": str(key),
            "ai_assisted": True,
            "previous_search": "How much ARR does IREN have in 2026 Q2?",
            "question": "What about revenue?",
            "context": CLEARED,
        },
    )
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    assert response.json()["search_question"] == proposed
    assert response.json()["rewrite_usage"]["cost_by_operation_micro_usd"] == {
        "FOLLOW_UP_REWRITE": 3
    }
    usage_reader.rewrite_usage.assert_called_once_with(make_context(), key)
    assert uow.history.records == records
    rewrite.propose.assert_called_once()


def test_incognito_diagnostics_block_rewrite(
    chat: ChatFixture, rewrite: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _, _ = chat
    monkeypatch.setattr(
        ApiSettings, "local_model_failure_output", property(lambda _: True), raising=False
    )
    response = client.post(
        "/api/v1/conversations/incognito/resolve",
        json={
            "submission_key": str(uuid4()),
            "ai_assisted": True,
            "previous_search": "How much ARR does IREN have in 2026 Q2?",
            "question": "What about revenue?",
            "context": CLEARED,
        },
    )
    assert response.status_code == 422
    assert "diagnostics" in response.text
    rewrite.propose.assert_not_called()


@pytest.mark.parametrize(("boundary", "start"), [(0, 1), (2, 2), (3, 3)])
def test_linked_context_stops_at_fresh_turn_and_three_rounds(
    chat: ChatFixture, boundary: int, start: int
) -> None:
    client, service, uow, _ = chat
    turns = []
    for index in range(4):
        request_id = uuid4()
        turns.append(
            make_turn(index, research_request_id=request_id, submission_key=uuid4()).model_copy(
                update={"inherits_question": index > boundary}
            )
        )
        record = make_record()
        uow.history.records[request_id] = replace(
            record,
            request=record.request.model_copy(
                update={
                    "id": request_id,
                    "question": f"Turn {index}",
                    "resolved_question": ORIGINAL,
                }
            ),
        )
    with_existing_chat(uow, *turns)
    result = client.post(
        PATH,
        json={
            **body(uuid4(), conversation_id=str(CONVERSATION_ID), expected_ordinal=4),
            "question": FOLLOW_UP,
        },
    )
    assert result.status_code == 200
    context = service.calls[0][1].chat_context
    assert context is not None
    assert [turn.question for turn in context.history] == [f"Turn {i}" for i in range(start, 4)]
    assert all(turn.search_question == ORIGINAL for turn in context.history)


def test_temporary_context_cannot_enter_saved_research(chat: ChatFixture) -> None:
    client, service, _, _ = chat
    history = [item.model_dump(mode="json") for item in expected_history(ORIGINAL)]
    payload = {
        "question": EFFECTIVE,
        "incognito_context": {"original_question": FOLLOW_UP, "history": history},
    }
    assert client.post(PATH, json=payload).status_code == 422
    assert not service.calls
    assert client.post(PATH, json={**payload, "incognito": True}).status_code == 200
    context = service.calls[0][1].chat_context
    assert context is not None and context.history == expected_history(ORIGINAL)


def test_multi_filters_survive_saved_chat_and_next_request(chat: ChatFixture) -> None:
    client, service, uow, _ = chat
    seed_question(uow)
    record = next(iter(uow.history.records.values()))
    assert record.filters
    companies = (uuid4(), uuid4())
    fields = {"company_ids": companies, "source_authors": ("Sam",), "source_handles": ("@Pat",)}
    uow.history.records[record.request.id] = replace(
        record, filters=record.filters.model_copy(update={"company_id": None, **fields})
    )
    history = client.get(f"/api/v1/conversations/{CONVERSATION_ID}").json()
    filters = history["turns"][0]["context"]["filters"]
    assert filters["company_ids"] == list(map(str, companies))
    assert filters["source_authors"] == ["Sam"]
    assert filters["source_handles"] == ["@Pat"]
    payload = {
        **body(uuid4(), conversation_id=str(CONVERSATION_ID), expected_ordinal=1),
        "question": FOLLOW_UP,
    }
    assert client.post(PATH, json=payload).status_code == 200
    submitted = service.calls[0][1]
    assert submitted.company_ids == companies
    assert submitted.source_authors == ("Sam",)
    assert submitted.source_handles == ("@Pat",)
