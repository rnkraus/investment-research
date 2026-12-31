"""Unit tests for atomic validated-answer generation orchestration."""

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import cast
from unittest.mock import Mock, create_autospec
from uuid import UUID

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from pydantic import ValidationError

from investment_research.infrastructure.evidence.deterministic import (
    DeterministicFixtureStatementSupportEvaluator,
    FixtureStatementSupportRule,
)
from investment_research.infrastructure.operations.opentelemetry import OpenTelemetryOperationTracer
from investment_research.modules.documents.domain import (
    DocumentLifecycleState,
    SourceLocatorKind,
)
from investment_research.modules.evidence.contracts import (
    FULFILLMENT_VALIDATION,
    M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION,
    CanonicalEvidenceSource,
    ContextualStatementSupportInput,
    EvidenceValidationDecision,
    EvidenceValidationProfile,
    OriginalSupportContext,
    QuestionFulfillment,
    StatementSupportBatchResult,
    StatementSupportDecision,
    StatementSupportJudgment,
    StatementSupportResult,
)
from investment_research.modules.evidence.ports import (
    CanonicalEvidenceSourceReader,
    ContextualSupportBatch,
    EvidenceRepository,
    StatementSupportContextBuilder,
    StatementSupportEvaluator,
    StatementSupportProviderTransientError,
)
from investment_research.modules.evidence.support_context import (
    build_contextual_support_input,
    build_document_contextual_support_input,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import (
    ExecuteProviderOperationService,
    ProviderBudgetExceededError,
    ProviderCostPolicy,
)
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.operations.ports import OperationTracer
from investment_research.modules.processing.domain import ProcessingState
from investment_research.modules.research.application import (
    AnswerGenerationAccountingProfile,
    GenerateValidatedAnswerService,
    StatementSupportAccountingProfile,
)
from investment_research.modules.research.citable_unit_contracts import (
    CitableUnitLimitDetails,
    CitableUnitLimitError,
)
from investment_research.modules.research.contracts import (
    AnswerGenerationInput,
    AnswerGenerationProfile,
    AnswerGenerationResult,
    CanonicalCandidateSource,
    ResearchRetrievalResult,
    UnvalidatedEvidenceReference,
    UnvalidatedGeneratedAnswer,
    UnvalidatedGeneratedStatement,
    ValidatedAnswerResult,
)
from investment_research.modules.research.domain import (
    AnswerState,
    CoverageStatus,
    ResearchRequest,
    TemporalMode,
)
from investment_research.modules.research.ports import (
    AnswerGenerationInputBuilder,
    AnswerGenerationProviderTransientError,
    AnswerGenerator,
    AnswerValidationUnitOfWork,
    AnswerValidationUnitOfWorkFactory,
    ResearchRepository,
)
from investment_research.modules.search.domain import (
    LEXICAL_ORDER_SELECTOR_CONFIG_VERSION,
    RetrievalCandidate,
    RetrievalFilters,
    RetrievalMode,
    RetrievalOrigin,
    RetrievalRun,
)

USER_ID = UUID("00000000-0000-4000-8000-000000000001")
WORKSPACE_ID = UUID("00000000-0000-4000-8000-000000000002")
REQUEST_ID = UUID("10000000-0000-4000-8000-000000000001")
RUN_ID = UUID("10000000-0000-4000-8000-000000000002")
CANDIDATE_ID = UUID("10000000-0000-4000-8000-000000000003")
CHUNK_ID = UUID("10000000-0000-4000-8000-000000000004")
DOCUMENT_ID = UUID("10000000-0000-4000-8000-000000000005")
VERSION_ID = UUID("10000000-0000-4000-8000-000000000006")
BLOCK_ID = UUID("10000000-0000-4000-8000-000000000007")
RETRIEVED_AT = datetime(2026, 2, 20, 12, tzinfo=UTC)
ANSWER_CREATED_AT = RETRIEVED_AT + timedelta(seconds=1)
ANSWER_COMPLETED_AT = RETRIEVED_AT + timedelta(seconds=2)
QUESTION = "What was Northstar Grid Analytics' FY2025 revenue?"
EVIDENCE_TEXT = "FY2025 revenue was $184.2 million, up 22.0% from FY2024."
SOURCE_TEXT = f"Financial performance. {EVIDENCE_TEXT} Outlook remained unchanged."
STATEMENT = "Northstar Grid Analytics reported FY2025 revenue of $184.2 million."
SAFE_INSUFFICIENT_MESSAGE = "The archive does not contain sufficient evidence."
REFERENCE_START = SOURCE_TEXT.index(EVIDENCE_TEXT)


class StaticAnswerGenerator:
    """Return one controlled proposal and record whether a transaction was already open."""

    def __init__(
        self,
        result: UnvalidatedGeneratedAnswer,
        unit_of_work: RecordingAnswerValidationUnitOfWork,
        error: Exception | None = None,
    ) -> None:
        self._result = result
        self._unit_of_work = unit_of_work
        self._error = error
        self.calls: list[AnswerGenerationInput] = []
        self.transaction_was_open = False

    def generate(self, generation_input: AnswerGenerationInput) -> AnswerGenerationResult:
        self.calls.append(generation_input)
        self.transaction_was_open = self._unit_of_work.is_open
        if self._error is not None:
            raise self._error
        return AnswerGenerationResult(
            answer=self._result,
            usage=ProviderUsage(input_units=120, output_units=30),
        )


class FailingStatementSupportEvaluator:
    """Raise one controlled provider error from inside canonical validation."""

    def __init__(self, error: Exception) -> None:
        self._error = error
        self.calls = 0

    def evaluate(
        self,
        statement: str,
        evidence_texts: Sequence[str],
    ) -> StatementSupportResult:
        del statement, evidence_texts
        self.calls += 1
        raise self._error


class RecordingSourceReader:
    """Expose one eligible canonical source to the real validation service."""

    def __init__(self) -> None:
        self.active = True

    def get_source(
        self,
        context: WorkspaceContext,
        retrieval_run_id: UUID,
        retrieval_candidate_id: UUID,
    ) -> CanonicalEvidenceSource | None:
        if (
            context.workspace_id != WORKSPACE_ID
            or retrieval_run_id != RUN_ID
            or retrieval_candidate_id != CANDIDATE_ID
        ):
            return None
        return make_canonical_source().model_copy(update={"chunk_set_is_active": self.active})


class RecordingAnswerValidationUnitOfWork:
    """Record transaction completion around mocked repositories and a real source reader."""

    def __init__(self) -> None:
        self.research_mock = create_autospec(ResearchRepository, instance=True)
        self.evidence_mock = create_autospec(EvidenceRepository, instance=True)
        self.research_mock.update_answer.return_value = True
        self.evidence_mock.get_or_add_span.side_effect = lambda _context, span: span
        self.research = cast(ResearchRepository, self.research_mock)
        self.evidence = cast(EvidenceRepository, self.evidence_mock)
        self.source_reader = RecordingSourceReader()
        self.evidence_sources: CanonicalEvidenceSourceReader = self.source_reader
        self.enter_count = 0
        self.is_open = False
        self.flush_count = 0
        self.committed = False
        self.rolled_back = False

    def flush(self) -> None:
        """Record the dependency-order boundary without committing anything."""

        self.flush_count += 1

    @contextmanager
    def open(self) -> Iterator[AnswerValidationUnitOfWork]:
        """Model the success and failure semantics of the real transaction manager."""

        self.enter_count += 1
        self.is_open = True
        try:
            yield self
        except BaseException:
            self.rolled_back = True
            raise
        else:
            if self.research_mock.add_answer.called:
                self.committed = True
        finally:
            self.is_open = False


def make_context() -> WorkspaceContext:
    """Return the trusted identity used throughout this service test."""

    return WorkspaceContext(user_id=USER_ID, workspace_id=WORKSPACE_ID)


def make_retrieval_result() -> ResearchRetrievalResult:
    """Build one already-persisted retrieval result around the eligible source."""

    request = ResearchRequest(
        id=REQUEST_ID,
        workspace_id=WORKSPACE_ID,
        question=QUESTION,
        temporal_mode=TemporalMode.CURRENT,
        created_at=RETRIEVED_AT,
    )
    run = RetrievalRun(
        id=RUN_ID,
        workspace_id=WORKSPACE_ID,
        research_request_id=REQUEST_ID,
        query_text=QUESTION,
        normalized_query="northstar grid analytics fy2025 revenue",
        filters=RetrievalFilters(),
        mode=RetrievalMode.LEXICAL,
        lexical_config_version="m0.0-english-lexical-v1",
        selector_config_version=LEXICAL_ORDER_SELECTOR_CONFIG_VERSION,
        lexical_candidate_limit=10,
        started_at=RETRIEVED_AT,
        completed_at=RETRIEVED_AT,
    )
    candidate = RetrievalCandidate(
        id=CANDIDATE_ID,
        workspace_id=WORKSPACE_ID,
        retrieval_run_id=RUN_ID,
        chunk_id=CHUNK_ID,
        origin=RetrievalOrigin.LEXICAL,
        rank=1,
        raw_score=0.75,
        created_at=RETRIEVED_AT,
    )
    source = CanonicalCandidateSource(
        retrieval_candidate_id=candidate.id,
        chunk_id=CHUNK_ID,
        document_id=DOCUMENT_ID,
        document_version_id=VERSION_ID,
        structure_block_id=BLOCK_ID,
        source_locator_kind=SourceLocatorKind.PDF_PAGE,
        page_number=2,
        text=SOURCE_TEXT,
    )
    return ResearchRetrievalResult(
        request=request,
        retrieval_run=run,
        candidates=(candidate,),
        sources=(source,),
    )


def make_canonical_source() -> CanonicalEvidenceSource:
    """Return canonical state matching the selected retrieval candidate."""

    return CanonicalEvidenceSource(
        workspace_id=WORKSPACE_ID,
        retrieval_candidate_id=CANDIDATE_ID,
        retrieval_run_id=RUN_ID,
        origin=RetrievalOrigin.LEXICAL,
        selection_rank=None,
        chunk_id=CHUNK_ID,
        chunk_text=SOURCE_TEXT,
        chunk_set_is_active=True,
        chunk_set_lexical_config_version="m0.0-english-lexical-v1",
        processing_state=ProcessingState.LEXICAL_READY,
        processing_lexical_config_version="m0.0-english-lexical-v1",
        processing_embedding_config_version="m0.0-embedding-disabled-v1",
        processing_dense_index_config_version="m0.0-dense-index-disabled-v1",
        document_id=DOCUMENT_ID,
        document_lifecycle_state=DocumentLifecycleState.ACTIVE,
        document_current_version_id=VERSION_ID,
        document_version_id=VERSION_ID,
        version_available_at=RETRIEVED_AT,
        version_captured_at=RETRIEVED_AT,
        structure_block_id=BLOCK_ID,
        source_locator_kind=SourceLocatorKind.PDF_PAGE,
        page_number=2,
        structure_block_text=SOURCE_TEXT,
        structure_block_start_character=0,
        structure_block_end_character=len(SOURCE_TEXT),
        retrieval_filters=RetrievalFilters(),
        retrieval_mode=RetrievalMode.LEXICAL,
        retrieval_lexical_config_version="m0.0-english-lexical-v1",
        retrieval_embedding_config_version=None,
        retrieval_dense_index_config_version=None,
    )


def make_answer_proposal(*, exact_text: str = EVIDENCE_TEXT) -> UnvalidatedGeneratedAnswer:
    """Build one complete but still untrusted generator proposal."""

    return UnvalidatedGeneratedAnswer(
        coverage_status=CoverageStatus.COMPLETE,
        rendered_text="Untrusted generator rendering that must not be persisted.",
        statements=(
            UnvalidatedGeneratedStatement(
                text=STATEMENT,
                evidence=(
                    UnvalidatedEvidenceReference(
                        retrieval_candidate_id=CANDIDATE_ID,
                        start_character=REFERENCE_START,
                        end_character=REFERENCE_START + len(exact_text),
                        exact_text=exact_text,
                    ),
                ),
            ),
        ),
    )


def make_service(
    unit_of_work: RecordingAnswerValidationUnitOfWork,
    proposal: UnvalidatedGeneratedAnswer,
    *,
    generator_error: Exception | None = None,
    answer_generator: AnswerGenerator | None = None,
    generation_input_builder: AnswerGenerationInputBuilder | None = None,
    support_evaluator: StatementSupportEvaluator | None = None,
    support_context_builder: StatementSupportContextBuilder | None = None,
    batch_contextual_support: bool = False,
    validation_version: str = "m0.0-evidence-v1",
    provider_operation_executor: Mock | None = None,
    generation_input_overhead_units: int = 16_000,
    tracer: OperationTracer | None = None,
    rejection_diagnostic: (
        Callable[[UnvalidatedGeneratedAnswer, EvidenceValidationDecision], None] | None
    ) = None,
) -> tuple[GenerateValidatedAnswerService, StaticAnswerGenerator]:
    """Build a deterministic service and its observable untrusted generator."""

    generator = StaticAnswerGenerator(proposal, unit_of_work, generator_error)
    generator_port: AnswerGenerator = answer_generator or generator
    unit_of_work_factory: AnswerValidationUnitOfWorkFactory = unit_of_work.open
    clock_values = iter((ANSWER_CREATED_AT, ANSWER_COMPLETED_AT))
    identifier_values = count(start=100)
    service = GenerateValidatedAnswerService(
        unit_of_work_factory=unit_of_work_factory,
        answer_generator=generator_port,
        generation_input_builder=generation_input_builder,
        support_context_builder=support_context_builder,
        batch_contextual_support=batch_contextual_support,
        support_evaluator=(
            support_evaluator
            or DeterministicFixtureStatementSupportEvaluator(
                [FixtureStatementSupportRule(statement=STATEMENT, evidence_text=EVIDENCE_TEXT)]
            )
        ),
        generation_profile=AnswerGenerationProfile(
            generator_version="deterministic-fixture-v1",
            generation_config_version="m0.0-generation-v1",
            prompt_version="m0.0-prompt-v1",
        ),
        validation_profile=EvidenceValidationProfile(validation_config_version=validation_version),
        insufficient_message=SAFE_INSUFFICIENT_MESSAGE,
        provider_operation_executor=(
            None
            if provider_operation_executor is None
            else cast(ExecuteProviderOperationService, provider_operation_executor)
        ),
        generation_accounting=(
            None
            if provider_operation_executor is None
            else AnswerGenerationAccountingProfile(
                provider="openai",
                model="gpt-5.6-terra",
                input_overhead_units=generation_input_overhead_units,
                maximum_output_units=2_000,
                cost_policy=ProviderCostPolicy(
                    input_micro_usd_per_million_units=2_000_000,
                    output_micro_usd_per_million_units=12_000_000,
                ),
            )
        ),
        statement_support_accounting=(
            None
            if provider_operation_executor is None
            else StatementSupportAccountingProfile(
                provider="openai",
                model="gpt-5.6-terra",
                configuration_version="openai-gpt-5.6-terra-low-support-v1",
                input_overhead_units=16_000,
                maximum_output_units=1_000,
                cost_policy=ProviderCostPolicy(
                    input_micro_usd_per_million_units=2_000_000,
                    output_micro_usd_per_million_units=12_000_000,
                ),
            )
        ),
        rejection_diagnostic=rejection_diagnostic,
        tracer=tracer,
        clock=clock_values.__next__,
        identifier_factory=lambda: UUID(int=next(identifier_values)),
    )
    return service, generator


def make_provider_operation_executor() -> Mock:
    """Run the provider callback while exposing the accounting attempt to unit tests."""

    executor = cast(Mock, create_autospec(ExecuteProviderOperationService, instance=True))
    executor.execute.side_effect = (
        lambda _context, _attempt, provider_call, _usage_from_result, _classify_error, **_: (
            provider_call()
        )
    )
    return executor


@pytest.mark.parametrize("overhead", [16_000, 18_000])
def test_answer_reservation_includes_the_configured_overhead(overhead: int) -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    executor = make_provider_operation_executor()
    service, generator = make_service(
        unit_of_work,
        make_answer_proposal(),
        provider_operation_executor=executor,
        generation_input_overhead_units=overhead,
    )
    result = service.generate(make_context(), make_retrieval_result())
    assert result.answer.state is AnswerState.STREAMED
    attempts = [
        call.args[1]
        for call in executor.execute.call_args_list
        if call.args[1].operation.value == "ANSWER_GENERATION"
    ]
    assert len(attempts) == 1
    generation_input = generator.calls[0]
    assert attempts[0].maximum_usage.input_units == (
        overhead
        + len(generation_input.question.encode("utf-8"))
        + sum(len(source.text.encode("utf-8")) for source in generation_input.sources)
    )
    assert attempts[0].maximum_usage.output_units == 2_000


def test_generator_provider_failure_opens_no_answer_transaction() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    provider_error = AnswerGenerationProviderTransientError("safe generation failure")
    service, generator = make_service(
        unit_of_work,
        make_answer_proposal(),
        generator_error=provider_error,
    )

    with pytest.raises(AnswerGenerationProviderTransientError) as captured:
        service.generate(make_context(), make_retrieval_result())

    assert captured.value is provider_error
    assert len(generator.calls) == 1
    assert generator.transaction_was_open is False
    assert unit_of_work.enter_count == 0
    unit_of_work.research_mock.add_answer.assert_not_called()


def test_context_callback_matches_exact_generator_input_before_provider_failure() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    service, generator = make_service(
        unit_of_work,
        make_answer_proposal(),
        generator_error=AnswerGenerationProviderTransientError("safe generation failure"),
    )
    observed: list[AnswerGenerationInput] = []

    def observe(generation_input: AnswerGenerationInput) -> None:
        assert not generator.calls
        assert not unit_of_work.is_open
        observed.append(generation_input)

    with pytest.raises(AnswerGenerationProviderTransientError):
        service.generate(make_context(), make_retrieval_result(), on_context=observe)

    assert observed == generator.calls
    assert observed[0].sources[0].text == SOURCE_TEXT
    assert observed[0].sources[0].document_id == DOCUMENT_ID
    assert observed[0].sources[0].chunk_id == CHUNK_ID


def test_foreign_workspace_never_publishes_context() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    service, generator = make_service(unit_of_work, make_answer_proposal())
    observed: list[AnswerGenerationInput] = []
    foreign_context = make_context().model_copy(update={"workspace_id": UUID(int=999)})

    with pytest.raises(ValueError, match="outside the active workspace"):
        service.generate(foreign_context, make_retrieval_result(), on_context=observed.append)

    assert observed == []
    assert generator.calls == []


def test_context_preparation_alone_rejects_a_foreign_workspace_without_model_calls() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    service, generator = make_service(unit_of_work, make_answer_proposal())
    foreign_context = make_context().model_copy(update={"workspace_id": UUID(int=999)})
    with pytest.raises(ValueError, match="outside the active workspace"):
        service.prepare_generation_input(foreign_context, make_retrieval_result())
    assert generator.calls == []


@pytest.mark.parametrize("source_limit", [0, 1, 2])
def test_hybrid_generation_fits_context_before_model_call(
    monkeypatch: pytest.MonkeyPatch, source_limit: int
) -> None:
    original = make_retrieval_result()
    first_candidate = original.candidates[0]
    first_source = original.sources[0]
    other_candidate = first_candidate.model_copy(
        update={"id": UUID(int=201), "chunk_id": UUID(int=202), "rank": 2}
    )
    other_source = first_source.model_copy(
        update={"retrieval_candidate_id": other_candidate.id, "chunk_id": other_candidate.chunk_id}
    )
    hybrid = ResearchRetrievalResult(
        request=original.request,
        retrieval_run=original.retrieval_run.model_copy(
            update={
                "mode": RetrievalMode.DUAL_LANE,
                "embedding_config_version": "test-embedding-v1",
                "dense_index_config_version": "test-index-v1",
                "selector_config_version": "test-hybrid-v1",
                "dense_candidate_limit": 10,
                "context_chunk_limit": 2,
                "context_character_limit": 1000,
            }
        ),
        candidates=(first_candidate, other_candidate),
        sources=(first_source, other_source),
    )
    builder = create_autospec(AnswerGenerationInputBuilder, instance=True)
    builder.build.side_effect = lambda _, result: (
        GenerateValidatedAnswerService._build_generation_input(result)
    )
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = OpenTelemetryOperationTracer(provider.get_tracer("test.context"), provider=provider)
    service, generator = make_service(
        RecordingAnswerValidationUnitOfWork(),
        make_answer_proposal(),
        generation_input_builder=builder,
        tracer=tracer,
    )
    preflight_sizes: list[int] = []
    observed: list[AnswerGenerationInput] = []

    def preflight(generation_input: AnswerGenerationInput) -> None:
        size = len(generation_input.sources)
        preflight_sizes.append(size)
        if size > source_limit:
            raise CitableUnitLimitError(
                "test metadata budget exceeded",
                details=CitableUnitLimitDetails(
                    kind="input_metadata", observed=size + 10, limit=source_limit + 10
                ),
            )

    monkeypatch.setattr(generator, "preflight", preflight, raising=False)
    try:
        with tracer.start_span("research.answer"):
            if source_limit == 0:
                with pytest.raises(CitableUnitLimitError):
                    service.generate(make_context(), hybrid, on_context=observed.append)
            else:
                service.generate(make_context(), hybrid, on_context=observed.append)
        context_span, parent_span = exporter.get_finished_spans()
    finally:
        tracer.close()

    assert context_span.name == "research.context"
    assert context_span.parent == parent_span.context
    assert EVIDENCE_TEXT not in context_span.to_json()
    if source_limit == 0:
        assert context_span.attributes == {"candidate.count": 2, "error.type": "operation_failed"}
        assert context_span.status.status_code is StatusCode.ERROR
        assert "test metadata budget exceeded" not in context_span.to_json()
        assert preflight_sizes == [2, 1]
        assert observed == generator.calls == []
        return
    assert context_span.attributes == {"candidate.count": 2, "chunk.count": source_limit}
    assert preflight_sizes == ([2, 1] if source_limit == 1 else [2])
    assert observed == generator.calls
    assert [source.chunk_id for source in observed[0].sources] == [
        source.chunk_id for source in hybrid.sources[:source_limit]
    ]


def test_m1_generation_accounts_provider_usage_before_answer_transaction() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    executor = make_provider_operation_executor()
    service, generator = make_service(
        unit_of_work,
        make_answer_proposal(),
        provider_operation_executor=executor,
    )

    service.generate(make_context(), make_retrieval_result())

    generation_call = next(
        call
        for call in executor.execute.call_args_list
        if call.args[1].operation.value == "ANSWER_GENERATION"
    )
    accounting_context, attempt = generation_call.args[:2]
    assert accounting_context == make_context()
    assert attempt.correlation_id == REQUEST_ID
    assert attempt.research_request_id == REQUEST_ID
    assert attempt.processing_run_id is None
    assert attempt.operation.value == "ANSWER_GENERATION"
    assert attempt.configuration_version == "m0.0-generation-v1"
    assert attempt.maximum_usage == ProviderUsage(
        input_units=(16_000 + len(QUESTION.encode("utf-8")) + len(SOURCE_TEXT.encode("utf-8"))),
        output_units=2_000,
    )
    assert generator.transaction_was_open is False


def test_m1_statement_support_accounts_usage_outside_answer_transaction() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    executor = make_provider_operation_executor()
    service, _ = make_service(
        unit_of_work,
        make_answer_proposal(),
        provider_operation_executor=executor,
    )

    transaction_states: list[bool] = []

    def execute_provider_call(*args: object, **kwargs: object) -> object:
        transaction_states.append(unit_of_work.is_open)
        provider_call = cast(Callable[[], object], args[2])
        return provider_call()

    executor.execute.side_effect = execute_provider_call

    service.generate(make_context(), make_retrieval_result())

    support_call = next(
        call
        for call in executor.execute.call_args_list
        if call.args[1].operation.value == "STATEMENT_SUPPORT"
    )
    accounting_context, attempt = support_call.args[:2]
    assert accounting_context == make_context()
    assert attempt.correlation_id == REQUEST_ID
    assert attempt.research_request_id == REQUEST_ID
    assert attempt.processing_run_id is None
    assert attempt.configuration_version == "openai-gpt-5.6-terra-low-support-v1"
    assert attempt.maximum_usage == ProviderUsage(
        input_units=(16_000 + len(STATEMENT.encode("utf-8")) + len(EVIDENCE_TEXT.encode("utf-8"))),
        output_units=1_000,
    )
    assert transaction_states == [False, False]
    assert unit_of_work.enter_count == 2
    assert unit_of_work.committed is True


def test_m1_generation_budget_rejection_calls_neither_generator_nor_database() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    executor = make_provider_operation_executor()
    executor.execute.side_effect = ProviderBudgetExceededError("monthly provider budget exceeded")
    service, generator = make_service(
        unit_of_work,
        make_answer_proposal(),
        provider_operation_executor=executor,
    )

    with pytest.raises(ProviderBudgetExceededError, match="monthly provider budget"):
        service.generate(make_context(), make_retrieval_result())

    assert generator.calls == []
    assert unit_of_work.enter_count == 0
    unit_of_work.research_mock.add_answer.assert_not_called()


def test_support_provider_failure_persists_no_partial_answer_content() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    provider_error = StatementSupportProviderTransientError("safe support failure")
    support_evaluator = FailingStatementSupportEvaluator(provider_error)
    service, _ = make_service(
        unit_of_work,
        make_answer_proposal(),
        support_evaluator=support_evaluator,
    )

    with pytest.raises(StatementSupportProviderTransientError) as captured:
        service.generate(make_context(), make_retrieval_result())

    assert captured.value is provider_error
    assert support_evaluator.calls == 1
    assert unit_of_work.enter_count == 1
    assert unit_of_work.committed is False
    assert unit_of_work.rolled_back is False
    unit_of_work.research_mock.add_statements.assert_not_called()
    unit_of_work.evidence_mock.add_statement_evidence.assert_not_called()
    unit_of_work.evidence_mock.add_answer_validations.assert_not_called()


def test_valid_answer_persists_only_validated_content_in_one_unit_of_work() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    canonical_span_id = UUID(int=203)
    unit_of_work.evidence_mock.get_or_add_span.side_effect = lambda _context, span: span.model_copy(
        update={"id": canonical_span_id}
    )
    service, generator = make_service(unit_of_work, make_answer_proposal())
    progress_stages: list[str] = []
    retrieval = make_retrieval_result()
    other_candidate = retrieval.candidates[0].model_copy(
        update={"id": UUID(int=201), "chunk_id": UUID(int=202), "rank": 2}
    )
    other_source = retrieval.sources[0].model_copy(
        update={"retrieval_candidate_id": other_candidate.id, "chunk_id": other_candidate.chunk_id}
    )
    retrieval = ResearchRetrievalResult(
        request=retrieval.request,
        retrieval_run=retrieval.retrieval_run,
        candidates=(*retrieval.candidates, other_candidate),
        sources=(other_source, *retrieval.sources),
    )

    result = service.generate(
        make_context(),
        retrieval,
        progress=lambda request_id, stage: progress_stages.append(f"{request_id}:{stage}"),
    )

    assert progress_stages == [
        f"{REQUEST_ID}:GENERATING_ANSWER",
        f"{REQUEST_ID}:VALIDATING_EVIDENCE",
        f"{REQUEST_ID}:SAVING_RESULT",
    ]
    assert generator.transaction_was_open is False
    assert unit_of_work.enter_count == 2
    assert generator.calls[0].sources[1].text == SOURCE_TEXT
    assert unit_of_work.committed is True
    assert unit_of_work.rolled_back is False
    assert unit_of_work.flush_count == 1
    assert result.answer.state is AnswerState.STREAMED
    assert result.answer.rendered_text == STATEMENT
    assert (
        result.answer.rendered_text != "Untrusted generator rendering that must not be persisted."
    )
    assert len(result.statements) == 1
    assert len(result.evidence_spans) == 1
    assert result.evidence_spans[0].exact_text == EVIDENCE_TEXT
    assert len(result.statement_evidence) == 1
    assert result.statement_evidence[0].evidence_span_id == canonical_span_id
    assert result.citation_context_ranks == {result.statement_evidence[0].id: 2}
    assert all(validation.passed for validation in result.validations)

    states = [
        call.args[1].state for call in unit_of_work.research_mock.update_answer.call_args_list
    ]
    assert states == [
        AnswerState.RETRIEVING,
        AnswerState.GENERATING,
        AnswerState.VALIDATING,
        AnswerState.STREAMED,
    ]
    unit_of_work.research_mock.add_statements.assert_called_once()
    unit_of_work.evidence_mock.get_or_add_span.assert_called_once()
    unit_of_work.evidence_mock.add_span.assert_not_called()
    unit_of_work.evidence_mock.add_statement_evidence.assert_called_once()
    unit_of_work.evidence_mock.add_answer_validations.assert_called_once()


def test_lifecycle_binds_the_retrieval_run_only_from_the_generating_state() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    service, _ = make_service(unit_of_work, make_answer_proposal())
    retrieval = make_retrieval_result()

    service.generate(make_context(), retrieval)

    snapshots = [call.args[1] for call in unit_of_work.research_mock.update_answer.call_args_list]
    assert [(item.state, item.retrieval_run_id) for item in snapshots] == [
        (AnswerState.RETRIEVING, None),
        (AnswerState.GENERATING, retrieval.retrieval_run.id),
        (AnswerState.VALIDATING, retrieval.retrieval_run.id),
        (AnswerState.STREAMED, retrieval.retrieval_run.id),
    ]


def test_valid_partial_answer_retains_cited_content() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    proposal = make_answer_proposal().model_copy(update={"coverage_status": CoverageStatus.PARTIAL})
    service, _ = make_service(unit_of_work, proposal)

    result = service.generate(make_context(), make_retrieval_result())

    assert result.answer.state is AnswerState.STREAMED
    assert result.answer.coverage_status is CoverageStatus.PARTIAL
    assert result.answer.rendered_text == STATEMENT
    assert len(result.statement_evidence) == 1
    assert result.evidence_spans[0].exact_text == EVIDENCE_TEXT
    assert unit_of_work.committed is True


def test_source_becoming_inactive_during_support_check_rejects_answer() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    evaluator = DeterministicFixtureStatementSupportEvaluator(
        [FixtureStatementSupportRule(statement=STATEMENT, evidence_text=EVIDENCE_TEXT)]
    )
    support_calls = 0

    class DeactivatingSupportEvaluator:
        def evaluate(
            self,
            statement: str,
            evidence_texts: Sequence[str],
        ) -> StatementSupportResult:
            nonlocal support_calls
            assert unit_of_work.is_open is False
            support_calls += 1
            unit_of_work.source_reader.active = False
            return evaluator.evaluate(statement, evidence_texts)

    service, _ = make_service(
        unit_of_work,
        make_answer_proposal(),
        support_evaluator=DeactivatingSupportEvaluator(),
    )

    result = service.generate(make_context(), make_retrieval_result())

    assert support_calls == 1
    assert result.answer.state is AnswerState.REJECTED
    assert result.statements == ()
    assert result.evidence_spans == ()
    assert any(not finding.passed for finding in result.validations)
    unit_of_work.research_mock.add_statements.assert_not_called()


@pytest.mark.parametrize("changed_source", [False, True])
@pytest.mark.parametrize(
    "observation_question", [None, "What operating ARR was reported for November 6, 2026?"]
)
@pytest.mark.parametrize(
    ("document_context", "batch_contextual_support", "reject_first", "check_question"),
    [
        (False, False, False, False),
        (True, False, False, False),
        (True, True, False, False),
        (True, True, True, False),
        (True, True, False, True),
        (True, True, True, True),
    ],
)
def test_contextual_support_is_accounted_outside_transactions_and_rechecked(
    changed_source: bool,
    reject_first: bool,
    check_question: bool,
    document_context: bool,
    batch_contextual_support: bool,
    observation_question: str | None,
) -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    executor = make_provider_operation_executor()
    inputs: list[ContextualStatementSupportInput] = []
    current_source = make_canonical_source()
    if document_context:
        processing_id = UUID(int=100)
        header = "Northstar Grid Analytics. Financial report."
        current_source = current_source.model_copy(
            update={
                "processing_run_id": processing_id,
                "document_attribution_context": OriginalSupportContext(
                    policy_version=M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION,
                    workspace_id=WORKSPACE_ID,
                    processing_run_id=processing_id,
                    document_id=DOCUMENT_ID,
                    document_version_id=VERSION_ID,
                    structure_block_id=UUID(int=101),
                    start_character=0,
                    end_character=len(header),
                    text=header,
                ),
            }
        )

    class MutableSourceReader:
        def get_source(
            self, context: WorkspaceContext, retrieval_run_id: UUID, retrieval_candidate_id: UUID
        ) -> CanonicalEvidenceSource:
            return current_source

    class ContextualEvaluator:
        def evaluate(self, statement: str, evidence_texts: Sequence[str]) -> StatementSupportResult:
            raise AssertionError("the contextual path must not use the M1 support input")

        def evaluate_contextual(
            self, request: ContextualStatementSupportInput
        ) -> StatementSupportResult:
            assert not batch_contextual_support
            self.record_request(request)
            return DeterministicFixtureStatementSupportEvaluator(
                [FixtureStatementSupportRule(statement=STATEMENT, evidence_text=EVIDENCE_TEXT)]
            ).evaluate(
                request.statement, tuple(item.reference.exact_text for item in request.evidence)
            )

        def evaluate_contextual_batch(
            self, requests: ContextualSupportBatch
        ) -> StatementSupportBatchResult:
            assert batch_contextual_support
            assert list(requests) == [0, 1]
            for request in requests.values():
                assert request.evidence[0].reference.exact_text == EVIDENCE_TEXT
                self.record_request(request)
            return StatementSupportBatchResult(
                fulfillment=(
                    QuestionFulfillment(status="partial", reason="One requested figure is missing.")
                    if check_question
                    else None
                ),
                judgments={
                    ordinal: StatementSupportJudgment(
                        decision=StatementSupportDecision(
                            supported=not (reject_first and ordinal == 0)
                        )
                    )
                    for ordinal in requests
                },
                usage=ProviderUsage(input_units=200, output_units=40),
            )

        def record_request(self, request: ContextualStatementSupportInput) -> None:
            nonlocal current_source
            assert not unit_of_work.is_open
            inputs.append(request)
            if changed_source:
                # Change only the non-cited prefix, preserving the exact citation and its range.
                if document_context:
                    attribution = current_source.document_attribution_context
                    assert attribution is not None
                    current_source = current_source.model_copy(
                        update={
                            "document_attribution_context": attribution.model_copy(
                                update={
                                    "text": attribution.text.replace("Financial", "Synthetic"),
                                }
                            ),
                        }
                    )
                else:
                    current_source = current_source.model_copy(
                        update={
                            "structure_block_text": SOURCE_TEXT.replace("Financial", "Synthetic"),
                        }
                    )

    unit_of_work.evidence_sources = MutableSourceReader()
    proposal = make_answer_proposal()
    if batch_contextual_support:
        (first,) = proposal.statements
        second = first.model_copy(update={"text": "A second statement with the same source."})
        proposal = proposal.model_copy(update={"statements": (first, second)})
    service, _ = make_service(
        unit_of_work,
        proposal,
        support_evaluator=ContextualEvaluator(),
        support_context_builder=(
            build_document_contextual_support_input
            if document_context
            else build_contextual_support_input
        ),
        batch_contextual_support=batch_contextual_support,
        validation_version=FULFILLMENT_VALIDATION if check_question else "m0.0-evidence-v1",
        provider_operation_executor=executor,
    )
    retrieval = make_retrieval_result()
    if observation_question is not None:
        retrieval = retrieval.model_copy(
            update={
                "request": retrieval.request.model_copy(update={"question": observation_question})
            }
        )
    warnings: list[EvidenceValidationDecision] = []
    result = service.generate(
        make_context(), retrieval, on_rejection=lambda _, d: warnings.append(d)
    )
    if reject_first and not changed_source:
        assert result.answer.coverage_status is CoverageStatus.PARTIAL
        assert result.answer.rendered_text == "A second statement with the same source."
        assert [s.ordinal for s in result.statements] == [0]
        assert result.statement_evidence[0].answer_statement_id == result.statements[0].id
        assert all(v.passed for v in result.validations)
        assert [f.statement_ordinal for f in warnings[0].findings if not f.passed] == [0, None]
    assert all(
        item.fulfillment_question == (retrieval.request.search_question if check_question else None)
        for item in inputs
    )
    if check_question and not changed_source:
        assert result.answer.coverage_status is CoverageStatus.PARTIAL
        assert all(
            v.validation_config_version == FULFILLMENT_VALIDATION for v in result.validations
        )
    assert len(inputs) == (2 if batch_contextual_support else 1)
    assert all(
        request.observation_question == (observation_question if batch_contextual_support else None)
        for request in inputs
    )
    support_attempts = [
        call.args[1]
        for call in executor.execute.call_args_list
        if call.args[1].operation.value == "STATEMENT_SUPPORT"
    ]
    assert len(support_attempts) == 1
    serialized_inputs = sum(len(request.model_dump_json().encode("utf-8")) for request in inputs)
    if batch_contextual_support:
        assert support_attempts[0].maximum_usage.input_units > 16_000 + serialized_inputs
        assert support_attempts[0].maximum_usage.output_units == 2_000
    else:
        assert support_attempts[0].maximum_usage.input_units == 16_000 + serialized_inputs
    assert result.answer.state is (AnswerState.REJECTED if changed_source else AnswerState.STREAMED)
    if changed_source:
        assert result.evidence_spans == ()
        unit_of_work.research_mock.add_statements.assert_not_called()
    else:
        assert len(result.evidence_spans) == 1
        assert result.evidence_spans[0].exact_text == EVIDENCE_TEXT
        assert result.evidence_spans[0].start_character == REFERENCE_START


def test_insufficient_answer_uses_application_message_without_evidence_records() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    proposal = UnvalidatedGeneratedAnswer(
        coverage_status=CoverageStatus.INSUFFICIENT,
        rendered_text="Untrusted generator explanation.",
        statements=(),
        missing_information="Untrusted missing-information explanation.",
    )
    service, _ = make_service(unit_of_work, proposal)

    result = service.generate(make_context(), make_retrieval_result())

    assert result.answer.state is AnswerState.INSUFFICIENT
    assert result.answer.rendered_text == SAFE_INSUFFICIENT_MESSAGE
    assert result.statements == ()
    assert result.evidence_spans == ()
    assert result.statement_evidence == ()
    unit_of_work.research_mock.add_statements.assert_not_called()
    unit_of_work.evidence_mock.add_span.assert_not_called()
    unit_of_work.evidence_mock.add_statement_evidence.assert_not_called()
    unit_of_work.evidence_mock.add_answer_validations.assert_called_once()


def test_rejected_answer_stores_findings_without_generated_content() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    tampered_text = "X" + EVIDENCE_TEXT[1:]
    service, _ = make_service(
        unit_of_work,
        make_answer_proposal(exact_text=tampered_text),
    )

    result = service.generate(make_context(), make_retrieval_result())

    assert result.answer.state is AnswerState.REJECTED
    assert result.answer.rendered_text is None
    assert result.statements == ()
    assert result.evidence_spans == ()
    assert result.statement_evidence == ()
    assert all(validation.answer_statement_id is None for validation in result.validations)
    assert any(not validation.passed for validation in result.validations)
    unit_of_work.research_mock.add_statements.assert_not_called()
    unit_of_work.evidence_mock.add_span.assert_not_called()
    unit_of_work.evidence_mock.add_statement_evidence.assert_not_called()


def test_rejected_answer_reports_final_decision_only_after_commit() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    reports: list[tuple[UnvalidatedGeneratedAnswer, EvidenceValidationDecision]] = []

    def record_rejection(
        proposal: UnvalidatedGeneratedAnswer,
        decision: EvidenceValidationDecision,
    ) -> None:
        assert unit_of_work.committed is True
        assert unit_of_work.is_open is False
        reports.append((proposal, decision))

    service, _ = make_service(
        unit_of_work,
        make_answer_proposal(),
        support_evaluator=DeterministicFixtureStatementSupportEvaluator(
            [FixtureStatementSupportRule(statement="Different claim", evidence_text=EVIDENCE_TEXT)]
        ),
        rejection_diagnostic=record_rejection,
    )

    request_reports: list[tuple[UnvalidatedGeneratedAnswer, EvidenceValidationDecision]] = []

    def record_request_rejection(
        proposal: UnvalidatedGeneratedAnswer, decision: EvidenceValidationDecision
    ) -> None:
        assert unit_of_work.committed is True
        assert unit_of_work.is_open is False
        request_reports.append((proposal, decision))

    result = service.generate(
        make_context(), make_retrieval_result(), on_rejection=record_request_rejection
    )

    assert result.answer.state is AnswerState.REJECTED
    assert len(reports) == 1
    assert request_reports == reports
    assert reports[0][0].statements[0].text == STATEMENT
    assert [
        (finding.rule.value, finding.statement_ordinal)
        for finding in reports[0][1].findings
        if not finding.passed
    ] == [
        ("STATEMENT_SUPPORT", 0),
        ("COVERAGE", None),
    ]


def test_accepted_answer_does_not_report_a_rejection() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    reports: list[EvidenceValidationDecision] = []
    service, _ = make_service(
        unit_of_work,
        make_answer_proposal(),
        rejection_diagnostic=lambda _proposal, decision: reports.append(decision),
    )

    result = service.generate(
        make_context(),
        make_retrieval_result(),
        on_rejection=lambda _proposal, decision: reports.append(decision),
    )

    assert result.answer.state is AnswerState.STREAMED
    assert reports == []


def test_persistence_failure_leaves_the_unit_of_work_uncommitted() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    unit_of_work.evidence_mock.add_answer_validations.side_effect = RuntimeError(
        "validation write failed"
    )
    reports: list[EvidenceValidationDecision] = []
    service, _ = make_service(
        unit_of_work,
        make_answer_proposal(exact_text="X" + EVIDENCE_TEXT[1:]),
        rejection_diagnostic=lambda _proposal, decision: reports.append(decision),
    )

    with pytest.raises(RuntimeError, match="validation write failed"):
        service.generate(make_context(), make_retrieval_result())

    assert unit_of_work.committed is False
    assert unit_of_work.rolled_back is True
    assert reports == []


def test_result_contract_rejects_a_cross_workspace_aggregate_record() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    service, _ = make_service(unit_of_work, make_answer_proposal())
    result = service.generate(make_context(), make_retrieval_result())
    foreign_span = result.evidence_spans[0].model_copy(update={"workspace_id": UUID(int=999)})

    with pytest.raises(ValidationError, match="crosses a workspace boundary"):
        ValidatedAnswerResult.model_validate(
            {
                **result.model_dump(),
                "evidence_spans": (foreign_span,),
            }
        )


def test_incognito_validates_and_streams_without_writing_answers() -> None:
    uow = RecordingAnswerValidationUnitOfWork()
    service, _ = make_service(uow, make_answer_proposal())
    retrieval = make_retrieval_result()
    request = retrieval.request.model_copy(update={"incognito": True})
    result = service.generate(make_context(), retrieval.model_copy(update={"request": request}))
    assert result.answer.state is AnswerState.STREAMED
    assert result.answer.rendered_text == STATEMENT
    assert result.validations and all(check.passed for check in result.validations)
    assert result.evidence_spans[0].exact_text == EVIDENCE_TEXT
    uow.research_mock.add_answer.assert_not_called()
    uow.research_mock.update_answer.assert_not_called()
    uow.research_mock.add_statements.assert_not_called()
    uow.evidence_mock.add_statement_evidence.assert_not_called()
    uow.evidence_mock.add_answer_validations.assert_not_called()


def test_partial_support_cannot_override_invalid_span() -> None:
    uow = RecordingAnswerValidationUnitOfWork()
    proposal = make_answer_proposal()
    invalid = make_answer_proposal(exact_text="not in the source").statements[0]
    service, _ = make_service(
        uow, proposal.model_copy(update={"statements": (*proposal.statements, invalid)})
    )
    result = service.generate(make_context(), make_retrieval_result())
    assert result.answer.state is AnswerState.REJECTED
    assert not result.statements
    uow.research_mock.add_statements.assert_not_called()
    assert not uow.research_mock.update_answer.call_args.kwargs["support_warnings"]


@pytest.mark.parametrize("mixed", [False, True])
def test_review_only_warnings_preserve_order_without_becoming_evidence(mixed: bool) -> None:
    uow = RecordingAnswerValidationUnitOfWork()
    proposal = make_answer_proposal()
    accepted = proposal.statements[0]
    rejected = accepted.model_copy(update={"text": "An unsupported inference."})
    statements = (rejected, accepted) if mixed else (rejected,)
    service, _ = make_service(uow, proposal.model_copy(update={"statements": statements}))
    result = service.generate(make_context(), make_retrieval_result())
    warnings = uow.research_mock.update_answer.call_args.kwargs["support_warnings"]
    assert len(warnings) == 1
    assert (warnings[0].ordinal, warnings[0].text) == (0, rejected.text)
    assert warnings[0].passages[0].candidate_id == rejected.evidence[0].retrieval_candidate_id
    assert [s.text for s in result.statements] == ([accepted.text] if mixed else [])
    assert rejected.text not in (result.answer.rendered_text or "")
    assert len(result.statement_evidence) == int(mixed)
