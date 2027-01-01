"""Unit tests for the validated research HTTP and SSE boundary."""

import asyncio
import json
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import StringIO
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from sqlalchemy.exc import SQLAlchemyError

from investment_research.api.dependencies import (
    get_answer_research_request_service,
    get_workspace_context,
)
from investment_research.api.routes.research import stream_research_events
from investment_research.infrastructure.logging import configure_logging
from investment_research.infrastructure.operations.opentelemetry import OpenTelemetryOperationTracer
from investment_research.main import create_app
from investment_research.modules.companies.application import CompanyService
from investment_research.modules.companies.contracts import CompanyListPage, CompanyListQuery
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.evidence.contracts import (
    EvidenceValidationDecision,
    ValidationFinding,
)
from investment_research.modules.evidence.domain import (
    AnswerValidation,
    EvidenceRelationship,
    EvidenceSpan,
    StatementEvidence,
    ValidationRule,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import (
    ExecuteProviderOperationService,
    FinalizeProviderOperationService,
    ProviderCostPolicy,
    ProviderOperationAttempt,
    ReadResearchUsageService,
    ReserveProviderOperationService,
)
from investment_research.modules.operations.domain import (
    ProviderOperationErrorCode,
    ProviderOperationKind,
    ProviderUsage,
    ResearchUsageSummary,
)
from investment_research.modules.research.answer_validation import (
    RejectionDiagnostic,
)
from investment_research.modules.research.application import (
    AnswerResearchRequestService,
    ResearchProviderUnavailableError,
    RetrieveResearchService,
)
from investment_research.modules.research.citable_unit_contracts import (
    CitableUnitLimitDetails,
    CitableUnitLimitError,
)
from investment_research.modules.research.contracts import (
    AnswerGenerationInput,
    AnswerGenerationSource,
    QueryDecompositionMode,
    ResearchContext,
    ResearchModel,
    ResearchProgressStage,
    ResearchRetrievalInput,
    ResearchRetrievalResult,
    UnvalidatedEvidenceReference,
    UnvalidatedGeneratedAnswer,
    UnvalidatedGeneratedStatement,
    ValidatedAnswerResult,
)
from investment_research.modules.research.domain import (
    Answer,
    AnswerState,
    AnswerStatement,
    CoverageStatus,
    StatementSupportStatus,
    StatementType,
)
from investment_research.modules.research.ports import AnswerGenerationProviderTransientError
from investment_research.settings import ApiSettings
from tests.research_fakes import (
    make_retrieval_result,
    mock_generation_service,
)
from tests.unit.test_evidence_resolution import make_service as make_citation_service
from tests.unit.test_evidence_resolution import make_source as make_citation_source

USER_ID = UUID("00000000-0000-4000-8000-000000000001")
WORKSPACE_ID = UUID("00000000-0000-4000-8000-000000000002")
REQUEST_ID = UUID("10000000-0000-4000-8000-000000000001")
RUN_ID = UUID("10000000-0000-4000-8000-000000000002")
ANSWER_ID = UUID("10000000-0000-4000-8000-000000000003")
STATEMENT_ID = UUID("10000000-0000-4000-8000-000000000004")
SPAN_ID = UUID("10000000-0000-4000-8000-000000000005")
RELATIONSHIP_ID = UUID("10000000-0000-4000-8000-000000000006")
VALIDATION_ID = UUID("10000000-0000-4000-8000-000000000007")
DOCUMENT_ID = UUID("10000000-0000-4000-8000-000000000008")
VERSION_ID = UUID("10000000-0000-4000-8000-000000000009")
BLOCK_ID = UUID("10000000-0000-4000-8000-000000000010")
CREATED_AT = datetime(2026, 2, 20, 12, tzinfo=UTC)
COMPLETED_AT = CREATED_AT + timedelta(seconds=1)
QUESTION = "What was Northstar Grid Analytics' FY2025 revenue?"
STATEMENT = "Northstar Grid Analytics reported FY2025 revenue of $184.2 million."
EVIDENCE_TEXT = "FY2025 revenue was $184.2 million."
INSUFFICIENT_MESSAGE = "The archive does not contain sufficient evidence."
LOCAL_DATABASE_URL = "postgresql+psycopg://test-user:test-password@127.0.0.1:5432/test-database"
LOCAL_REDIS_URL = "redis://:synthetic-secret@127.0.0.1:6379/0"


class FakeAnswerResearchRequestService:
    """Return one configured terminal result and record trusted application input."""

    def __init__(self) -> None:
        self.result = make_result()
        self.error: Exception | None = None
        self.progress_stages: tuple[ResearchProgressStage, ...] = ()
        self.selected_context: AnswerGenerationInput | None = None
        self.rejection: tuple[UnvalidatedGeneratedAnswer, EvidenceValidationDecision] | None = None
        self.calls: list[tuple[WorkspaceContext, ResearchRetrievalInput]] = []
        self.model_services: dict[tuple[ResearchModel, ResearchModel], object] | None = None
        self.retrieval_service = SimpleNamespace(
            query_decomposition_enabled=False,
            luna_reranking_enabled=False,
            luna_usage=lambda _: None,
        )

    def answer(
        self,
        context: WorkspaceContext,
        retrieval_input: ResearchRetrievalInput,
        *,
        progress: Callable[[UUID, ResearchProgressStage], None] | None = None,
        on_context: Callable[[AnswerGenerationInput], None] | None = None,
        on_rejection: RejectionDiagnostic | None = None,
    ) -> ValidatedAnswerResult:
        """Record the call before returning or raising the configured outcome."""

        self.calls.append((context, retrieval_input))
        if on_context is not None and self.selected_context is not None:
            on_context(self.selected_context)
        if progress is not None:
            for stage in self.progress_stages:
                progress(REQUEST_ID, stage)
        if self.error is not None:
            raise self.error
        if on_rejection is not None and self.rejection is not None:
            on_rejection(*self.rejection)
        return self.result


def make_context() -> WorkspaceContext:
    """Return the trusted server-owned workspace used by route tests."""

    return WorkspaceContext(user_id=USER_ID, workspace_id=WORKSPACE_ID)


def make_result(*, state: AnswerState = AnswerState.STREAMED) -> ValidatedAnswerResult:
    """Build one valid terminal aggregate for the selected public outcome."""

    if state is AnswerState.STREAMED:
        coverage = CoverageStatus.COMPLETE
        rendered_text = STATEMENT
    elif state is AnswerState.INSUFFICIENT:
        coverage = CoverageStatus.INSUFFICIENT
        rendered_text = INSUFFICIENT_MESSAGE
    else:
        coverage = None
        rendered_text = None

    answer = Answer(
        id=ANSWER_ID,
        workspace_id=WORKSPACE_ID,
        research_request_id=REQUEST_ID,
        retrieval_run_id=RUN_ID,
        version_number=1,
        state=state,
        coverage_status=coverage,
        generator_version="deterministic-fixture-v1",
        generation_config_version="m0.0-generation-v1",
        prompt_version="m0.0-prompt-v1",
        rendered_text=rendered_text,
        created_at=CREATED_AT,
        completed_at=COMPLETED_AT,
    )
    validation = AnswerValidation(
        id=VALIDATION_ID,
        workspace_id=WORKSPACE_ID,
        answer_id=ANSWER_ID,
        rule=ValidationRule.COVERAGE,
        passed=state is not AnswerState.REJECTED,
        reason="private validation detail" if state is AnswerState.REJECTED else None,
        validation_config_version="m0.0-evidence-v1",
        validated_at=COMPLETED_AT,
    )
    if state is not AnswerState.STREAMED:
        return ValidatedAnswerResult(
            answer=answer,
            statements=(),
            evidence_spans=(),
            statement_evidence=(),
            validations=(validation,),
        )

    statement = AnswerStatement(
        id=STATEMENT_ID,
        workspace_id=WORKSPACE_ID,
        answer_id=ANSWER_ID,
        ordinal=0,
        text=STATEMENT,
        statement_type=StatementType.ARCHIVE_DERIVED,
        support_status=StatementSupportStatus.VALIDATED,
        created_at=COMPLETED_AT,
    )
    span = EvidenceSpan(
        id=SPAN_ID,
        workspace_id=WORKSPACE_ID,
        document_version_id=VERSION_ID,
        structure_block_id=BLOCK_ID,
        source_locator_kind=SourceLocatorKind.PDF_PAGE,
        page_number=2,
        source_start_character=None,
        source_end_character=None,
        start_character=0,
        end_character=len(EVIDENCE_TEXT),
        exact_text=EVIDENCE_TEXT,
        text_sha256=sha256(EVIDENCE_TEXT.encode()).hexdigest(),
        created_at=COMPLETED_AT,
    )
    relationship = StatementEvidence(
        id=RELATIONSHIP_ID,
        workspace_id=WORKSPACE_ID,
        answer_statement_id=STATEMENT_ID,
        evidence_span_id=SPAN_ID,
        relationship=EvidenceRelationship.SUPPORTS,
        display_order=0,
        created_at=COMPLETED_AT,
    )
    return ValidatedAnswerResult(
        answer=answer,
        statements=(statement,),
        evidence_spans=(span,),
        statement_evidence=(relationship,),
        validations=(validation,),
    )


def parse_server_sent_events(body: str) -> list[dict[str, Any]]:
    """Decode the simple event and JSON data fields emitted by the route."""

    decoded: list[dict[str, Any]] = []
    for frame in body.strip().split("\n\n"):
        lines = frame.splitlines()
        event_name = lines[0].removeprefix("event: ")
        payload = json.loads(lines[1].removeprefix("data: "))
        decoded.append({"event_name": event_name, "payload": payload})
    return decoded


@pytest.mark.parametrize("state", [AnswerState.STREAMED, AnswerState.INSUFFICIENT])
@pytest.mark.parametrize("available", [True, False])
def test_research_terminal_usage_is_scoped_and_best_effort(
    state: AnswerState, available: bool
) -> None:
    service = FakeAnswerResearchRequestService()
    service.result = make_result(state=state)
    usage_service = Mock(spec=ReadResearchUsageService)
    usage = ResearchUsageSummary(
        generation_model="gpt-6.2-sol",
        input_tokens=130,
        output_tokens=0,
        estimated_cost_micro_usd=7,
        conservative_cost_micro_usd=20,
        unknown_usage_attempts=1,
    )
    usage_service.summarize.return_value = usage
    if not available:
        usage_service.summarize.side_effect = SQLAlchemyError("synthetic usage read failure")

    async def collect() -> str:
        return "".join(
            [
                frame.decode()
                async for frame in stream_research_events(
                    cast(AnswerResearchRequestService, service),
                    make_context(),
                    ResearchRetrievalInput(question=QUESTION),
                    None,
                    usage_service=usage_service,
                )
            ]
        )

    events = parse_server_sent_events(asyncio.run(collect()))
    expected_event = "answer.completed" if state is AnswerState.STREAMED else "answer.insufficient"
    assert events[-1]["event_name"] == expected_event
    assert events[-1]["payload"].get("provider_usage") == (
        usage.model_dump() if available else None
    )
    assert all("provider_usage" not in event["payload"] for event in events[:-1])
    usage_service.summarize.assert_called_once_with(make_context(), REQUEST_ID)


def test_temporary_answer_uses_its_in_memory_completion_time() -> None:
    service = FakeAnswerResearchRequestService()
    result = make_result(state=AnswerState.INSUFFICIENT)
    service.result = result
    usage_service = Mock(spec=ReadResearchUsageService)
    usage_service.summarize.return_value = None

    async def collect() -> list[bytes]:
        return [
            frame
            async for frame in stream_research_events(
                cast(AnswerResearchRequestService, service),
                make_context(),
                ResearchRetrievalInput(question=QUESTION, incognito=True),
                None,
                usage_service=usage_service,
            )
        ]

    assert asyncio.run(collect())
    assert result.answer.completed_at is not None
    usage_service.summarize.assert_called_once_with(
        make_context(), REQUEST_ID, temporary_end=result.answer.completed_at
    )


@pytest.fixture
def research_client(
    tmp_path: Path,
) -> Iterator[tuple[TestClient, FakeAnswerResearchRequestService]]:
    """Run the real route with controlled service and workspace dependencies."""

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
    fake_service = FakeAnswerResearchRequestService()
    application.dependency_overrides[get_answer_research_request_service] = lambda: cast(
        AnswerResearchRequestService,
        fake_service,
    )
    application.dependency_overrides[get_workspace_context] = make_context

    with TestClient(application) as client:
        yield client, fake_service


def test_spelling_preview_uses_workspace_context_without_starting_research(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def list_companies(
        _service: CompanyService, context: WorkspaceContext, query: CompanyListQuery
    ) -> CompanyListPage:
        assert context == make_context()
        assert query.normalized_query == "reveneu"
        return CompanyListPage(items=(), next_cursor=None)

    monkeypatch.setattr(CompanyService, "list_companies", list_companies)
    client, service = research_client
    path = "/api/v1/research-requests/spelling-suggestion"

    response = client.post(path, json={"question": "  What was reveneu?"})
    assert response.status_code == 200
    assert response.json() == {"edits": [{"start": 11, "end": 18, "replacement": "revenue"}]}
    assert client.post(path, json={"question": "x" * 2_001}).status_code == 422
    assert (
        client.post(
            path, json={"question": QUESTION, "workspace_id": str(WORKSPACE_ID)}
        ).status_code
        == 422
    )
    assert service.calls == []


@pytest.mark.parametrize("fails", [False, True])
def test_research_route_exposes_selected_context_separately_from_answer(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService], fails: bool
) -> None:
    client, service = research_client
    service.selected_context = AnswerGenerationInput(
        research_request_id=REQUEST_ID,
        question=QUESTION,
        sources=(
            AnswerGenerationSource(
                retrieval_candidate_id=RUN_ID,
                chunk_id=BLOCK_ID,
                document_id=DOCUMENT_ID,
                document_version_id=VERSION_ID,
                structure_block_id=BLOCK_ID,
                source_locator_kind=SourceLocatorKind.PDF_PAGE,
                page_number=2,
                text=EVIDENCE_TEXT,
            ),
        ),
    )
    if fails:
        service.error = ResearchProviderUnavailableError(REQUEST_ID, retriable=True)

    response = client.post("/api/v1/research-requests", json={"question": QUESTION})

    events = parse_server_sent_events(response.text)
    assert events[0]["event_name"] == "research.context"
    assert events[0]["payload"]["sources"] == [
        service.selected_context.sources[0].model_dump(mode="json")
    ]
    assert events[-1]["event_name"] == ("research.failed" if fails else "answer.completed")
    assert "workspace_id" not in events[0]["payload"]
    assert "question" not in events[0]["payload"]
    if fails:
        assert not any(event["event_name"] == "answer.statement" for event in events)


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize(("rejected", "partial"), [(False, False), (True, False), (False, True)])
def test_rejection_details_are_visible_for_rejected_source_id_answers(
    enabled: bool,
    rejected: bool,
    partial: bool,
) -> None:
    service = FakeAnswerResearchRequestService()
    service.result = make_result(state=AnswerState.REJECTED if rejected else AnswerState.STREAMED)
    if partial:
        service.result = service.result.model_copy(
            update={
                "answer": service.result.answer.model_copy(
                    update={"coverage_status": CoverageStatus.PARTIAL}
                )
            }
        )
    source = AnswerGenerationSource(
        retrieval_candidate_id=RUN_ID,
        chunk_id=BLOCK_ID,
        document_id=DOCUMENT_ID,
        document_version_id=VERSION_ID,
        structure_block_id=BLOCK_ID,
        source_locator_kind=SourceLocatorKind.PDF_PAGE,
        page_number=2,
        text=EVIDENCE_TEXT,
    )
    service.selected_context = AnswerGenerationInput(
        research_request_id=REQUEST_ID, question=QUESTION, sources=(source,)
    )
    rejected_text = "An unsupported statement." if partial else STATEMENT
    service.rejection = (
        UnvalidatedGeneratedAnswer(
            coverage_status=CoverageStatus.COMPLETE,
            rendered_text=STATEMENT,
            statements=(
                UnvalidatedGeneratedStatement(
                    text=rejected_text,
                    evidence=(
                        UnvalidatedEvidenceReference(
                            retrieval_candidate_id=RUN_ID,
                            start_character=0,
                            end_character=len(EVIDENCE_TEXT),
                            exact_text=EVIDENCE_TEXT,
                        ),
                    ),
                ),
            ),
        ),
        EvidenceValidationDecision(
            accepted=False,
            coverage_status=None,
            statements=(),
            findings=(
                ValidationFinding(
                    rule=ValidationRule.STATEMENT_SUPPORT,
                    statement_ordinal=0,
                    passed=False,
                    reason="Claim is not fully supported.",
                    support_reason="The passage omits the claimed quantity.",
                ),
            ),
        ),
    )

    async def collect() -> str:
        frames = [
            frame.decode()
            async for frame in stream_research_events(
                cast(AnswerResearchRequestService, service),
                make_context(),
                ResearchRetrievalInput(question=QUESTION),
                None,
                rejection_details_enabled=enabled,
            )
        ]
        return "".join(frames)

    events = parse_server_sent_events(asyncio.run(collect()))
    terminal = events[-1]["payload"]
    if partial:
        assert events[-1]["event_name"] == "answer.completed"
        assert terminal["coverage"] == "PARTIAL"
        assert [e["payload"]["text"] for e in events if e["event_name"] == "answer.statement"] == [
            STATEMENT
        ]
        assert sum(e["event_name"] == "answer.citation" for e in events) == 1
    if enabled and (rejected or partial):
        assert terminal["diagnostic"]["unvalidated"] is True
        assert terminal["diagnostic"]["findings"][0]["support_reason"] == (
            "The passage omits the claimed quantity."
        )
        assert terminal["diagnostic"]["statements"][0]["text"] == rejected_text
        assert terminal["diagnostic"]["statements"][0]["evidence"][0]["end_character"] == len(
            EVIDENCE_TEXT
        )
        if rejected:
            assert not any(event["event_name"] == "answer.statement" for event in events)
    else:
        assert "diagnostic" not in terminal


@pytest.mark.parametrize("retrieval_rank", [None, 8])
def test_research_route_streams_only_validated_statement_and_citation(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
    retrieval_rank: int | None,
) -> None:
    client, service = research_client
    if retrieval_rank is not None:
        service.result = service.result.model_copy(
            update={"citation_context_ranks": {RELATIONSHIP_ID: retrieval_rank}}
        )

    response = client.post(
        "/api/v1/research-requests",
        json={"question": QUESTION, "context": {"document_ids": [str(DOCUMENT_ID)]}},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "private, no-store, no-transform"
    assert response.headers["x-content-type-options"] == "nosniff"
    events = parse_server_sent_events(response.text)
    assert [event["event_name"] for event in events] == [
        "answer.statement",
        "answer.citation",
        "answer.completed",
    ]
    assert events[0]["payload"]["text"] == STATEMENT
    assert events[1]["payload"]["evidence_span_id"] == str(SPAN_ID)
    if retrieval_rank is None:
        assert "retrieval_rank" not in events[1]["payload"]
    else:
        assert events[1]["payload"]["retrieval_rank"] == retrieval_rank
    assert events[2]["payload"]["coverage"] == "COMPLETE"
    assert all(event["payload"]["research_request_id"] == str(REQUEST_ID) for event in events)
    assert "workspace" not in response.text
    assert EVIDENCE_TEXT not in response.text
    assert "validation" not in response.text
    assert service.calls == [
        (
            make_context(),
            ResearchRetrievalInput(
                question=QUESTION,
                document_ids=(DOCUMENT_ID,),
                generation_model=ResearchModel.SOL,
                support_model=ResearchModel.SOL,
            ),
        )
    ]


def test_research_route_passes_independent_model_choices(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
) -> None:
    client, service = research_client

    response = client.post(
        "/api/v1/research-requests",
        json={
            "question": QUESTION,
            "generation_model": ResearchModel.LUNA,
            "support_model": ResearchModel.TERRA,
        },
    )

    assert response.status_code == 200
    assert service.calls == [
        (
            make_context(),
            ResearchRetrievalInput(
                question=QUESTION,
                generation_model=ResearchModel.LUNA,
                support_model=ResearchModel.TERRA,
            ),
        )
    ]


def test_research_route_rejects_unknown_model_before_starting_research(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
) -> None:
    client, service = research_client

    response = client.post(
        "/api/v1/research-requests",
        json={"question": QUESTION, "generation_model": "unsupported-model"},
    )

    assert response.status_code == 422
    assert service.calls == []


def test_research_route_validates_and_forwards_lexical_strategy(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
) -> None:
    client, service = research_client
    body = {"question": QUESTION}

    assert (
        client.post(
            "/api/v1/research-requests", json={**body, "lexical_strategy": "unknown"}
        ).status_code
        == 422
    )
    assert service.calls == []
    assert (
        client.post(
            "/api/v1/research-requests", json={**body, "lexical_strategy": "plain_or"}
        ).status_code
        == 200
    )
    assert service.calls == [
        (make_context(), ResearchRetrievalInput(question=QUESTION, lexical_strategy="plain_or"))
    ]


def test_research_models_endpoint_reports_actual_runtime_availability(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
) -> None:
    client, service = research_client

    deterministic_response = client.get("/api/v1/research-requests/models")
    assert deterministic_response.status_code == 200
    assert deterministic_response.json() == {
        "provider_enabled": False,
        "generation_models": [],
        "support_models": [],
        "query_decomposition_enabled": False,
        "automatic_query_decomposition_enabled": False,
        "luna_reranking_enabled": False,
        "luna_monthly_used": None,
        "luna_monthly_limit": None,
    }

    service.model_services = {
        (answer, support): object() for answer in ResearchModel for support in ResearchModel
    }
    service.retrieval_service.query_decomposition_enabled = True
    service.retrieval_service.luna_reranking_enabled = True
    service.retrieval_service.luna_usage = lambda _: (17, 5000)
    provider_response = client.get("/api/v1/research-requests/models")

    assert provider_response.status_code == 200
    assert provider_response.json() == {
        "provider_enabled": True,
        "generation_models": ["gpt-6.1-terra", "gpt-6-luna", "gpt-6.2-sol"],
        "support_models": ["gpt-6.1-terra", "gpt-6-luna", "gpt-6.2-sol"],
        "query_decomposition_enabled": True,
        "automatic_query_decomposition_enabled": True,
        "luna_reranking_enabled": True,
        "luna_monthly_used": 17,
        "luna_monthly_limit": 5000,
    }


def test_research_decomposition_requires_the_runtime_and_preserves_the_question(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
) -> None:
    client, service = research_client
    body = {"question": QUESTION, "decompose_query": True}
    assert client.post("/api/v1/research-requests", json=body).status_code == 422
    assert service.calls == []

    service.retrieval_service.query_decomposition_enabled = True
    assert client.post("/api/v1/research-requests", json=body).status_code == 200
    assert service.calls == [
        (make_context(), ResearchRetrievalInput(question=QUESTION, decompose_query=True))
    ]


def test_research_automatic_decomposition_preserves_mode_and_rejects_conflict(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
) -> None:
    client, service = research_client
    body = {"question": QUESTION, "query_decomposition_mode": "auto"}
    conflict = client.post("/api/v1/research-requests", json={**body, "decompose_query": True})
    assert conflict.status_code == 422
    assert service.calls == []
    service.retrieval_service.query_decomposition_enabled = True
    response = client.post("/api/v1/research-requests", json=body)
    assert response.status_code == 200
    assert service.calls == [
        (
            make_context(),
            ResearchRetrievalInput(
                question=QUESTION,
                query_decomposition_mode=QueryDecompositionMode.AUTO,
            ),
        )
    ]


def test_research_route_streams_progress_before_validated_answer(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
) -> None:
    client, service = research_client
    service.progress_stages = (
        "EMBEDDING_QUESTION",
        "SEARCHING_SOURCES",
        "SELECTING_PASSAGES",
        "GENERATING_ANSWER",
        "VALIDATING_EVIDENCE",
        "SAVING_RESULT",
    )

    response = client.post("/api/v1/research-requests", json={"question": QUESTION})

    events = parse_server_sent_events(response.text)
    assert [event["event_name"] for event in events] == [
        *(["research.progress"] * 6),
        "answer.statement",
        "answer.citation",
        "answer.completed",
    ]
    assert [event["payload"]["stage"] for event in events[:6]] == list(service.progress_stages)
    assert all(event["payload"]["research_request_id"] == str(REQUEST_ID) for event in events)
    assert STATEMENT not in str(events[:6])


def test_research_progress_arrives_while_service_is_still_running() -> None:
    release = Event()

    class WaitingService(FakeAnswerResearchRequestService):
        def answer(
            self,
            context: WorkspaceContext,
            retrieval_input: ResearchRetrievalInput,
            *,
            progress: Callable[[UUID, ResearchProgressStage], None] | None = None,
            on_context: Callable[[AnswerGenerationInput], None] | None = None,
            on_rejection: RejectionDiagnostic | None = None,
        ) -> ValidatedAnswerResult:
            assert progress is not None
            progress(REQUEST_ID, "GENERATING_ANSWER")
            assert release.wait(timeout=2)
            return self.result

    async def collect() -> tuple[bytes, list[bytes]]:
        stream = stream_research_events(
            cast(AnswerResearchRequestService, WaitingService()),
            make_context(),
            ResearchRetrievalInput(question=QUESTION),
            None,
        )
        try:
            first = await asyncio.wait_for(anext(stream), timeout=1)
            assert not release.is_set()
            release.set()
            remaining = [frame async for frame in stream]
            return first, remaining
        finally:
            release.set()
            await stream.aclose()

    first, remaining = asyncio.run(collect())

    assert b"research.progress" in first
    assert b"GENERATING_ANSWER" in first
    assert b"answer.statement" in remaining[0]


@pytest.mark.parametrize(
    ("state", "outcome", "terminal_event"),
    [
        (AnswerState.STREAMED, "accepted", "answer.completed"),
        (AnswerState.REJECTED, "rejected", "research.failed"),
        (AnswerState.INSUFFICIENT, "insufficient", "answer.insufficient"),
        (None, "failed", "research.failed"),
    ],
)
def test_research_stream_groups_provider_spans_and_records_terminal_outcome(
    state: AnswerState | None, outcome: str, terminal_event: str
) -> None:
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = OpenTelemetryOperationTracer(provider.get_tracer("test.research"), provider=provider)
    executor = ExecuteProviderOperationService(
        reservation_service=Mock(spec=ReserveProviderOperationService),
        finalization_service=Mock(spec=FinalizeProviderOperationService),
        tracer=tracer,
    )
    usage = ProviderUsage(input_units=2, output_units=1)
    provider_error = "synthetic private provider failure"

    def record_call(context: WorkspaceContext, operation: ProviderOperationKind) -> None:
        def call_provider() -> ProviderUsage:
            if state is None and operation is ProviderOperationKind.ANSWER_GENERATION:
                raise AnswerGenerationProviderTransientError(provider_error)
            return usage

        executor.execute(
            context,
            ProviderOperationAttempt(
                correlation_id=REQUEST_ID,
                research_request_id=REQUEST_ID,
                processing_run_id=None,
                operation=operation,
                provider="synthetic",
                model="synthetic-fixture",
                configuration_version="test-v1",
                maximum_usage=usage,
                cost_policy=ProviderCostPolicy(0, 0),
            ),
            call_provider,
            lambda value: value,
            lambda _: ProviderOperationErrorCode.TIMEOUT,
        )

    def retrieve(
        context: WorkspaceContext, *_args: object, **_kwargs: object
    ) -> ResearchRetrievalResult:
        record_call(context, ProviderOperationKind.QUERY_EMBEDDING)
        return make_retrieval_result()

    def generate(
        context: WorkspaceContext, _research_context: ResearchContext, **_kwargs: object
    ) -> ValidatedAnswerResult:
        record_call(context, ProviderOperationKind.ANSWER_GENERATION)
        assert state is not None
        if state is not AnswerState.INSUFFICIENT:
            record_call(context, ProviderOperationKind.STATEMENT_SUPPORT)
        return make_result(state=state)

    retrieval_service = Mock(spec=RetrieveResearchService)
    retrieval_service.retrieve.side_effect = retrieve
    generation_service = mock_generation_service()
    generation_service.generate_with_context.side_effect = generate
    service = AnswerResearchRequestService(
        retrieval_service=retrieval_service,
        generation_service=generation_service,
        tracer=tracer,
    )

    async def collect() -> list[bytes]:
        return [
            frame
            async for frame in stream_research_events(
                service, make_context(), ResearchRetrievalInput(question=QUESTION), None
            )
        ]

    try:
        events = parse_server_sent_events(b"".join(asyncio.run(collect())).decode())
        spans = exporter.get_finished_spans()
    finally:
        tracer.close()

    assert events[-1]["event_name"] == terminal_event
    root = next(span for span in spans if span.name == "research.answer")
    assert root.context is not None and root.context.is_valid
    assert root.parent is None
    assert root.attributes is not None
    assert root.attributes["outcome"] == outcome
    assert root.attributes["research.request.id"] == str(REQUEST_ID)
    if state is None:
        assert root.attributes["error.type"] == "provider_unavailable"
        assert root.status.status_code is StatusCode.ERROR
    else:
        assert root.attributes["lifecycle.state"] == state.value
        assert root.status.status_code is StatusCode.UNSET
    children = [span for span in spans if span is not root]
    names = ["embedding.query", "research.generate"]
    if state in {AnswerState.STREAMED, AnswerState.REJECTED}:
        names.append("evidence.evaluate_support")
    assert [span.name for span in children] == names
    assert all(span.parent == root.context for span in children)
    assert all(QUESTION not in span.to_json() for span in spans)
    assert all(provider_error not in span.to_json() for span in spans)


def test_research_route_streams_explicit_insufficient_result_without_content(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
) -> None:
    client, service = research_client
    service.result = make_result(state=AnswerState.INSUFFICIENT)

    response = client.post("/api/v1/research-requests", json={"question": QUESTION})

    events = parse_server_sent_events(response.text)
    assert response.status_code == 200
    assert [event["event_name"] for event in events] == ["answer.insufficient"]
    assert events[0]["payload"]["coverage"] == "INSUFFICIENT"
    assert events[0]["payload"]["message"] == INSUFFICIENT_MESSAGE
    assert "answer.statement" not in response.text
    assert "answer.citation" not in response.text


@pytest.mark.parametrize(
    ("rule", "message"),
    [
        (ValidationRule.COVERAGE, "The answer could not be verified against the cited sources."),
        (
            ValidationRule.STATEMENT_SUPPORT,
            "The cited passages did not support every part of an answer claim.",
        ),
        (ValidationRule.EXACT_SOURCE_SPAN, "A citation did not match the original source text."),
    ],
)
def test_research_route_explains_rejected_evidence_without_raw_details(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
    rule: ValidationRule,
    message: str,
) -> None:
    client, service = research_client
    result = make_result(state=AnswerState.REJECTED)
    validation = result.validations[0].model_copy(update={"rule": rule})
    service.result = result.model_copy(update={"validations": (validation,)})

    response = client.post("/api/v1/research-requests", json={"question": QUESTION})

    events = parse_server_sent_events(response.text)
    assert response.status_code == 200
    assert [event["event_name"] for event in events] == ["research.failed"]
    assert events[0]["payload"]["error"]["code"] == "EVIDENCE_VALIDATION_FAILED"
    assert events[0]["payload"]["error"]["message"] == message
    assert events[0]["payload"]["retriable"] is False
    assert "diagnostic" not in events[0]["payload"]
    assert "private validation detail" not in response.text
    assert "answer.statement" not in response.text
    assert "answer.citation" not in response.text


@pytest.mark.parametrize("retriable", [True, False])
def test_research_route_streams_one_safe_provider_failure(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
    retriable: bool,
) -> None:
    client, service = research_client
    service.error = ResearchProviderUnavailableError(REQUEST_ID, retriable=retriable)
    service.progress_stages = ("GENERATING_ANSWER",)

    response = client.post("/api/v1/research-requests", json={"question": QUESTION})

    events = parse_server_sent_events(response.text)
    assert response.status_code == 200
    assert [event["event_name"] for event in events] == [
        "research.progress",
        "research.failed",
    ]
    assert events[1]["payload"]["research_request_id"] == str(REQUEST_ID)
    assert events[1]["payload"]["error"]["code"] == "PROVIDER_UNAVAILABLE"
    assert events[1]["payload"]["error"]["message"] == "research provider is unavailable"
    assert events[1]["payload"]["error"]["request_id"] is not None
    assert events[1]["payload"]["retriable"] is retriable
    assert "answer.statement" not in response.text
    assert "answer.citation" not in response.text


@pytest.mark.parametrize(
    "details",
    [
        CitableUnitLimitDetails(kind="source_count", observed=9, limit=8),
        CitableUnitLimitDetails(kind="context_characters", observed=24_001, limit=24_000),
        CitableUnitLimitDetails(kind="unit_count", observed=257, limit=256),
        CitableUnitLimitDetails(kind="input_metadata", observed=16_001, limit=16_000),
        None,
    ],
)
def test_research_route_streams_safe_context_limit_and_logs_only_counters(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
    details: CitableUnitLimitDetails | None,
) -> None:
    client, service = research_client
    service.error = CitableUnitLimitError("private-source-marker", details=details)
    service.progress_stages = ("GENERATING_ANSWER",)
    log_stream = StringIO()
    configure_logging(process_name="api", level="INFO", stream=log_stream)

    response = client.post("/api/v1/research-requests", json={"question": QUESTION})

    events = parse_server_sent_events(response.text)
    assert response.status_code == 200
    assert [event["event_name"] for event in events] == ["research.progress", "research.failed"]
    failure = events[-1]["payload"]
    assert failure["research_request_id"] == str(REQUEST_ID)
    assert failure["error"]["code"] == "RESEARCH_CONTEXT_LIMIT"
    assert failure["error"]["message"] == (
        "Retrieved sources exceed the current research limits. "
        "Try a more focused question or select a single document."
    )
    assert failure["error"]["request_id"] is not None
    assert failure["retriable"] is False
    assert "answer.statement" not in response.text
    assert "answer.citation" not in response.text
    records = [json.loads(line) for line in log_stream.getvalue().splitlines()]
    limits = [record for record in records if record["event"] == "research.context_limit.exceeded"]
    assert len(limits) == 1
    assert limits[0]["request_id"] == failure["error"]["request_id"]
    if details is not None:
        assert limits[0]["limit_kind"] == details.kind
        assert limits[0]["observed_value"] == details.observed
        assert limits[0]["limit_value"] == details.limit
    else:
        assert "limit_kind" not in limits[0]
    for content in (response.text, log_stream.getvalue()):
        assert "private-source-marker" not in content
        assert QUESTION not in content


def test_research_route_translates_database_failure_without_internal_details(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
) -> None:
    client, service = research_client
    service.error = SQLAlchemyError("private database detail")

    response = client.post("/api/v1/research-requests", json={"question": QUESTION})

    assert response.status_code == 200
    events = parse_server_sent_events(response.text)
    assert [event["event_name"] for event in events] == ["research.failed"]
    assert events[0]["payload"]["error"]["code"] == "INTERNAL_ERROR"
    assert "private database detail" not in response.text


def test_research_route_rejects_client_workspace_scope_before_service_call(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
) -> None:
    client, service = research_client

    response = client.post(
        "/api/v1/research-requests",
        json={"question": QUESTION, "workspace_id": str(WORKSPACE_ID)},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"
    assert "workspace_id" not in response.text
    assert service.calls == []


def test_luna_reranking_requires_runtime_support_and_is_forwarded(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
) -> None:
    client, service = research_client
    body = {"question": QUESTION, "rerank_with_luna": True}
    assert client.post("/api/v1/research-requests", json=body).status_code == 422
    assert service.calls == []
    service.retrieval_service.luna_reranking_enabled = True
    assert client.post("/api/v1/research-requests", json=body).status_code == 200
    assert service.calls == [
        (make_context(), ResearchRetrievalInput(question=QUESTION, rerank_with_luna=True))
    ]


def test_pointwise_threshold_is_strict_and_only_forwarded_for_pointwise(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
) -> None:
    client, service = research_client
    service.retrieval_service.luna_reranking_enabled = True
    path = "/api/v1/research-requests"
    body = {"question": QUESTION, "rerank_with_luna": True, "luna_strategy": "pointwise"}
    for invalid in (-1, 4, True, 1.0, "2"):
        assert client.post(path, json={**body, "pointwise_min_score": invalid}).status_code == 422
    for other in ("listwise", None):
        assert (
            client.post(
                path, json={**body, "luna_strategy": other, "pointwise_min_score": 0}
            ).status_code
            == 422
        )
    assert not service.calls
    for score in (None, 0, 1, 2, 3):
        data = {} if score is None else {"pointwise_min_score": score}
        assert client.post(path, json={**body, **data}).status_code == 200
        assert service.calls[-1][1].pointwise_cutoff == (1 if score is None else score)


def test_incognito_citation_opens_in_preview_and_full_view_without_a_saved_answer(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
) -> None:
    client, research = research_client
    span = research.result.evidence_spans[0]
    source = make_citation_source().model_copy(
        update={
            "span": span,
            "document_current_version_id": span.document_version_id,
            "linked_to_streamed_answer": False,
        }
    )
    resolver, _ = make_citation_service(source)
    state = cast(FastAPI, client.app).state
    state.container = replace(state.container, resolve_evidence_span_service=resolver)
    response = client.post(
        "/api/v1/research-requests", json={"question": QUESTION, "incognito": True}
    )
    events = parse_server_sent_events(response.text)
    citation = next(e["payload"] for e in events if e["event_name"] == "answer.citation")
    reference = UUID(citation["evidence_span_id"])
    assert reference != span.id
    assert client.get(f"/api/v1/evidence-spans/{span.id}").status_code == 404
    for _ in range(2):
        response = client.get(f"/api/v1/evidence-spans/{reference}")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "private, no-store"
        assert response.json()["evidence_span_id"] == str(reference)
        assert response.json()["viewer_url"] == f"/sources/{reference}"
        assert response.json()["exact_text"] == span.exact_text


def test_incognito_cannot_admit_saved_turns(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
) -> None:
    client, service = research_client
    payload = {"question": QUESTION, "incognito": True}
    response = client.post(
        "/api/v1/research-requests",
        json={
            **payload,
            "conversation": {"submission_key": str(REQUEST_ID), "expected_ordinal": 0},
        },
    )
    assert response.status_code == 422
    assert not service.calls
    response = client.post("/api/v1/research-requests", json=payload)
    assert response.status_code == 200
    assert service.calls[0][1].incognito
    assert service.calls[0][1].conversation_turn is None


def test_incognito_blocks_raw_diagnostics_before_research(
    research_client: tuple[TestClient, FakeAnswerResearchRequestService],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, service = research_client
    monkeypatch.setattr(
        ApiSettings, "local_model_failure_output", property(lambda _: True), raising=False
    )
    for mode in ("answer", "prompt_export", "sources_only"):
        response = client.post(
            "/api/v1/research-requests",
            json={"question": QUESTION, "incognito": True, "mode": mode},
        )
        assert response.status_code == 422
        assert "diagnostics" in response.text
        assert QUESTION not in response.text
    assert not service.calls
