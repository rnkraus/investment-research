"""Exercise opt-in source-ID API composition with PostgreSQL and zero-spend providers."""

import json
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from openai import OpenAI
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import Engine

from investment_research import bootstrap as bootstrap_module
from investment_research.api.dependencies import get_workspace_context
from investment_research.infrastructure.evidence.openai import OpenAIStatementSupportEvaluator
from investment_research.infrastructure.generation.openai_citable_units import (
    OpenAICitableUnitAnswerGenerator,
    citable_answer_profile,
)
from investment_research.infrastructure.openai_models import support_config_version
from investment_research.infrastructure.operations.opentelemetry import OpenTelemetryOperationTracer
from investment_research.infrastructure.search.openai import OpenAIEmbeddingProvider
from investment_research.infrastructure.search.pinecone import PineconeDenseRetriever
from investment_research.main import create_app
from investment_research.modules.documents.domain import DocumentCategory
from investment_research.modules.evidence.contracts import (
    ContextualStatementSupportInput,
    StatementSupportBatchResult,
    StatementSupportDecision,
    StatementSupportJudgment,
    StatementSupportResult,
)
from investment_research.modules.evidence.ports import ContextualSupportBatch
from investment_research.modules.operations.domain import (
    ProviderOperationKind,
    ProviderOperationState,
    ProviderUsage,
)
from investment_research.modules.processing.pdf_table_pairs import TABLE_PAIR_VERSION
from investment_research.modules.research.citable_unit_contracts import CitableAnswerGenerationInput
from investment_research.modules.research.contracts import AnswerGenerationResult, ResearchModel
from investment_research.modules.search.contracts import (
    DenseRetrievalHit,
    table_heading_selector_version,
)
from investment_research.modules.search.page_context import PAGE_SELECTOR_VERSION
from investment_research.settings import ApiSettings
from tests.integration.factories import persist_research_source
from tests.integration.test_m1_dual_retrieval_api_postgresql import (
    FixedDenseRetriever,
    FixedQueryEmbeddingProvider,
    load_provider_operations,
    load_retrieval_result,
    make_m1_api_settings,
    make_searchable_source,
    parse_server_sent_events,
)
from tests.unit.test_openai_citable_unit_answer_generator import RecordingClient, RecordingResponses

HEADER = "Northstar Grid Analytics — FY2026 synthetic report"
QUOTE = "Customer deployments require high-voltage transformers."
CONDITION = "Deployments are subject to available capacity."
PERIOD = "This requirement applies in fiscal 2026."
EVIDENCE_UNITS = (
    HEADER,
    CONDITION,
    PERIOD,
    *(f"Deployment condition {index} applies." for index in range(1, 6)),
    QUOTE,
    QUOTE,
)
TEXT = f"{HEADER}\n\n{' '.join(EVIDENCE_UNITS[1:])}"
QUESTION = "What do customer deployments require?"
SECOND_CLAIM = "Customer deployments require a dedicated fiber ring."
REJECTION_REASONS = ("The source omits the claimed detail.", "The quote does not mention fiber.")


class SelectingGenerator:
    """Run the real source-ID adapter against a local SDK response, not the network."""

    def __init__(
        self, model: ResearchModel, *, unknown_id: bool, multiple_statements: bool
    ) -> None:
        self.model = model
        self.plan_responses = RecordingResponses(payload={"queries": ["customer deployments"]})
        self.client = cast(OpenAI, RecordingClient(self.plan_responses))
        self.unknown_id = unknown_id
        self.multiple_statements = multiple_statements
        self.requests: list[CitableAnswerGenerationInput] = []
        self.closed = False

    def generate(self, request: CitableAnswerGenerationInput) -> AnswerGenerationResult:
        self.requests.append(request)
        assert tuple(unit.text for unit in request.catalog.units) == EVIDENCE_UNITS
        selected_ids = ["u999"] if self.unknown_id else [f"u{i}" for i in range(1, 11)]
        payload: dict[str, object] = {
            "coverage_status": "COMPLETE",
            "rendered_text": QUOTE,
            "statements": [
                {"text": statement, "source_unit_ids": selected_ids}
                for statement in ((QUOTE, SECOND_CLAIM) if self.multiple_statements else (QUOTE,))
            ],
            "missing_information": None,
        }
        client = RecordingClient(RecordingResponses(payload=payload))
        adapter = OpenAICitableUnitAnswerGenerator(
            client=cast(OpenAI, client), model=self.model.value, statement_evidence_limit=10
        )
        client.responses.overrides["model"] = self.model.value
        try:
            return adapter.generate(request)
        finally:
            adapter.close()
            assert client.closed

    def close(self) -> None:
        self.closed = True


