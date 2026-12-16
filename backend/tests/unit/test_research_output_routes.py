"""The research endpoint's prompt-export and sources-only modes over the shared context."""

import asyncio
import json
from collections.abc import Callable, Iterator
from io import StringIO
from pathlib import Path
from typing import Any, Literal, cast
from unittest.mock import Mock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy.exc import SQLAlchemyError

from investment_research.api.contracts import (
    ResearchPromptExportEvent,
    ResearchSourcesEvent,
    RetrievalUsage,
    RetrievalUsageStatus,
)
from investment_research.api.dependencies import (
    get_answer_research_request_service,
    get_workspace_context,
)
from investment_research.api.routes.research import stream_research_output_events
from investment_research.infrastructure.logging import configure_logging
from investment_research.infrastructure.operations.opentelemetry import OpenTelemetryOperationTracer
from investment_research.main import create_app
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import ReadResearchUsageService
from investment_research.modules.operations.domain import ResearchUsageSummary
from investment_research.modules.research.application import AnswerResearchRequestService
from investment_research.modules.research.contracts import (
    ExactAnswerRequest,
    ResearchContextFallback,
    ResearchContextSummary,
    ResearchOutputMode,
    ResearchProgressStage,
    ResearchPromptExport,
    ResearchRetrievalInput,
    ResearchSourceHit,
)
from investment_research.modules.research.errors import ResearchSourceIneligibleError
from investment_research.modules.research.retrieval import RetrieveResearchService
from investment_research.modules.search.domain import RetrievalOrigin
from investment_research.settings import ApiSettings
from tests.unit.test_research_output import Harness
from tests.unit.test_research_routes import (
    LOCAL_DATABASE_URL,
    LOCAL_REDIS_URL,
    QUESTION,
    REQUEST_ID,
    WORKSPACE_ID,
    FakeAnswerResearchRequestService,
    make_context,
    parse_server_sent_events,
)
from tests.unit.test_validated_answer_generation import SOURCE_TEXT
from tests.unit.test_validated_answer_generation import make_context as make_harness_context

HIT_TEXT = "Synthetic private passage: FY2025 revenue was $184.2 million."
HIT_TITLE = "Synthetic private annual report"
USAGE = ResearchUsageSummary(
    generation_model=None,
    input_tokens=12,
    output_tokens=0,
    estimated_cost_micro_usd=3,
    conservative_cost_micro_usd=9,
    unknown_usage_attempts=1,
)


def make_summary() -> ResearchContextSummary:
    return ResearchContextSummary(
        research_request_id=REQUEST_ID,
        sources=(
            ResearchSourceHit(
                rank=1,
                retrieval_candidate_id=UUID(int=21),
                chunk_id=UUID(int=22),
                document_id=UUID(int=23),
                document_version_id=UUID(int=24),
                structure_block_id=UUID(int=25),
                source_locator_kind=SourceLocatorKind.PDF_PAGE,
                page_number=3,
                text=HIT_TEXT,
                document_title=HIT_TITLE,
                origin=RetrievalOrigin.LEXICAL,
            ),
        ),
        trimmed_source_count=0,
        fallback_reasons=(ResearchContextFallback.LUNA_RERANKING_UNAVAILABLE,),
    )


def make_export() -> ResearchPromptExport:
    return ResearchPromptExport(
        context=make_summary(),
        exact_api_request=ExactAnswerRequest(
            provider="openai", api="responses", body={"model": "synthetic", "input": HIT_TEXT}
        ),
        exact_api_request_estimated_tokens=20,
        chat_prompt=f"# Research question\n\n{QUESTION}\n\n{HIT_TEXT}",
        chat_prompt_version="chat-ready-research-prompt-v1",
        chat_prompt_estimated_tokens=30,
    )


