"""Shared synthetic research doubles for context-builder and answer-path seam tests."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import UUID

import httpx2
from openai import OpenAI

from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.research.answer_validation import GenerateValidatedAnswerService
from investment_research.modules.research.contracts import (
    AnswerGenerationInput,
    PreparedGenerationInput,
    ResearchContext,
    ResearchContextFallback,
    ResearchProgressStage,
    ResearchRetrievalInput,
    ResearchRetrievalResult,
)
from investment_research.modules.research.domain import ResearchRequest, TemporalMode
from investment_research.modules.search.domain import (
    LEXICAL_ORDER_SELECTOR_CONFIG_VERSION,
    RetrievalFilters,
    RetrievalMode,
    RetrievalRun,
)

USER_ID = UUID("00000000-0000-4000-8000-000000000001")
WORKSPACE_ID = UUID("00000000-0000-4000-8000-000000000002")
REQUEST_ID = UUID("10000000-0000-4000-8000-000000000001")
RUN_ID = UUID("10000000-0000-4000-8000-000000000002")
NOW = datetime(2026, 9, 19, 12, tzinfo=UTC)
QUESTION = "What constrained new customer deployments?"


def make_context() -> WorkspaceContext:
    """Return the trusted local identity for the policy tests."""

    return WorkspaceContext(user_id=USER_ID, workspace_id=WORKSPACE_ID)


def make_retrieval_result() -> ResearchRetrievalResult:
    """Return one already-persisted empty retrieval result."""

    request = ResearchRequest(
        id=REQUEST_ID,
        workspace_id=WORKSPACE_ID,
        question=QUESTION,
        temporal_mode=TemporalMode.CURRENT,
        created_at=NOW,
    )
    run = RetrievalRun(
        id=RUN_ID,
        workspace_id=WORKSPACE_ID,
        research_request_id=REQUEST_ID,
        query_text=QUESTION,
        normalized_query="constrained new customer deployments",
        filters=RetrievalFilters(),
        mode=RetrievalMode.LEXICAL,
        lexical_config_version="m1-english-lexical-v1",
        selector_config_version=LEXICAL_ORDER_SELECTOR_CONFIG_VERSION,
        lexical_candidate_limit=10,
        started_at=NOW,
        completed_at=NOW,
    )
    return ResearchRetrievalResult(
        request=request,
        retrieval_run=run,
        candidates=(),
        sources=(),
    )


def prepare_empty_context(
    _context: WorkspaceContext, retrieval_result: ResearchRetrievalResult
) -> PreparedGenerationInput:
    """Fit an empty retrieval result exactly like the real budget loop does."""

    return PreparedGenerationInput(
        generation_input=AnswerGenerationInput(
            research_request_id=retrieval_result.request.id,
            question=retrieval_result.request.question,
            sources=(),
        ),
        trimmed_source_count=0,
    )


def make_research_context(retrieval_result: ResearchRetrievalResult) -> ResearchContext:
    """Return the shared context the builder derives from one empty retrieval result."""

    prepared = prepare_empty_context(make_context(), retrieval_result)
    return ResearchContext(
        retrieval_result=retrieval_result,
        generation_input=prepared.generation_input,
        trimmed_source_count=0,
        fallback_reasons=(ResearchContextFallback.NO_ELIGIBLE_SOURCES,),
    )


def mock_generation_service() -> Mock:
    """Return a generation service mock whose budget step mirrors the real contract."""

    service = Mock(spec=GenerateValidatedAnswerService)
    service.prepare_traced_generation_input.side_effect = prepare_empty_context
    return service


@dataclass(slots=True)
class StaticRetrievalService:
    """Return one persisted retrieval result and record calls."""

    result: ResearchRetrievalResult = field(default_factory=make_retrieval_result)
    calls: list[tuple[WorkspaceContext, ResearchRetrievalInput]] = field(default_factory=list)

    def retrieve(
        self,
        context: WorkspaceContext,
        retrieval_input: ResearchRetrievalInput,
        *,
        progress: Callable[[UUID, ResearchProgressStage], None] | None = None,
    ) -> ResearchRetrievalResult:
        self.calls.append((context, retrieval_input))
        if progress is not None:
            progress(self.result.request.id, "SEARCHING_SOURCES")
        return self.result


SYNTHETIC_API_KEY = "sk-synthetic-render-test-key"


@contextmanager
def capturing_openai_client() -> Iterator[tuple[OpenAI, list[httpx2.Request]]]:
    """Return a real SDK client whose transport records requests and never leaves the process."""

    captured: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured.append(request)
        return httpx2.Response(400, json={"error": {"message": "synthetic rejection"}})

    http_client = httpx2.Client(transport=httpx2.MockTransport(handler))
    client = OpenAI(
        api_key=SYNTHETIC_API_KEY,
        base_url="https://synthetic.invalid/v1",
        http_client=http_client,
        max_retries=0,
    )
    try:
        yield client, captured
    finally:
        client.close()