class ContextualSupport:
    """Require original attribution context while independently accepting/rejecting a claim."""

    def __init__(self, *, supported: bool) -> None:
        self.supported = supported
        self.requests: list[ContextualSupportBatch] = []
        self.closed = False

    def evaluate(self, statement: str, evidence_texts: Sequence[str]) -> StatementSupportResult:
        raise AssertionError("source-ID composition must use the contextual support contract")

    def evaluate_contextual(
        self, request: ContextualStatementSupportInput
    ) -> StatementSupportResult:
        raise AssertionError("website support must evaluate all eligible statements at once")

    def evaluate_contextual_batch(
        self, requests: ContextualSupportBatch
    ) -> StatementSupportBatchResult:
        self.requests.append(requests)
        for ordinal, request in requests.items():
            assert request.statement == (QUOTE, SECOND_CLAIM)[ordinal]
            assert tuple(item.reference.exact_text for item in request.evidence) == EVIDENCE_UNITS
            for evidence in request.evidence:
                assert evidence.attribution_context.text == HEADER
                assert (
                    evidence.attribution_context.document_version_id
                    == evidence.reference.document_version_id
                )
        return StatementSupportBatchResult(
            judgments={
                ordinal: StatementSupportJudgment(
                    decision=StatementSupportDecision(supported=self.supported),
                    diagnostic_reason=None if self.supported else REJECTION_REASONS[ordinal],
                )
                for ordinal in requests
            },
            usage=ProviderUsage(input_units=90, output_units=10),
        )

    def close(self) -> None:
        self.closed = True


def install_citable_providers(
    monkeypatch: pytest.MonkeyPatch,
    *,
    hits: tuple[DenseRetrievalHit, ...],
    unknown_id: bool = False,
    supported: bool = True,
) -> tuple[
    FixedQueryEmbeddingProvider,
    FixedDenseRetriever,
    dict[ResearchModel, SelectingGenerator],
    dict[ResearchModel, ContextualSupport],
]:
    embedding, dense = FixedQueryEmbeddingProvider(), FixedDenseRetriever(hits)
    generators = {
        model: SelectingGenerator(model, unknown_id=unknown_id, multiple_statements=not supported)
        for model in ResearchModel
    }
    evaluators = {model: ContextualSupport(supported=supported) for model in ResearchModel}

    def support_factory(**kwargs: object) -> OpenAIStatementSupportEvaluator:
        assert kwargs["include_attribution_context"] is True
        assert kwargs["include_document_attribution_context"] is True
        assert kwargs["include_decision_reason"] is True
        return cast(
            OpenAIStatementSupportEvaluator, evaluators[ResearchModel(str(kwargs["model"]))]
        )

    def answer_factory(**kwargs: object) -> OpenAICitableUnitAnswerGenerator:
        assert kwargs["statement_evidence_limit"] == 10
        return cast(
            OpenAICitableUnitAnswerGenerator, generators[ResearchModel(str(kwargs["model"]))]
        )

    monkeypatch.setattr(
        bootstrap_module,
        "create_openai_embedding_provider",
        lambda **_: cast(OpenAIEmbeddingProvider, embedding),
    )
    monkeypatch.setattr(
        bootstrap_module,
        "create_pinecone_dense_retriever",
        lambda **_: cast(PineconeDenseRetriever, dense),
    )
    monkeypatch.setattr(
        bootstrap_module, "create_openai_citable_unit_answer_generator", answer_factory
    )
    monkeypatch.setattr(
        bootstrap_module, "create_openai_statement_support_evaluator", support_factory
    )
    return embedding, dense, generators, evaluators