class FakeOutputService:
    """Record trusted input and return or raise the configured output."""

    def __init__(self) -> None:
        self.error: Exception | None = None
        self.calls: list[tuple[str, WorkspaceContext, ResearchRetrievalInput]] = []

    def _record(
        self,
        name: str,
        context: WorkspaceContext,
        retrieval_input: ResearchRetrievalInput,
        progress: Callable[[UUID, ResearchProgressStage], None] | None,
    ) -> None:
        self.calls.append((name, context, retrieval_input))
        if progress is not None:
            progress(REQUEST_ID, "SEARCHING_SOURCES")
        if self.error is not None:
            raise self.error

    def export_prompt(
        self,
        context: WorkspaceContext,
        retrieval_input: ResearchRetrievalInput,
        *,
        progress: Callable[[UUID, ResearchProgressStage], None] | None = None,
    ) -> ResearchPromptExport:
        self._record("export_prompt", context, retrieval_input, progress)
        return make_export()

    def sources_only(
        self,
        context: WorkspaceContext,
        retrieval_input: ResearchRetrievalInput,
        *,
        progress: Callable[[UUID, ResearchProgressStage], None] | None = None,
    ) -> ResearchContextSummary:
        self._record("sources_only", context, retrieval_input, progress)
        return make_summary()


class FakeResearchService(FakeAnswerResearchRequestService):
    def __init__(self) -> None:
        super().__init__()
        self.output_service = FakeOutputService()


@pytest.fixture
def output_client(tmp_path: Path) -> Iterator[tuple[TestClient, FakeResearchService]]:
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
    fake_service = FakeResearchService()
    application.dependency_overrides[get_answer_research_request_service] = lambda: cast(
        AnswerResearchRequestService, fake_service
    )
    application.dependency_overrides[get_workspace_context] = make_context
    with TestClient(application) as client:
        yield client, fake_service


@pytest.mark.parametrize(
    ("mode", "method", "terminal"),
    [
        ("sources_only", "sources_only", "research.sources"),
        ("prompt_export", "export_prompt", "research.prompt_export"),
    ],
)
def test_output_modes_stream_progress_and_one_terminal_event_without_answering(
    output_client: tuple[TestClient, FakeResearchService], mode: str, method: str, terminal: str
) -> None:
    client, service = output_client

    response = client.post("/api/v1/research-requests", json={"question": QUESTION, "mode": mode})

    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store, no-transform"
    events = parse_server_sent_events(response.text)
    assert [event["event_name"] for event in events] == ["research.progress", terminal]
    assert service.calls == []
    assert service.output_service.calls == [
        (method, make_context(), ResearchRetrievalInput(question=QUESTION))
    ]
    payload = events[-1]["payload"]
    assert payload["research_request_id"] == str(REQUEST_ID)
    assert payload["skipped_steps"] == ["ANSWER_GENERATION", "EVIDENCE_VALIDATION"]
    # The test runtime has no usage ledger, so costs are unknown rather than zero.
    assert payload["retrieval_usage"] == {"status": "UNAVAILABLE", "summary": None}
    for name in ("answer.statement", "answer.citation", "answer.completed", "research.context"):
        assert name not in response.text


def test_sources_event_carries_rank_text_title_page_date_and_origin(
    output_client: tuple[TestClient, FakeResearchService],
) -> None:
    client, _ = output_client

    response = client.post(
        "/api/v1/research-requests", json={"question": QUESTION, "mode": "sources_only"}
    )

    event = ResearchSourcesEvent.model_validate(
        parse_server_sent_events(response.text)[-1]["payload"]
    )
    assert event.context == make_summary()


def test_prompt_export_event_carries_exact_request_chat_prompt_and_estimates(
    output_client: tuple[TestClient, FakeResearchService],
) -> None:
    client, _ = output_client

    response = client.post(
        "/api/v1/research-requests", json={"question": QUESTION, "mode": "prompt_export"}
    )

    event = ResearchPromptExportEvent.model_validate(
        parse_server_sent_events(response.text)[-1]["payload"]
    )
    assert event.export == make_export()
    assert "authorization" not in response.text.lower()


def test_explicit_answer_mode_keeps_the_existing_answer_stream(
    output_client: tuple[TestClient, FakeResearchService],
) -> None:
    client, service = output_client

    default = client.post("/api/v1/research-requests", json={"question": QUESTION})
    explicit = client.post(
        "/api/v1/research-requests", json={"question": QUESTION, "mode": "answer"}
    )

    assert default.text == explicit.text
    assert parse_server_sent_events(explicit.text)[-1]["event_name"] == "answer.completed"
    assert len(service.calls) == 2
    assert service.output_service.calls == []


