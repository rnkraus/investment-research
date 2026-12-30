"""Provider-accounted answer generation, evidence validation, and persistence."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import NamedTuple
from uuid import UUID, uuid4

from investment_research.modules.evidence.application import ValidateGeneratedAnswerService
from investment_research.modules.evidence.contracts import (
    FULFILLMENT_VALIDATION,
    CanonicalEvidenceSource,
    ContextualStatementSupportInput,
    EvidenceValidationDecision,
    EvidenceValidationProfile,
    QuestionFulfillment,
    StatementSupportBatchResult,
    StatementSupportDecision,
    StatementSupportJudgment,
    StatementSupportResult,
    ValidationFinding,
)
from investment_research.modules.evidence.domain import (
    AnswerValidation,
    EvidenceRelationship,
    EvidenceSpan,
    StatementEvidence,
    ValidationRule,
)
from investment_research.modules.evidence.ports import (
    BatchContextualStatementSupportEvaluator,
    CanonicalEvidenceSourceReader,
    ContextualStatementSupportEvaluator,
    ContextualSupportBatch,
    EvaluateContextualSupportBatch,
    EvidenceRepository,
    StatementSupportContextBuilder,
    StatementSupportEvaluator,
    StatementSupportProviderConfigurationError,
    StatementSupportProviderContractError,
    StatementSupportProviderRefusalError,
    StatementSupportProviderTransientError,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import (
    ExecuteProviderOperationService,
    ProviderCostPolicy,
    ProviderOperationAttempt,
    trace_operation,
)
from investment_research.modules.operations.domain import (
    ProviderOperationErrorCode,
    ProviderOperationKind,
    ProviderUsage,
)
from investment_research.modules.operations.ports import OperationTracer, TraceAttributes
from investment_research.modules.research.citable_unit_contracts import CitableUnitLimitError
from investment_research.modules.research.contracts import (
    AnswerGenerationInput,
    AnswerGenerationProfile,
    AnswerGenerationSource,
    ExactAnswerRequest,
    PreparedGenerationInput,
    ResearchContext,
    ResearchProgressStage,
    ResearchRetrievalResult,
    ResearchSourceHit,
    UnvalidatedGeneratedAnswer,
    ValidatedAnswerResult,
)
from investment_research.modules.research.conversation_records import SupportWarning, WarningRange
from investment_research.modules.research.domain import (
    Answer,
    AnswerState,
    AnswerStatement,
    CoverageStatus,
    ResearchScopeError,
    StatementSupportStatus,
    StatementType,
)
from investment_research.modules.research.errors import ResearchSourceIneligibleError
from investment_research.modules.research.focus_selection import trim_for_budget
from investment_research.modules.research.ports import (
    AnswerGenerationInputBuilder,
    AnswerGenerationPreflight,
    AnswerGenerationProviderConfigurationError,
    AnswerGenerationProviderContractError,
    AnswerGenerationProviderRefusalError,
    AnswerGenerationProviderTransientError,
    AnswerGenerator,
    AnswerRequestRenderer,
    AnswerValidationUnitOfWork,
    AnswerValidationUnitOfWorkFactory,
    ResearchRepository,
)
from investment_research.modules.search.domain import RetrievalMode
from investment_research.modules.search.observation_dates import requested_observation_date

type Clock = Callable[[], datetime]
type IdentifierFactory = Callable[[], UUID]
type SupportKey = tuple[str, tuple[str, ...]] | ContextualStatementSupportInput
type RejectionDiagnostic = Callable[[UnvalidatedGeneratedAnswer, EvidenceValidationDecision], None]


@dataclass(frozen=True, slots=True)
class _SnapshotEvidenceSourceReader:
    """Serve one detached, workspace-scoped snapshot during provider evaluation."""

    workspace_id: UUID
    retrieval_run_id: UUID
    sources: dict[UUID, CanonicalEvidenceSource | None]

    def get_source(
        self,
        context: WorkspaceContext,
        retrieval_run_id: UUID,
        retrieval_candidate_id: UUID,
    ) -> CanonicalEvidenceSource | None:
        if context.workspace_id != self.workspace_id or retrieval_run_id != self.retrieval_run_id:
            return None
        return self.sources.get(retrieval_candidate_id)


class _RecordingStatementSupportEvaluator:
    """Call the provider outside the answer transaction and retain typed decisions."""

    def __init__(self, evaluator: StatementSupportEvaluator) -> None:
        self._evaluator = evaluator
        self.results: dict[SupportKey, StatementSupportResult] = {}
        self.batch_inputs: ContextualSupportBatch = {}
        self.fulfillment: QuestionFulfillment | None = None
        self.batch_judgments: dict[int, StatementSupportJudgment] = {}

    def evaluate(self, statement: str, evidence_texts: Sequence[str]) -> StatementSupportResult:
        key = (statement, tuple(evidence_texts))
        result = self._evaluator.evaluate(statement, evidence_texts)
        self.results[key] = result
        return result

    def evaluate_contextual(
        self, request: ContextualStatementSupportInput
    ) -> StatementSupportResult:
        if not isinstance(self._evaluator, ContextualStatementSupportEvaluator):
            raise StatementSupportProviderConfigurationError("contextual support is unavailable")
        result = self._evaluator.evaluate_contextual(request)
        self.results[request] = result
        return result

    def evaluate_batch(
        self, requests: ContextualSupportBatch
    ) -> dict[int, StatementSupportJudgment]:
        if not isinstance(self._evaluator, BatchContextualStatementSupportEvaluator):
            raise StatementSupportProviderConfigurationError("batched support is unavailable")
        result = self._evaluator.evaluate_contextual_batch(requests)
        required = any(item.fulfillment_question is not None for item in requests.values())
        if required != (result.fulfillment is not None):
            raise StatementSupportProviderContractError("unexpected fulfillment response")
        self.fulfillment = result.fulfillment
        self.batch_inputs = requests.copy()
        self.batch_judgments = result.judgments
        return result.judgments

    def replay_batch(self, requests: ContextualSupportBatch) -> dict[int, StatementSupportJudgment]:
        unsupported = StatementSupportJudgment(decision=StatementSupportDecision(supported=False))
        return {
            ordinal: (
                self.batch_judgments[ordinal]
                if self.batch_inputs.get(ordinal) == request
                else unsupported
            )
            for ordinal, request in requests.items()
        }


def _support_warnings(
    proposal: UnvalidatedGeneratedAnswer,
    decision: EvidenceValidationDecision,
) -> tuple[SupportWarning[WarningRange], ...]:
    reasons = {
        f.statement_ordinal: f.support_reason or f.reason or "Insufficient support."
        for f in decision.findings
        if not f.passed and f.rule is ValidationRule.STATEMENT_SUPPORT
    }
    return tuple(
        SupportWarning[WarningRange](
            ordinal=index,
            text=statement.text,
            reason=reasons[index],
            passages=tuple(
                WarningRange(
                    candidate_id=ref.retrieval_candidate_id,
                    start=ref.start_character,
                    end=ref.end_character,
                    sha256=sha256(ref.exact_text.encode()).hexdigest(),
                )
                for ref in statement.evidence
            ),
        )
        for index, statement in enumerate(proposal.statements)
        if index in reasons
    )


def _apply_fulfillment(
    decision: EvidenceValidationDecision, assessment: QuestionFulfillment | None
) -> EvidenceValidationDecision:
    """Only restrict an answer that already passed canonical support validation."""
    if not decision.accepted or not decision.statements:
        return decision
    if assessment is None:
        raise StatementSupportProviderContractError("missing question assessment")
    if assessment.status == "none":
        return EvidenceValidationDecision(
            accepted=False,
            coverage_status=None,
            statements=(),
            findings=tuple(
                ValidationFinding(
                    rule=ValidationRule.COVERAGE,
                    passed=False,
                    reason="Supported statements do not answer the question.",
                )
                if finding.rule is ValidationRule.COVERAGE
                else finding
                for finding in decision.findings
            ),
        )
    if assessment.status == "partial" and decision.coverage_status is CoverageStatus.COMPLETE:
        return decision.model_copy(update={"coverage_status": CoverageStatus.PARTIAL})
    return decision


class _PreValidation(NamedTuple):
    """Snapshot decision plus the recorded support judgments it may replay."""

    decision: EvidenceValidationDecision
    support_evaluator: _RecordingStatementSupportEvaluator
    observation_question: str | None


@dataclass(frozen=True, slots=True)
class _RecordedStatementSupportEvaluator:
    """Fail closed when final canonical evidence lacks a matching paid decision."""

    results: dict[SupportKey, StatementSupportResult]

    def evaluate(self, statement: str, evidence_texts: Sequence[str]) -> StatementSupportResult:
        return self._result_for((statement, tuple(evidence_texts)))

    def evaluate_contextual(
        self, request: ContextualStatementSupportInput
    ) -> StatementSupportResult:
        return self._result_for(request)

    def _result_for(self, key: SupportKey) -> StatementSupportResult:
        result = self.results.get(key)
        if result is not None:
            return result
        return StatementSupportResult(
            decision=StatementSupportDecision(supported=False),
            usage=ProviderUsage(input_units=0, output_units=0),
        )


@dataclass(frozen=True, slots=True)
class AnswerGenerationAccountingProfile:
    """Provider identity, unit bounds, and reviewed pricing for answer generation."""

    provider: str
    model: str
    input_overhead_units: int
    maximum_output_units: int
    cost_policy: ProviderCostPolicy

    def __post_init__(self) -> None:
        """Require positive integer bounds without accepting booleans as integers."""

        for value in (self.input_overhead_units, self.maximum_output_units):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError("answer-generation accounting bounds must be positive integers")


@dataclass(frozen=True, slots=True)
class StatementSupportAccountingProfile:
    """Provider identity, unit bounds, configuration, and pricing for statement support."""

    provider: str
    model: str
    configuration_version: str
    input_overhead_units: int
    maximum_output_units: int
    cost_policy: ProviderCostPolicy

    def __post_init__(self) -> None:
        """Require positive integer bounds without accepting booleans as integers."""

        for value in (self.input_overhead_units, self.maximum_output_units):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError("statement-support accounting bounds must be positive integers")


@dataclass(frozen=True, slots=True)
class _AccountedStatementSupportEvaluator:
    """Apply the canonical provider-operation boundary to one support evaluator."""

    context: WorkspaceContext
    research_request_id: UUID
    evaluator: StatementSupportEvaluator
    executor: ExecuteProviderOperationService
    accounting: StatementSupportAccountingProfile

    def evaluate(
        self,
        statement: str,
        evidence_texts: Sequence[str],
    ) -> StatementSupportResult:
        """Reserve, call, and finalize one independently attributable support decision."""

        maximum_input_units = (
            self.accounting.input_overhead_units
            + len(statement.encode("utf-8"))
            + sum(len(evidence_text.encode("utf-8")) for evidence_text in evidence_texts)
        )
        return self._execute(
            maximum_input_units, lambda: self.evaluator.evaluate(statement, evidence_texts)
        )

    def evaluate_contextual(
        self, request: ContextualStatementSupportInput
    ) -> StatementSupportResult:
        evaluator = self.evaluator
        if not isinstance(evaluator, ContextualStatementSupportEvaluator):
            raise StatementSupportProviderConfigurationError("contextual support is unavailable")
        maximum_input_units = self.accounting.input_overhead_units + len(
            request.model_dump_json().encode("utf-8")
        )
        return self._execute(maximum_input_units, lambda: evaluator.evaluate_contextual(request))

    def evaluate_contextual_batch(
        self, requests: ContextualSupportBatch
    ) -> StatementSupportBatchResult:
        evaluator = self.evaluator
        if not isinstance(evaluator, BatchContextualStatementSupportEvaluator):
            raise StatementSupportProviderConfigurationError("batched support is unavailable")
        # The model dump contains all provider input fields plus canonical metadata.
        maximum_input_units = (
            self.accounting.input_overhead_units
            + len('{"statements":[]}')
            + sum(
                len(request.model_dump_json().encode("utf-8"))
                + len(f'"statement_ordinal":{ordinal},')
                + 1  # Array separator.
                for ordinal, request in requests.items()
            )
        )
        return self._execute(
            maximum_input_units,
            lambda: evaluator.evaluate_contextual_batch(requests),
            statement_count=len(requests),
        )

    def _execute[Result: (StatementSupportResult, StatementSupportBatchResult)](
        self,
        maximum_input_units: int,
        call: Callable[[], Result],
        *,
        statement_count: int = 1,
    ) -> Result:
        return self.executor.execute(
            self.context,
            ProviderOperationAttempt(
                correlation_id=self.research_request_id,
                research_request_id=self.research_request_id,
                processing_run_id=None,
                operation=ProviderOperationKind.STATEMENT_SUPPORT,
                provider=self.accounting.provider,
                model=self.accounting.model,
                configuration_version=self.accounting.configuration_version,
                maximum_usage=ProviderUsage(
                    input_units=maximum_input_units,
                    output_units=self.accounting.maximum_output_units * statement_count,
                ),
                cost_policy=self.accounting.cost_policy,
            ),
            call,
            lambda result: result.usage,
            self._classify_error,
            trace_attributes_from_result=self._support_trace_attributes,
        )

    @staticmethod
    def _support_trace_attributes(
        result: StatementSupportResult | StatementSupportBatchResult,
    ) -> TraceAttributes:
        judgments = (
            result.judgments.values()
            if isinstance(result, StatementSupportBatchResult)
            else (result,)
        )
        return {
            "evidence.statements.checked": len(judgments),
            "evidence.statements.rejected": sum(
                not judgment.decision.supported for judgment in judgments
            ),
        }

    @staticmethod
    def _classify_error(error: Exception) -> ProviderOperationErrorCode:
        """Map support-provider failures to content-free canonical categories."""

        if isinstance(error, StatementSupportProviderTransientError):
            return ProviderOperationErrorCode.UNAVAILABLE
        if isinstance(error, StatementSupportProviderRefusalError):
            return ProviderOperationErrorCode.REFUSAL
        if isinstance(error, StatementSupportProviderContractError):
            return ProviderOperationErrorCode.CONTRACT
        if isinstance(error, StatementSupportProviderConfigurationError):
            return ProviderOperationErrorCode.CONFIGURATION
        return ProviderOperationErrorCode.UNAVAILABLE


def _canonical_source_matches(
    canonical: CanonicalEvidenceSource, source: AnswerGenerationSource
) -> bool:
    """Require the canonical record to describe exactly the selected context passage."""

    return (
        canonical.retrieval_candidate_id == source.retrieval_candidate_id
        and canonical.chunk_id == source.chunk_id
        and canonical.document_id == source.document_id
        and canonical.document_version_id == source.document_version_id
        and canonical.structure_block_id == source.structure_block_id
        and canonical.source_locator_kind == source.source_locator_kind
        and canonical.page_number == source.page_number
        and canonical.chunk_text == source.text
    )


class GenerateValidatedAnswerService:
    """Generate outside a transaction, then validate and persist one answer atomically."""

    def __init__(
        self,
        *,
        unit_of_work_factory: AnswerValidationUnitOfWorkFactory,
        answer_generator: AnswerGenerator,
        support_evaluator: StatementSupportEvaluator,
        generation_profile: AnswerGenerationProfile,
        validation_profile: EvidenceValidationProfile,
        insufficient_message: str,
        generation_input_builder: AnswerGenerationInputBuilder | None = None,
        provider_operation_executor: ExecuteProviderOperationService | None = None,
        generation_accounting: AnswerGenerationAccountingProfile | None = None,
        statement_support_accounting: StatementSupportAccountingProfile | None = None,
        rejection_diagnostic: RejectionDiagnostic | None = None,
        support_context_builder: StatementSupportContextBuilder | None = None,
        batch_contextual_support: bool = False,
        tracer: OperationTracer | None = None,
        clock: Clock = lambda: datetime.now(UTC),
        identifier_factory: IdentifierFactory = uuid4,
    ) -> None:
        if not insufficient_message.strip():
            raise ValueError("insufficient_message must contain a non-whitespace character")
        if provider_operation_executor is None and (
            generation_accounting is not None or statement_support_accounting is not None
        ):
            raise ValueError("provider accounting profiles require an operation executor")
        if provider_operation_executor is not None and (
            generation_accounting is None or statement_support_accounting is None
        ):
            raise ValueError(
                "provider accounting requires generation and statement-support profiles"
            )
        self._unit_of_work_factory = unit_of_work_factory
        self._answer_generator = answer_generator
        self._generation_input_builder = generation_input_builder
        self._support_evaluator = support_evaluator
        if support_context_builder is not None and not isinstance(
            support_evaluator, ContextualStatementSupportEvaluator
        ):
            raise ValueError("support context requires a contextual evaluator")
        self._support_context_builder = support_context_builder
        if batch_contextual_support and (
            support_context_builder is None
            or not isinstance(support_evaluator, BatchContextualStatementSupportEvaluator)
        ):
            raise ValueError("support batching requires a batched contextual evaluator")
        if (
            validation_profile.validation_config_version == FULFILLMENT_VALIDATION
            and not batch_contextual_support
        ):
            raise ValueError("question assessment requires batch support")
        self._batch_contextual_support = batch_contextual_support
        self._generation_profile = generation_profile
        self._validation_profile = validation_profile
        self._insufficient_message = insufficient_message
        self._provider_operation_executor = provider_operation_executor
        self._generation_accounting = generation_accounting
        self._statement_support_accounting = statement_support_accounting
        self._rejection_diagnostic = rejection_diagnostic
        self._tracer = tracer
        self._clock = clock
        self._identifier_factory = identifier_factory

    def generate(
        self,
        context: WorkspaceContext,
        retrieval_result: ResearchRetrievalResult,
        *,
        progress: Callable[[UUID, ResearchProgressStage], None] | None = None,
        on_context: Callable[[AnswerGenerationInput], None] | None = None,
        on_rejection: RejectionDiagnostic | None = None,
    ) -> ValidatedAnswerResult:
        """Persist only the terminal aggregate derived from a complete validation decision."""

        if retrieval_result.request.workspace_id != context.workspace_id:
            raise ResearchScopeError("research result is outside the active workspace")

        prepared = self.prepare_traced_generation_input(context, retrieval_result)
        return self._generate_prepared(
            context,
            retrieval_result,
            prepared.generation_input,
            progress=progress,
            on_context=on_context,
            on_rejection=on_rejection,
        )

    def generate_with_context(
        self,
        context: WorkspaceContext,
        research_context: ResearchContext,
        *,
        progress: Callable[[UUID, ResearchProgressStage], None] | None = None,
        on_context: Callable[[AnswerGenerationInput], None] | None = None,
        on_rejection: RejectionDiagnostic | None = None,
    ) -> ValidatedAnswerResult:
        """Generate and validate from a context the shared context builder already prepared."""

        retrieval_result = research_context.retrieval_result
        if retrieval_result.request.workspace_id != context.workspace_id:
            raise ResearchScopeError("research result is outside the active workspace")
        # Copies skip validators; recheck the context and any nested catalog before any
        # callback, reservation, or provider call.
        research_context.require_consistency()
        return self._generate_prepared(
            context,
            retrieval_result,
            research_context.generation_input,
            progress=progress,
            on_context=on_context,
            on_rejection=on_rejection,
        )

    def render_answer_request(
        self, generation_input: AnswerGenerationInput
    ) -> ExactAnswerRequest | None:
        """Render the exact provider request without calling it.

        Returns None when the generator cannot render requests, and when the answer path would
        report an insufficient answer without any provider call for this input.
        """

        generator = self._answer_generator
        if not isinstance(generator, AnswerRequestRenderer) or self._skips_generation(
            generation_input
        ):
            return None
        return generator.render_request(generation_input)

    def _skips_generation(self, generation_input: AnswerGenerationInput) -> bool:
        """Return whether an empty citable catalog makes the answer path skip the generator."""

        return self._generation_input_builder is not None and not generation_input.sources

    def read_context_sources(
        self, context: WorkspaceContext, research_context: ResearchContext
    ) -> tuple[ResearchSourceHit, ...]:
        """Recheck every final-context source canonically and attach display metadata."""

        retrieval_result = research_context.retrieval_result
        if retrieval_result.request.workspace_id != context.workspace_id:
            raise ResearchScopeError("research result is outside the active workspace")
        research_context.require_consistency()
        retrieval_run_id = retrieval_result.retrieval_run.id
        pins = retrieval_result.retrieval_run.filters.focus_versions
        hits: list[ResearchSourceHit] = []
        with self._unit_of_work_factory() as unit_of_work:
            for rank, source in enumerate(research_context.generation_input.sources, start=1):
                canonical = unit_of_work.evidence_sources.get_source(
                    context, retrieval_run_id, source.retrieval_candidate_id
                )
                if (
                    canonical is None
                    or not ValidateGeneratedAnswerService.is_source_eligible(
                        context, retrieval_run_id, canonical
                    )
                    or not _canonical_source_matches(canonical, source)
                ):
                    raise ResearchSourceIneligibleError(
                        "a final-context source is no longer eligible"
                    )
                hits.append(
                    ResearchSourceHit(
                        rank=rank,
                        retrieval_candidate_id=source.retrieval_candidate_id,
                        chunk_id=source.chunk_id,
                        document_id=source.document_id,
                        document_version_id=source.document_version_id,
                        structure_block_id=source.structure_block_id,
                        source_locator_kind=source.source_locator_kind,
                        page_number=source.page_number,
                        text=source.text,
                        document_title=canonical.shown_title or canonical.document_title,
                        published_at=canonical.version_published_at,
                        origin=canonical.origin,
                        scope=(
                            "focus"
                            if any(
                                p.document_version_id == source.document_version_id for p in pins
                            )
                            else "supplementary"
                        )
                        if pins
                        else None,
                    )
                )
        return tuple(hits)

    def _generate_prepared(
        self,
        context: WorkspaceContext,
        retrieval_result: ResearchRetrievalResult,
        generation_input: AnswerGenerationInput,
        *,
        progress: Callable[[UUID, ResearchProgressStage], None] | None,
        on_context: Callable[[AnswerGenerationInput], None] | None,
        on_rejection: RejectionDiagnostic | None,
    ) -> ValidatedAnswerResult:
        """Generate, validate, and persist one answer from budget-fitted generation input."""

        request_id = retrieval_result.request.id
        answer = self._requested_answer(context, request_id)
        if generation_input.chat_context:
            answer = answer.model_copy(
                update={"prompt_version": answer.prompt_version + "-chat-v1"}
            )
        if on_context is not None:
            # Selected context is source content, not a validated answer or a provider receipt.
            on_context(generation_input)
        if progress is not None:
            progress(request_id, "GENERATING_ANSWER")
        generated_answer = self._generate_or_report_insufficient(context, generation_input)
        if progress is not None:
            progress(request_id, "VALIDATING_EVIDENCE")
        pre_validation = self._pre_validate(
            context, retrieval_result, generation_input, generated_answer
        )
        if progress is not None:
            progress(request_id, "SAVING_RESULT")
        result, decision = self._persist_validated_answer(
            context,
            retrieval_result,
            answer,
            generation_input,
            generated_answer,
            pre_validation,
        )

        if not decision.accepted:
            if self._rejection_diagnostic is not None:
                self._rejection_diagnostic(generated_answer, decision)
            if on_rejection is not None:
                on_rejection(generated_answer, decision)
        elif on_rejection is not None and not pre_validation.decision.accepted:
            # Only the supported subset was committed as validated statements.
            on_rejection(generated_answer, pre_validation.decision)
        return result

    def _requested_answer(self, context: WorkspaceContext, research_request_id: UUID) -> Answer:
        """Create the first lifecycle snapshot with server-owned identity and versions."""

        created_at = self._aware_utc_now()
        return Answer(
            id=self._identifier_factory(),
            workspace_id=context.workspace_id,
            research_request_id=research_request_id,
            version_number=1,
            state=AnswerState.REQUESTED,
            generator_version=self._generation_profile.generator_version,
            generation_config_version=self._generation_profile.generation_config_version,
            prompt_version=self._generation_profile.prompt_version,
            created_at=created_at,
        )

    def prepare_traced_generation_input(
        self,
        context: WorkspaceContext,
        retrieval_result: ResearchRetrievalResult,
    ) -> PreparedGenerationInput:
        """Fit the model context to its budget inside the research.context trace span."""

        with trace_operation(
            self._tracer,
            "research.context",
            attributes={"candidate.count": len(retrieval_result.sources)},
        ) as span:
            prepared = self._fit_generation_input(context, retrieval_result)
            if span is not None:
                span.set_attribute("chunk.count", len(prepared.generation_input.sources))
        return prepared

    def _generate_or_report_insufficient(
        self,
        context: WorkspaceContext,
        generation_input: AnswerGenerationInput,
    ) -> UnvalidatedGeneratedAnswer:
        """Call the generator unless an empty citable catalog makes the gap explicit."""

        if self._skips_generation(generation_input):
            # An empty catalog cannot authorize a model call or manufacture evidence.
            return UnvalidatedGeneratedAnswer(
                coverage_status=CoverageStatus.INSUFFICIENT,
                rendered_text=self._insufficient_message,
                statements=(),
                missing_information=self._insufficient_message,
            )
        return self._generate_answer(context, generation_input)

    def _pre_validate(
        self,
        context: WorkspaceContext,
        retrieval_result: ResearchRetrievalResult,
        generation_input: AnswerGenerationInput,
        generated_answer: UnvalidatedGeneratedAnswer,
    ) -> _PreValidation:
        """Validate against a detached source snapshot so support calls hold no transaction."""

        source_snapshot = self._load_source_snapshot(
            context,
            retrieval_result.retrieval_run.id,
            generated_answer,
        )
        support_evaluator = _RecordingStatementSupportEvaluator(
            self._accounted_support_evaluator(context, retrieval_result.request.id)
        )
        observation_question = (
            generation_input.question
            if self._batch_contextual_support
            and requested_observation_date(generation_input.question) is not None
            else None
        )
        decision = self._validate(
            context,
            retrieval_result.retrieval_run.id,
            generated_answer,
            source_reader=source_snapshot,
            support_evaluator=support_evaluator,
            evaluate_support_batch=(
                support_evaluator.evaluate_batch if self._batch_contextual_support else None
            ),
            observation_question=observation_question,
            fulfillment_question=(
                generation_input.question
                if self._validation_profile.validation_config_version == FULFILLMENT_VALIDATION
                else None
            ),
        )
        return _PreValidation(decision, support_evaluator, observation_question)

    def _persist_validated_answer(
        self,
        context: WorkspaceContext,
        retrieval_result: ResearchRetrievalResult,
        answer: Answer,
        generation_input: AnswerGenerationInput,
        generated_answer: UnvalidatedGeneratedAnswer,
        pre_validation: _PreValidation,
    ) -> tuple[ValidatedAnswerResult, EvidenceValidationDecision]:
        """Revalidate against canonical state and persist the terminal answer atomically."""

        retrieval_run_id = retrieval_result.retrieval_run.id
        with self._unit_of_work_factory() as unit_of_work:
            repository = None if retrieval_result.request.incognito else unit_of_work.research
            if repository is not None:
                repository.add_answer(context, answer)
            for state in (AnswerState.RETRIEVING, AnswerState.GENERATING, AnswerState.VALIDATING):
                answer = self._advance_answer(
                    repository,
                    context,
                    answer,
                    state=state,
                    retrieval_run_id=(
                        retrieval_run_id if state is AnswerState.GENERATING else None
                    ),
                )
            decision = pre_validation.decision
            unsupported = frozenset(
                f.statement_ordinal
                for f in decision.findings
                if not f.passed
                and f.rule is ValidationRule.STATEMENT_SUPPORT
                and f.statement_ordinal is not None
            )
            support_only = bool(unsupported) and all(
                f.passed or f.rule in {ValidationRule.STATEMENT_SUPPORT, ValidationRule.COVERAGE}
                for f in decision.findings
            )
            if (decision.accepted and decision.statements) or support_only:
                # Replay recorded support judgments; canonical sources may not have changed.
                recorded = pre_validation.support_evaluator
                decision = self._validate(
                    context,
                    retrieval_run_id,
                    generated_answer,
                    source_reader=unit_of_work.evidence_sources,
                    support_evaluator=_RecordedStatementSupportEvaluator(recorded.results),
                    evaluate_support_batch=(
                        recorded.replay_batch if self._batch_contextual_support else None
                    ),
                    observation_question=pre_validation.observation_question,
                    fulfillment_question=(
                        generation_input.question
                        if self._validation_profile.validation_config_version
                        == FULFILLMENT_VALIDATION
                        else None
                    ),
                    expected_unsupported=unsupported,
                )
                if (
                    support_only
                    and decision.accepted
                    and len(decision.statements)
                    != (len(generated_answer.statements) - len(unsupported))
                ):
                    decision = pre_validation.decision
            if self._validation_profile.validation_config_version == FULFILLMENT_VALIDATION:
                decision = _apply_fulfillment(
                    decision, pre_validation.support_evaluator.fulfillment
                )
            result = self._build_terminal_result(
                answer=answer,
                decision=decision,
                completed_at=self._aware_utc_now(),
                generation_input=generation_input,
            )
            if repository is None:
                # Only canonical archive spans may outlive this response, never generated text.
                if result.answer.state is AnswerState.STREAMED:
                    result = self._reuse_canonical_evidence_spans(
                        context, unit_of_work.evidence, result
                    )
                return result, decision
            warnings: tuple[SupportWarning[WarningRange], ...] = ()
            if support_only and (
                decision.accepted
                or (
                    len(unsupported) == len(generated_answer.statements)
                    and decision == pre_validation.decision
                )
            ):
                warnings = _support_warnings(generated_answer, pre_validation.decision)
            if not repository.update_answer(context, result.answer, support_warnings=warnings):
                raise RuntimeError("answer disappeared before its terminal transition")
            if result.answer.state is AnswerState.STREAMED:
                result = self._persist_streamed_statements(context, unit_of_work, result)
            unit_of_work.evidence.add_answer_validations(
                context,
                result.answer.id,
                result.validations,
            )
        return result, decision

    def _persist_streamed_statements(
        self,
        context: WorkspaceContext,
        unit_of_work: AnswerValidationUnitOfWork,
        result: ValidatedAnswerResult,
    ) -> ValidatedAnswerResult:
        """Stage accepted statements and link each to its canonical evidence spans."""

        unit_of_work.research.add_statements(context, result.answer, result.statements)
        result = self._reuse_canonical_evidence_spans(context, unit_of_work.evidence, result)
        unit_of_work.flush()
        for statement in result.statements:
            relationships = tuple(
                relationship
                for relationship in result.statement_evidence
                if relationship.answer_statement_id == statement.id
            )
            unit_of_work.evidence.add_statement_evidence(context, statement.id, relationships)
        return result

    def _validate(
        self,
        context: WorkspaceContext,
        retrieval_run_id: UUID,
        generated_answer: UnvalidatedGeneratedAnswer,
        *,
        source_reader: CanonicalEvidenceSourceReader,
        support_evaluator: StatementSupportEvaluator,
        evaluate_support_batch: EvaluateContextualSupportBatch | None,
        observation_question: str | None,
        fulfillment_question: str | None,
        expected_unsupported: frozenset[int] = frozenset(),
    ) -> EvidenceValidationDecision:
        """Run the evidence validator with this service's shared support configuration."""

        return ValidateGeneratedAnswerService(
            source_reader=source_reader,
            support_evaluator=support_evaluator,
            support_context_builder=self._support_context_builder,
            evaluate_support_batch=evaluate_support_batch,
        ).validate(
            context,
            retrieval_run_id,
            generated_answer,
            observation_question=observation_question,
            fulfillment_question=fulfillment_question,
            expected_unsupported=expected_unsupported,
        )

    def _load_source_snapshot(
        self,
        context: WorkspaceContext,
        retrieval_run_id: UUID,
        generated_answer: UnvalidatedGeneratedAnswer,
    ) -> CanonicalEvidenceSourceReader:
        """Read proposed sources in one short transaction before any support call."""

        candidate_ids = {
            reference.retrieval_candidate_id
            for statement in generated_answer.statements
            for reference in statement.evidence
        }
        with self._unit_of_work_factory() as unit_of_work:
            sources = {
                candidate_id: unit_of_work.evidence_sources.get_source(
                    context,
                    retrieval_run_id,
                    candidate_id,
                )
                for candidate_id in candidate_ids
            }
        return _SnapshotEvidenceSourceReader(
            workspace_id=context.workspace_id,
            retrieval_run_id=retrieval_run_id,
            sources=sources,
        )

    def _accounted_support_evaluator(
        self,
        context: WorkspaceContext,
        research_request_id: UUID,
    ) -> StatementSupportEvaluator:
        """Decorate paid support evaluation without changing deterministic M0.0 behavior."""

        executor = self._provider_operation_executor
        accounting = self._statement_support_accounting
        if executor is None or accounting is None:
            return self._support_evaluator
        return _AccountedStatementSupportEvaluator(
            context=context,
            research_request_id=research_request_id,
            evaluator=self._support_evaluator,
            executor=executor,
            accounting=accounting,
        )

    def _generate_answer(
        self,
        context: WorkspaceContext,
        generation_input: AnswerGenerationInput,
    ) -> UnvalidatedGeneratedAnswer:
        """Run deterministic generation directly or one accounted paid-provider call."""

        executor = self._provider_operation_executor
        accounting = self._generation_accounting
        if executor is None or accounting is None:
            return self._answer_generator.generate(generation_input).answer

        maximum_input_units = (
            accounting.input_overhead_units
            + len(generation_input.question.encode("utf-8"))
            + (
                384 + generation_input.chat_context.input_units()
                if generation_input.chat_context
                else 0
            )
            + sum(len(source.text.encode("utf-8")) for source in generation_input.sources)
        )
        result = executor.execute(
            context,
            ProviderOperationAttempt(
                correlation_id=generation_input.research_request_id,
                research_request_id=generation_input.research_request_id,
                processing_run_id=None,
                operation=ProviderOperationKind.ANSWER_GENERATION,
                provider=accounting.provider,
                model=accounting.model,
                configuration_version=self._generation_profile.generation_config_version,
                maximum_usage=ProviderUsage(
                    input_units=maximum_input_units,
                    output_units=accounting.maximum_output_units,
                ),
                cost_policy=accounting.cost_policy,
            ),
            lambda: self._answer_generator.generate(generation_input),
            lambda generation_result: generation_result.usage,
            self._classify_answer_generation_error,
        )
        return result.answer

    @staticmethod
    def _classify_answer_generation_error(error: Exception) -> ProviderOperationErrorCode:
        """Map answer-generation failures to content-free canonical categories."""

        if isinstance(error, AnswerGenerationProviderTransientError):
            return ProviderOperationErrorCode.UNAVAILABLE
        if isinstance(error, AnswerGenerationProviderRefusalError):
            return ProviderOperationErrorCode.REFUSAL
        if isinstance(error, AnswerGenerationProviderContractError):
            return ProviderOperationErrorCode.CONTRACT
        if isinstance(error, AnswerGenerationProviderConfigurationError):
            return ProviderOperationErrorCode.CONFIGURATION
        return ProviderOperationErrorCode.UNAVAILABLE

    @staticmethod
    def _reuse_canonical_evidence_spans(
        context: WorkspaceContext,
        repository: EvidenceRepository,
        result: ValidatedAnswerResult,
    ) -> ValidatedAnswerResult:
        """Replace proposed span IDs with their canonical persisted identities."""

        canonical_by_proposed_id = {
            span.id: repository.get_or_add_span(context, span) for span in result.evidence_spans
        }
        relationships = tuple(
            relationship.model_copy(
                update={
                    "evidence_span_id": canonical_by_proposed_id[relationship.evidence_span_id].id
                }
            )
            for relationship in result.statement_evidence
        )
        return ValidatedAnswerResult(
            answer=result.answer,
            statements=result.statements,
            evidence_spans=tuple(canonical_by_proposed_id.values()),
            statement_evidence=relationships,
            validations=result.validations,
            citation_context_ranks=result.citation_context_ranks,
        )

    def prepare_generation_input(
        self, context: WorkspaceContext, retrieval_result: ResearchRetrievalResult
    ) -> AnswerGenerationInput:
        """Fit the highest-ranked canonical sources to the local generation budget."""

        return self._fit_generation_input(context, retrieval_result).generation_input

    def _fit_generation_input(
        self, context: WorkspaceContext, retrieval_result: ResearchRetrievalResult
    ) -> PreparedGenerationInput:
        """Fit whole sources with local preflight, protecting both scopes when possible."""

        if retrieval_result.request.workspace_id != context.workspace_id:
            raise ResearchScopeError("research result is outside the active workspace")
        builder = self._generation_input_builder
        generator = self._answer_generator
        retrieved_source_count = len(retrieval_result.sources)
        while True:
            try:
                if builder is None:
                    generation_input = self._build_generation_input(retrieval_result)
                else:
                    generation_input = builder.build(context, retrieval_result)
                    if not generation_input.sources:
                        return self._prepared(
                            generation_input, retrieved_source_count, retrieval_result
                        )
                if isinstance(generator, AnswerGenerationPreflight):
                    generator.preflight(generation_input)
                return self._prepared(generation_input, retrieved_source_count, retrieval_result)
            except CitableUnitLimitError as error:
                if (
                    builder is None
                    or retrieval_result.retrieval_run.mode is not RetrievalMode.DUAL_LANE
                    or error.details is None
                    or len(retrieval_result.sources) <= 1
                ):
                    raise
                # Rebuild from the remaining canonical sources, preserving rank and unit boundaries.
                remaining = trim_for_budget(
                    retrieval_result.sources, retrieval_result.retrieval_run.filters.focus_versions
                )
                retrieval_result = retrieval_result.model_copy(update={"sources": remaining})

    @staticmethod
    def _prepared(
        generation_input: AnswerGenerationInput,
        retrieved_source_count: int,
        fitted_result: ResearchRetrievalResult,
    ) -> PreparedGenerationInput:
        """Record how many ranked sources the budget loop removed."""

        return PreparedGenerationInput(
            generation_input=generation_input,
            trimmed_source_count=retrieved_source_count - len(fitted_result.sources),
        )

    @staticmethod
    def _build_generation_input(
        retrieval_result: ResearchRetrievalResult,
    ) -> AnswerGenerationInput:
        """Expose only the bounded ordered candidate data required by generation."""

        return AnswerGenerationInput(
            research_request_id=retrieval_result.request.id,
            question=retrieval_result.request.search_question,
            sources=tuple(
                AnswerGenerationSource(
                    retrieval_candidate_id=source.retrieval_candidate_id,
                    chunk_id=source.chunk_id,
                    document_id=source.document_id,
                    document_version_id=source.document_version_id,
                    structure_block_id=source.structure_block_id,
                    source_locator_kind=source.source_locator_kind,
                    page_number=source.page_number,
                    text=source.text,
                )
                for source in retrieval_result.sources
            ),
        )

    def _build_terminal_result(
        self,
        *,
        answer: Answer,
        decision: EvidenceValidationDecision,
        completed_at: datetime,
        generation_input: AnswerGenerationInput,
    ) -> ValidatedAnswerResult:
        """Map one safe decision to canonical domain records with server-generated IDs."""

        terminal_answer = self._terminal_answer(answer, decision, completed_at)
        statements: list[AnswerStatement] = []
        spans_by_key: dict[tuple[UUID, UUID, int, int], EvidenceSpan] = {}
        relationships: list[StatementEvidence] = []
        statement_ids_by_ordinal: dict[int, UUID] = {}
        context_ranks = {
            source.retrieval_candidate_id: rank
            for rank, source in enumerate(generation_input.sources, start=1)
        }
        citation_context_ranks: dict[UUID, int] = {}

        for proposal in decision.statements:
            statement_id = self._identifier_factory()
            statement_ids_by_ordinal[proposal.ordinal] = statement_id
            statements.append(
                AnswerStatement(
                    id=statement_id,
                    workspace_id=answer.workspace_id,
                    answer_id=answer.id,
                    ordinal=proposal.ordinal,
                    text=proposal.text,
                    statement_type=StatementType.ARCHIVE_DERIVED,
                    support_status=StatementSupportStatus.VALIDATED,
                    created_at=completed_at,
                )
            )
            for display_order, reference in enumerate(proposal.evidence):
                span_key = (
                    reference.document_version_id,
                    reference.structure_block_id,
                    reference.start_character,
                    reference.end_character,
                )
                span = spans_by_key.get(span_key)
                if span is None:
                    span = EvidenceSpan(
                        id=self._identifier_factory(),
                        workspace_id=answer.workspace_id,
                        document_version_id=reference.document_version_id,
                        structure_block_id=reference.structure_block_id,
                        source_locator_kind=reference.source_locator_kind,
                        page_number=reference.page_number,
                        source_start_character=reference.source_start_character,
                        source_end_character=reference.source_end_character,
                        start_character=reference.start_character,
                        end_character=reference.end_character,
                        exact_text=reference.exact_text,
                        text_sha256=reference.text_sha256,
                        created_at=completed_at,
                    )
                    spans_by_key[span_key] = span
                relationship = StatementEvidence(
                    id=self._identifier_factory(),
                    workspace_id=answer.workspace_id,
                    answer_statement_id=statement_id,
                    evidence_span_id=span.id,
                    relationship=EvidenceRelationship.SUPPORTS,
                    display_order=display_order,
                    created_at=completed_at,
                )
                relationships.append(relationship)
                rank = context_ranks.get(reference.retrieval_candidate_id)
                if rank is not None:
                    citation_context_ranks[relationship.id] = rank

        validations = self._build_validation_records(
            answer_id=answer.id,
            workspace_id=answer.workspace_id,
            decision=decision,
            statement_ids_by_ordinal=statement_ids_by_ordinal,
            validated_at=completed_at,
        )
        return ValidatedAnswerResult(
            answer=terminal_answer,
            statements=tuple(statements),
            evidence_spans=tuple(spans_by_key.values()),
            statement_evidence=tuple(relationships),
            validations=validations,
            citation_context_ranks=citation_context_ranks,
        )

    def _terminal_answer(
        self,
        answer: Answer,
        decision: EvidenceValidationDecision,
        completed_at: datetime,
    ) -> Answer:
        """Derive terminal user-visible content only from the validated decision."""

        if not decision.accepted:
            state = AnswerState.REJECTED
            coverage_status = None
            rendered_text = None
        elif decision.coverage_status is CoverageStatus.INSUFFICIENT:
            state = AnswerState.INSUFFICIENT
            coverage_status = CoverageStatus.INSUFFICIENT
            rendered_text = self._insufficient_message
        else:
            state = AnswerState.STREAMED
            coverage_status = decision.coverage_status
            rendered_text = "\n\n".join(statement.text for statement in decision.statements)
        return Answer.model_validate(
            {
                **answer.model_dump(),
                "state": state,
                "coverage_status": coverage_status,
                "rendered_text": rendered_text,
                "completed_at": completed_at,
            }
        )

    def _build_validation_records(
        self,
        *,
        answer_id: UUID,
        workspace_id: UUID,
        decision: EvidenceValidationDecision,
        statement_ids_by_ordinal: dict[int, UUID],
        validated_at: datetime,
    ) -> tuple[AnswerValidation, ...]:
        """Map findings to statement records or safe answer-level rejection summaries."""

        findings = decision.findings
        if not decision.accepted:
            findings = self._aggregate_rejected_findings(findings)
        return tuple(
            AnswerValidation(
                id=self._identifier_factory(),
                workspace_id=workspace_id,
                answer_id=answer_id,
                answer_statement_id=(
                    None
                    if finding.statement_ordinal is None
                    else statement_ids_by_ordinal[finding.statement_ordinal]
                ),
                rule=finding.rule,
                passed=finding.passed,
                reason=finding.reason,
                validation_config_version=self._validation_profile.validation_config_version,
                validated_at=validated_at,
            )
            for finding in findings
        )

    @staticmethod
    def _aggregate_rejected_findings(
        findings: tuple[ValidationFinding, ...],
    ) -> tuple[ValidationFinding, ...]:
        """Collapse rejected statement rules to unique answer-level safe results."""

        aggregated: list[ValidationFinding] = []
        for rule in ValidationRule:
            rule_findings = tuple(finding for finding in findings if finding.rule is rule)
            if not rule_findings:
                continue
            passed = all(finding.passed for finding in rule_findings)
            reason = next(
                (finding.reason for finding in rule_findings if not finding.passed),
                None,
            )
            aggregated.append(
                ValidationFinding(
                    rule=rule,
                    passed=passed,
                    reason=reason,
                )
            )
        return tuple(aggregated)

    @staticmethod
    def _advance_answer(
        repository: ResearchRepository | None,
        context: WorkspaceContext,
        answer: Answer,
        *,
        state: AnswerState,
        retrieval_run_id: UUID | None = None,
    ) -> Answer:
        """Create and persist exactly one permitted lifecycle snapshot."""

        advanced = Answer.model_validate(
            {
                **answer.model_dump(),
                "state": state,
                "retrieval_run_id": (
                    answer.retrieval_run_id if retrieval_run_id is None else retrieval_run_id
                ),
            }
        )
        if repository is not None and not repository.update_answer(context, advanced):
            raise RuntimeError("answer disappeared during its lifecycle")
        return advanced

    def _aware_utc_now(self) -> datetime:
        """Require an aware clock and normalize its instant before any write."""

        current_time = self._clock()
        if current_time.tzinfo is None or current_time.utcoffset() is None:
            raise RuntimeError("research clock must return a timezone-aware datetime")
        return current_time.astimezone(UTC)