def citable_settings(settings: ApiSettings, root: Path) -> ApiSettings:
    values = make_m1_api_settings(settings, root).model_dump()
    values["research_profile"] = "m1-5-citable-units"
    values["rag"]["generation"]["statement_evidence_limit"] = 10
    return ApiSettings.model_validate(values)


@pytest.mark.parametrize("pasted_text", [False, True], ids=["pdf", "pasted-text"])
@pytest.mark.parametrize("decompose_query", [False, True])
@pytest.mark.parametrize("generation_model", list(ResearchModel))
@pytest.mark.parametrize("support_model", list(ResearchModel))
def test_citable_api_resolves_selected_occurrence_with_context_and_accounting(
    integration_api_settings: ApiSettings,
    integration_database_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    pasted_text: bool,
    decompose_query: bool,
    generation_model: ResearchModel,
    support_model: ResearchModel,
) -> None:
    source = make_searchable_source(
        label="Citable API source", primary_text=TEXT, pasted_text=pasted_text
    )
    foreign = make_searchable_source(label="Foreign citable source", primary_text=TEXT)
    persist_research_source(integration_database_engine, source)
    persist_research_source(integration_database_engine, foreign)
    embedding, dense, generators, evaluators = install_citable_providers(
        monkeypatch,
        hits=(
            DenseRetrievalHit(chunk_id=foreign.chunks[0].id, raw_score=0.99),
            DenseRetrievalHit(chunk_id=source.chunks[0].id, raw_score=0.9),
        ),
    )
    application = create_app(citable_settings(integration_api_settings, tmp_path / "objects"))
    application.dependency_overrides[get_workspace_context] = lambda: source.context
    with TestClient(application) as client:
        response = client.post(
            "/api/v1/research-requests",
            json={
                "question": QUESTION,
                "generation_model": generation_model.value,
                "support_model": support_model.value,
                "decompose_query": decompose_query,
            },
        )
        events = parse_server_sent_events(response.text)
        assert response.status_code == 200
        context_frames = [
            frame
            for frame in response.text.split("\n\n")
            if frame.startswith("event: research.context\n")
        ]
        assert len(context_frames) == 1
        selected_context = json.loads(context_frames[0].split("data: ", 1)[1])
        assert [item["document_id"] for item in selected_context["sources"]] == [
            str(source.document.id)
        ]
        assert selected_context["sources"][0]["text"] == TEXT
        assert selected_context["sources"][0]["chunk_id"] == str(source.chunks[0].id)
        assert str(foreign.document.id) not in context_frames[0]
        assert [event["event_name"] for event in events] == [
            "answer.statement",
            *["answer.citation"] * 10,
            "answer.completed",
        ]
        assert len({event["payload"]["evidence_span_id"] for event in events[1:-1]}) == 10
        citation = events[-2]["payload"]
        evidence_response = client.get(f"/api/v1/evidence-spans/{citation['evidence_span_id']}")
        assert evidence_response.status_code == 200
        payload = evidence_response.json()
        assert payload["exact_text"] == QUOTE
        assert payload["start_character"] == TEXT.rfind(QUOTE)
        assert payload["end_character"] == len(TEXT)
        assert payload["document_id"] == str(source.document.id)
        assert payload["document_version_id"] == str(source.version.id)
        assert payload["viewer_url"] == f"/sources/{citation['evidence_span_id']}"
        assert payload["locator"]["kind"] == ("TEXT_PASSAGE" if pasted_text else "PDF_PAGE")
        application.dependency_overrides[get_workspace_context] = lambda: foreign.context
        assert (
            client.get(f"/api/v1/evidence-spans/{citation['evidence_span_id']}").status_code == 404
        )

    request_id = UUID(events[0]["payload"]["research_request_id"])
    run, candidates = load_retrieval_result(
        integration_database_engine,
        workspace_id=source.context.workspace_id,
        research_request_id=request_id,
    )
    assert run.selector_config_version == table_heading_selector_version(PAGE_SELECTOR_VERSION)
    assert {candidate.chunk_id for candidate in candidates} == {source.chunks[0].id}
    assert len(embedding.requests) == len(dense.queries) == 1
    assert (
        len(generators[generation_model].requests) == len(evaluators[support_model].requests) == 1
    )
    assert not generators[
        next(model for model in ResearchModel if model is not generation_model)
    ].requests
    assert not evaluators[
        next(model for model in ResearchModel if model is not support_model)
    ].requests
    operations = load_provider_operations(
        integration_database_engine, context=source.context, research_request_id=request_id
    )
    assert len(operations) == (4 if decompose_query else 3)
    assert all(operation.state is ProviderOperationState.SUCCEEDED for operation in operations)
    planning = [
        operation
        for operation in operations
        if operation.operation is ProviderOperationKind.QUERY_PLANNING
    ]
    planner_calls = generators[ResearchModel.TERRA].plan_responses.calls
    assert len(planning) == len(planner_calls) == int(decompose_query)
    if decompose_query:
        assert planner_calls[0]["input"] == QUESTION
        assert planner_calls[0]["store"] is False
        assert planning[0].model == ResearchModel.TERRA.value
    generation = next(
        operation
        for operation in operations
        if operation.operation is ProviderOperationKind.ANSWER_GENERATION
    )
    assert generation.model == generation_model.value
    assert (
        generation.configuration_version
        == citable_answer_profile(
            generation_model, statement_evidence_limit=10, table_pairs=True
        ).generation_config_version
    )
    support = next(
        operation
        for operation in operations
        if operation.operation is ProviderOperationKind.STATEMENT_SUPPORT
    )
    assert support.model == support_model.value
    assert (
        support.configuration_version
        == f"{support_config_version(support_model)}-document-attribution-batch-reason-v13"
        f"-{TABLE_PAIR_VERSION}"
    )
    assert embedding.closed and dense.closed
    assert all(provider.closed for provider in generators.values())
    assert all(provider.closed for provider in evaluators.values())