@pytest.mark.parametrize(
    "body",
    [
        {"question": QUESTION, "mode": "unknown"},
        {"question": QUESTION, "mode": "sources_only", "workspace_id": str(WORKSPACE_ID)},
        {"question": QUESTION, "mode": "prompt_export", "rerank_with_luna": True},
    ],
    ids=["unknown-mode", "client-workspace", "unavailable-luna"],
)
def test_invalid_output_requests_are_rejected_before_any_research(
    output_client: tuple[TestClient, FakeResearchService], body: dict[str, Any]
) -> None:
    client, service = output_client

    response = client.post("/api/v1/research-requests", json=body)

    assert response.status_code == 422
    assert service.calls == []
    assert service.output_service.calls == []


@pytest.mark.parametrize(
    ("error", "code", "retriable"),
    [
        (ResearchSourceIneligibleError(HIT_TEXT), "CONFLICT", True),
        (SQLAlchemyError(HIT_TEXT), "INTERNAL_ERROR", False),
        (ValueError(HIT_TEXT), "INTERNAL_ERROR", False),
    ],
)
def test_output_failures_end_in_one_safe_event_and_log_no_content(
    output_client: tuple[TestClient, FakeResearchService],
    error: Exception,
    code: str,
    retriable: bool,
) -> None:
    client, service = output_client
    service.output_service.error = error
    log_stream = StringIO()
    configure_logging(process_name="api", level="INFO", stream=log_stream)

    response = client.post(
        "/api/v1/research-requests", json={"question": QUESTION, "mode": "prompt_export"}
    )

    events = parse_server_sent_events(response.text)
    assert [event["event_name"] for event in events] == ["research.progress", "research.failed"]
    failure = events[-1]["payload"]
    assert failure["research_request_id"] == str(REQUEST_ID)
    assert (failure["error"]["code"], failure["retriable"]) == (code, retriable)
    for content in (response.text, log_stream.getvalue()):
        assert HIT_TEXT not in content
        assert QUESTION not in content


def collect_output_events(
    service: AnswerResearchRequestService,
    context: WorkspaceContext,
    retrieval_input: ResearchRetrievalInput,
    mode: Literal[ResearchOutputMode.PROMPT_EXPORT, ResearchOutputMode.SOURCES_ONLY],
    usage_service: ReadResearchUsageService | None,
) -> list[dict[str, Any]]:
    async def collect() -> str:
        return "".join(
            [
                frame.decode()
                async for frame in stream_research_output_events(
                    service,
                    context,
                    retrieval_input,
                    None,
                    mode=mode,
                    usage_service=usage_service,
                )
            ]
        )

    return parse_server_sent_events(asyncio.run(collect()))


@pytest.mark.parametrize(
    ("summary", "error", "expected"),
    [
        (USAGE, None, RetrievalUsage(status=RetrievalUsageStatus.RECORDED, summary=USAGE)),
        (None, None, RetrievalUsage(status=RetrievalUsageStatus.NONE_RECORDED)),
        (
            None,
            SQLAlchemyError("synthetic"),
            RetrievalUsage(status=RetrievalUsageStatus.UNAVAILABLE),
        ),
    ],
    ids=["recorded", "none-recorded", "read-failed"],
)
def test_retrieval_usage_is_scoped_to_the_request_and_unknown_is_never_zero(
    summary: ResearchUsageSummary | None,
    error: Exception | None,
    expected: RetrievalUsage,
) -> None:
    service = FakeResearchService()
    usage_service = Mock(spec=ReadResearchUsageService)
    usage_service.summarize.return_value = summary
    usage_service.summarize.side_effect = error

    events = collect_output_events(
        cast(AnswerResearchRequestService, service),
        make_context(),
        ResearchRetrievalInput(question=QUESTION),
        ResearchOutputMode.SOURCES_ONLY,
        usage_service,
    )

    assert RetrievalUsage.model_validate(events[-1]["payload"]["retrieval_usage"]) == expected
    usage_service.summarize.assert_called_once_with(make_context(), REQUEST_ID)


def test_usage_summary_is_present_exactly_when_recorded() -> None:
    with pytest.raises(ValueError, match="exactly when usage is recorded"):
        RetrievalUsage(status=RetrievalUsageStatus.UNAVAILABLE, summary=USAGE)
    with pytest.raises(ValueError, match="exactly when usage is recorded"):
        RetrievalUsage(status=RetrievalUsageStatus.RECORDED)


def test_terminal_event_rejects_a_context_from_another_request() -> None:
    with pytest.raises(ValueError, match="another research request"):
        ResearchSourcesEvent(
            research_request_id=UUID(int=999),
            context=make_summary(),
            retrieval_usage=RetrievalUsage(status=RetrievalUsageStatus.NONE_RECORDED),
        )


@pytest.mark.parametrize(
    "mode", [ResearchOutputMode.SOURCES_ONLY, ResearchOutputMode.PROMPT_EXPORT]
)
def test_real_output_stream_makes_no_answer_or_evidence_call_and_traces_no_content(
    mode: Literal[ResearchOutputMode.PROMPT_EXPORT, ResearchOutputMode.SOURCES_ONLY],
) -> None:
    harness = Harness()
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    service = AnswerResearchRequestService(
        retrieval_service=cast(RetrieveResearchService, harness.retrieval),
        generation_service=harness.service,
        tracer=OpenTelemetryOperationTracer(provider.get_tracer("test.output"), provider=provider),
    )
    usage_service = Mock(spec=ReadResearchUsageService)
    usage_service.summarize.return_value = None
    log_stream = StringIO()
    configure_logging(process_name="api", level="DEBUG", stream=log_stream)

    events = collect_output_events(
        service, make_harness_context(), harness.input, mode, usage_service
    )

    request_id = harness.retrieval.result.request.id
    terminal = events[-1]
    assert terminal["event_name"] == (
        "research.sources" if mode is ResearchOutputMode.SOURCES_ONLY else "research.prompt_export"
    )
    assert terminal["payload"]["research_request_id"] == str(request_id)
    assert SOURCE_TEXT in json.dumps(terminal["payload"])
    harness.assert_no_answer_or_evidence_work()
    usage_service.summarize.assert_called_once_with(make_harness_context(), request_id)
    spans = exporter.get_finished_spans()
    assert [span.name for span in spans] == [
        "research.sources_only"
        if mode is ResearchOutputMode.SOURCES_ONLY
        else "research.prompt_export"
    ]
    attributes = dict(spans[0].attributes or {})
    assert attributes["research.request.id"] == str(request_id)
    assert attributes["chunk.count"] == 1
    assert attributes["outcome"] == "completed"
    traced = json.dumps({key: str(value) for key, value in attributes.items()})
    for content in (traced, log_stream.getvalue()):
        assert SOURCE_TEXT not in content
        assert harness.input.question not in content


@pytest.mark.parametrize("mode", ["answer", "sources_only", "prompt_export"])
def test_focus_forwarded_without_narrowing_archive(
    output_client: tuple[TestClient, FakeResearchService], mode: str
) -> None:
    client, service = output_client
    doc = UUID(int=7)
    response = client.post(
        "/api/v1/research-requests",
        json={"question": QUESTION, "mode": mode, "context": {"focus_document_ids": [str(doc)]}},
    )
    assert response.status_code == 200
    request = service.calls[0][1] if mode == "answer" else service.output_service.calls[0][2]
    assert request.focus_document_ids == (doc,)
    assert request.document_ids == ()


@pytest.mark.parametrize("ids", [[1, 1], [1, 2, 3, 4], [5]])
def test_bad_focus_never_starts_stream(
    output_client: tuple[TestClient, FakeResearchService], ids: list[int]
) -> None:
    client, service = output_client
    response = client.post(
        "/api/v1/research-requests",
        json={
            "question": QUESTION,
            "context": {
                "focus_document_ids": [str(UUID(int=i)) for i in ids],
                "document_ids": [str(UUID(int=i)) for i in range(1, 5)],
            },
        },
    )
    assert response.status_code == 422
    assert not service.calls and not service.output_service.calls