def test_transcript_api_supplies_speaker_and_question_without_changing_citations(
    integration_api_settings: ApiSettings,
    integration_database_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    question = "What do customer deployments require?"
    label = "A - Casey Lin {BIO 123 <GO>}"
    text = (
        f"{HEADER}\n\nQuestions And Answers\n"
        f"Q - Riley Stone {{BIO 456 <GO>}}\n\n{question}\n\n{label}\n\n{QUOTE}"
    )
    source = make_searchable_source(label="Synthetic transcript", primary_text=text)
    source = replace(
        source,
        document=source.document.model_copy(update={"document_type": DocumentCategory.TRANSCRIPT}),
    )
    persist_research_source(integration_database_engine, source)
    _, _, generators, evaluators = install_citable_providers(
        monkeypatch, hits=(DenseRetrievalHit(chunk_id=source.chunks[0].id, raw_score=0.9),)
    )
    claim = f"Casey Lin said that {QUOTE[0].lower()}{QUOTE[1:]}"

    def generate(request: CitableAnswerGenerationInput) -> AnswerGenerationResult:
        alias = next(
            f"u{index}" for index, unit in enumerate(request.catalog.units, 1) if unit.text == QUOTE
        )
        responses = RecordingResponses(
            payload={
                "coverage_status": "COMPLETE",
                "rendered_text": claim,
                "statements": [{"text": claim, "source_unit_ids": [alias]}],
                "missing_information": None,
            }
        )
        adapter = OpenAICitableUnitAnswerGenerator(
            client=cast(OpenAI, RecordingClient(responses)), model=ResearchModel.TERRA.value
        )
        result = adapter.generate(request)
        payload = json.loads(cast(str, responses.calls[0]["input"]))
        assert payload["sources"][0]["transcript_turns"][-1] == {
            "first_unit": alias,
            "last_unit": alias,
            "role": "answer",
            "speaker_label": label,
            "question_excerpt": question,
        }
        return result

    def evaluate(requests: ContextualSupportBatch) -> StatementSupportBatchResult:
        (request,) = requests.values()
        fields = OpenAIStatementSupportEvaluator._input_fields(request)
        evidence = cast(list[dict[str, object]], fields["evidence"])
        assert evidence[0]["exact_text"] == QUOTE
        assert evidence[0]["transcript_turn"] == {
            "role": "answer",
            "speaker_label": label,
            "question_excerpt": question,
        }
        return StatementSupportBatchResult(
            judgments={
                0: StatementSupportJudgment(decision=StatementSupportDecision(supported=True))
            },
            usage=ProviderUsage(input_units=90, output_units=10),
        )

    monkeypatch.setattr(generators[ResearchModel.TERRA], "generate", generate)
    monkeypatch.setattr(evaluators[ResearchModel.TERRA], "evaluate_contextual_batch", evaluate)
    application = create_app(citable_settings(integration_api_settings, tmp_path / "objects"))
    application.dependency_overrides[get_workspace_context] = lambda: source.context
    with TestClient(application) as client:
        response = client.post(
            "/api/v1/research-requests",
            json={
                "question": question,
                "generation_model": ResearchModel.TERRA.value,
                "support_model": ResearchModel.TERRA.value,
            },
        )
        assert response.status_code == 200
        events = parse_server_sent_events(response.text)
        assert [event["event_name"] for event in events] == [
            "answer.statement",
            "answer.citation",
            "answer.completed",
        ]
        citation = client.get(f"/api/v1/evidence-spans/{events[1]['payload']['evidence_span_id']}")
        assert citation.status_code == 200
        assert citation.json()["exact_text"] == QUOTE


@pytest.mark.parametrize("unknown_id", [False, True], ids=["unsupported-claim", "unknown-unit"])
def test_citable_api_does_not_publish_invalid_or_unsupported_proposals(
    integration_api_settings: ApiSettings,
    integration_database_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    unknown_id: bool,
) -> None:
    source = make_searchable_source(label="Rejected citable source", primary_text=TEXT)
    persist_research_source(integration_database_engine, source)
    _, _, generators, evaluators = install_citable_providers(
        monkeypatch, hits=(), unknown_id=unknown_id, supported=False
    )
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = OpenTelemetryOperationTracer(provider.get_tracer(__name__), provider=provider)
    monkeypatch.setattr(bootstrap_module, "create_operation_tracer", lambda **_: tracer)
    application = create_app(citable_settings(integration_api_settings, tmp_path / "objects"))
    application.dependency_overrides[get_workspace_context] = lambda: source.context
    with TestClient(application) as client:
        response = client.post("/api/v1/research-requests", json={"question": QUESTION})
    events = parse_server_sent_events(response.text)
    assert response.status_code == 200
    assert [event["event_name"] for event in events] == ["research.failed"]
    terminal = events[0]["payload"]
    if unknown_id:
        assert "diagnostic" not in terminal
        assert QUOTE not in json.dumps(events)
    else:
        diagnostic = terminal["diagnostic"]
        assert diagnostic["unvalidated"] is True
        assert [statement["text"] for statement in diagnostic["statements"]] == [
            QUOTE,
            SECOND_CLAIM,
        ]
        assert [len(statement["evidence"]) for statement in diagnostic["statements"]] == [10, 10]
        assert {
            finding["statement_ordinal"]: finding["support_reason"]
            for finding in diagnostic["findings"]
            if finding["rule"] == "STATEMENT_SUPPORT"
        } == dict(enumerate(REJECTION_REASONS))
    assert "synthetic-generation-key" not in response.text
    assert {model: len(generator.requests) for model, generator in generators.items()} == {
        model: int(model is ResearchModel.SOL) for model in ResearchModel
    }
    assert {model: len(evaluator.requests) for model, evaluator in evaluators.items()} == {
        model: int(not unknown_id and model is ResearchModel.SOL) for model in ResearchModel
    }
    support_spans = [
        span for span in exporter.get_finished_spans() if span.name == "evidence.evaluate_support"
    ]
    if unknown_id:
        assert support_spans == []
    else:
        (span,) = support_spans
        assert span.attributes is not None
        assert span.attributes["evidence.statements.checked"] == 2
        assert span.attributes["evidence.statements.rejected"] == 2
        assert QUOTE not in repr(span.attributes)
        assert all(reason not in repr(span.attributes) for reason in REJECTION_REASONS)
