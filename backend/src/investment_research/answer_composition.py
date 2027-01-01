"""Compose validated answer services using providers owned by the API container."""

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

from investment_research.infrastructure.acceptance import (
    M1_ACCEPTANCE_GENERATION_PROFILE,
    M1_ACCEPTANCE_SUPPORT_CONFIG_VERSION,
    create_m1_acceptance_answer_generator,
    create_m1_acceptance_support_evaluator,
)
from investment_research.infrastructure.database.session import (
    SessionFactory,
)
from investment_research.infrastructure.database.unit_of_work import (
    create_answer_validation_unit_of_work_factory,
    create_citable_source_unit_of_work_factory,
)
from investment_research.infrastructure.evidence.deterministic import (
    DeterministicFixtureStatementSupportEvaluator,
    FixtureStatementSupportRule,
)
from investment_research.infrastructure.evidence.openai import (
    M1_5_DOCUMENT_ATTRIBUTION_BATCH_VERSION,
    OPENAI_STATEMENT_SUPPORT_ACCOUNTING_INPUT_OVERHEAD_UNITS,
    OPENAI_STATEMENT_SUPPORT_MAX_OUTPUT_TOKENS,
    OpenAIStatementSupportEvaluator,
)
from investment_research.infrastructure.evidence.sec_members import MemberCitationProbe
from investment_research.infrastructure.generation.deterministic import (
    M0_0_FIXTURE_ANSWER_CASE,
    M0_0_INSUFFICIENT_MESSAGE,
    DeterministicFixtureAnswerGenerator,
)
from investment_research.infrastructure.generation.openai import (
    M1_ANSWER_GENERATOR_VERSION,
    M1_ANSWER_PROMPT_VERSION,
    OPENAI_ANSWER_MAX_OUTPUT_TOKENS,
    OpenAIAnswerGenerator,
)
from investment_research.infrastructure.generation.openai_citable_units import (
    OpenAICitableUnitAnswerGenerator,
    citable_answer_profile,
)
from investment_research.infrastructure.openai_models import (
    RESEARCH_MODEL_PRICES,
    answer_config_version,
    support_config_version,
)
from investment_research.infrastructure.operations.opentelemetry import (
    OpenTelemetryOperationTracer,
)
from investment_research.infrastructure.search.company_priority import PostgresCompanyPriorityReader
from investment_research.modules.evidence.contracts import (
    EvidenceValidationDecision,
    EvidenceValidationProfile,
)
from investment_research.modules.evidence.support_context import (
    build_document_contextual_support_input,
)
from investment_research.modules.operations.application import (
    ExecuteProviderOperationService,
    ProviderCostPolicy,
)
from investment_research.modules.processing.html_periods import HTML_CONTEXT_VERSION
from investment_research.modules.processing.image_evidence import IMAGE_EVIDENCE_PROMPT_VERSION
from investment_research.modules.processing.pdf_table_pairs import TABLE_PAIR_VERSION
from investment_research.modules.research.application import (
    AnswerGenerationAccountingProfile,
    GenerateValidatedAnswerService,
    StatementSupportAccountingProfile,
)
from investment_research.modules.research.citable_generation import CitableGenerationInputBuilder
from investment_research.modules.research.contracts import (
    DEFAULT_RESEARCH_MODEL,
    AnswerGenerationProfile,
    ResearchModel,
    UnvalidatedGeneratedAnswer,
)
from investment_research.settings import (
    ApiSettings,
)

type RuntimeAnswerGenerator = OpenAIAnswerGenerator | OpenAICitableUnitAnswerGenerator

M0_0_GENERATION_PROFILE = AnswerGenerationProfile(
    generator_version="deterministic-fixture-v1",
    generation_config_version="m0.0-generation-v1",
    prompt_version="m0.0-prompt-v1",
)
M0_0_EVIDENCE_VALIDATION_PROFILE = EvidenceValidationProfile(
    validation_config_version="m0.0-evidence-v1"
)
M1_EVIDENCE_VALIDATION_PROFILE = EvidenceValidationProfile(
    validation_config_version="m1-evidence-validation-v2"
)
_MAX_LOCAL_MODEL_FAILURE_OUTPUT_CHARACTERS = 100_000


def local_model_failure_sink(role: str, model: str) -> Callable[[str], None]:
    """Show opt-in local model text outside normal sanitized application logging."""

    def emit(output_text: str) -> None:
        maximum = _MAX_LOCAL_MODEL_FAILURE_OUTPUT_CHARACTERS
        payload = {
            "event": "local.model_failure_output",
            "role": role,
            "model": model,
            "output_text": output_text[:maximum],
            "truncated": len(output_text) > maximum,
        }
        try:
            sys.stderr.write(json.dumps(payload, ensure_ascii=False) + "\n")
            sys.stderr.flush()
        except OSError, ValueError:
            pass

    return emit


def _local_evidence_rejection_sink(
    answer_model: ResearchModel,
    support_model: ResearchModel,
) -> Callable[[UnvalidatedGeneratedAnswer, EvidenceValidationDecision], None]:
    """Show only failed proposal parts in the opt-in local model diagnostic."""

    emit = local_model_failure_sink("evidence_validation", f"{answer_model}/{support_model}")

    def report(
        proposal: UnvalidatedGeneratedAnswer,
        decision: EvidenceValidationDecision,
    ) -> None:
        failed_findings = tuple(finding for finding in decision.findings if not finding.passed)
        rejected_ordinals = {
            finding.statement_ordinal
            for finding in failed_findings
            if finding.statement_ordinal is not None
        }
        payload = {
            "coverage_status": proposal.coverage_status,
            "rendered_text": proposal.rendered_text,
            "rejected_statements": [
                {
                    "ordinal": ordinal,
                    "text": statement.text,
                    "evidence": [
                        {
                            "retrieval_candidate_id": str(reference.retrieval_candidate_id),
                            "exact_text": reference.exact_text,
                        }
                        for reference in statement.evidence
                    ],
                }
                for ordinal, statement in enumerate(proposal.statements)
                if ordinal in rejected_ordinals
            ],
            "failed_findings": [
                {
                    "rule": finding.rule,
                    "statement_ordinal": finding.statement_ordinal,
                    "reason": finding.reason,
                }
                for finding in failed_findings
            ],
        }
        emit(json.dumps(payload, ensure_ascii=False))

    return report


@dataclass(frozen=True, slots=True)
class AnswerServices:
    """The default service and optional model-specific dispatch table."""

    default: GenerateValidatedAnswerService
    by_model: dict[tuple[ResearchModel, ResearchModel], GenerateValidatedAnswerService] | None = (
        None
    )


def _cost_policy(model: ResearchModel) -> ProviderCostPolicy:
    price = RESEARCH_MODEL_PRICES[model]
    return ProviderCostPolicy(
        input_micro_usd_per_million_units=price.input_micro_usd_per_million_tokens,
        output_micro_usd_per_million_units=price.output_micro_usd_per_million_tokens,
    )


def _validation_profile(
    model: ResearchModel, citable: bool, table_suffix: str
) -> EvidenceValidationProfile:
    if citable:
        return EvidenceValidationProfile(
            validation_config_version=(
                f"m1-5-document-attribution-batch-validation-v14-{model.value}{table_suffix}"
            )
        )
    if model is ResearchModel.TERRA:
        return M1_EVIDENCE_VALIDATION_PROFILE
    return EvidenceValidationProfile(
        validation_config_version=f"m1-evidence-validation-v2-{model.name.lower()}-support"
    )


def build_answer_services(
    *,
    settings: ApiSettings,
    session_factory: SessionFactory,
    company_reader: PostgresCompanyPriorityReader,
    operation_tracer: OpenTelemetryOperationTracer,
    provider_operation_executor: ExecuteProviderOperationService | None,
    generators: dict[ResearchModel, RuntimeAnswerGenerator],
    evaluators: dict[ResearchModel, OpenAIStatementSupportEvaluator],
    citable_units_enabled: bool,
    table_pairs: bool = False,
    image_evidence: bool = False,
) -> AnswerServices:
    """Share persistence and context builders across all generation/support pairs."""
    if (table_pairs or image_evidence) and not citable_units_enabled:
        raise ValueError("table pairs and rows read from images require citable source units")
    table_suffix = f"-{TABLE_PAIR_VERSION}" if table_pairs else ""
    table_suffix += f"-{IMAGE_EVIDENCE_PROMPT_VERSION}" if image_evidence else ""
    html = settings.sec is not None and settings.sec.permits_html_research(settings)
    html_tables = html and citable_units_enabled
    table_suffix += f"-{HTML_CONTEXT_VERSION}" if html_tables else ""
    answer_unit_of_work_factory = create_answer_validation_unit_of_work_factory(
        session_factory,
        include_document_attribution=citable_units_enabled,
        include_table_pairs=table_pairs,
        include_sec_html=html,
    )
    generation_input_builder = (
        MemberCitationProbe(session_factory)
        if html and not citable_units_enabled
        else (
            CitableGenerationInputBuilder(
                create_citable_source_unit_of_work_factory(
                    session_factory, include_sec_html=html, include_table_pairs=table_pairs
                ),
                company_reader=company_reader,
            )
            if citable_units_enabled
            else None
        )
    )
    support_context_builder = (
        build_document_contextual_support_input if citable_units_enabled else None
    )
    service = partial(
        GenerateValidatedAnswerService,
        unit_of_work_factory=answer_unit_of_work_factory,
        generation_input_builder=generation_input_builder,
        support_context_builder=support_context_builder,
        batch_contextual_support=citable_units_enabled,
        insufficient_message=M0_0_INSUFFICIENT_MESSAGE,
        tracer=operation_tracer,
        provider_operation_executor=provider_operation_executor,
    )
    if settings.acceptance_dense_index_path is not None:
        answer_generator = create_m1_acceptance_answer_generator()
        support_evaluator = create_m1_acceptance_support_evaluator()
        generation_profile = M1_ACCEPTANCE_GENERATION_PROFILE
        generation_accounting = AnswerGenerationAccountingProfile(
            provider="deterministic",
            model="deterministic-m1-acceptance-answer-v1",
            input_overhead_units=1,
            maximum_output_units=OPENAI_ANSWER_MAX_OUTPUT_TOKENS,
            cost_policy=ProviderCostPolicy(
                input_micro_usd_per_million_units=0,
                output_micro_usd_per_million_units=0,
            ),
        )
        statement_support_accounting = StatementSupportAccountingProfile(
            provider="deterministic",
            model="deterministic-m1-acceptance-support-v1",
            configuration_version=M1_ACCEPTANCE_SUPPORT_CONFIG_VERSION,
            input_overhead_units=1,
            maximum_output_units=OPENAI_STATEMENT_SUPPORT_MAX_OUTPUT_TOKENS,
            cost_policy=ProviderCostPolicy(
                input_micro_usd_per_million_units=0,
                output_micro_usd_per_million_units=0,
            ),
        )
        validation_profile = M1_EVIDENCE_VALIDATION_PROFILE
        return AnswerServices(
            service(
                answer_generator=answer_generator,
                support_evaluator=support_evaluator,
                generation_profile=generation_profile,
                validation_profile=validation_profile,
                generation_accounting=generation_accounting,
                statement_support_accounting=statement_support_accounting,
            )
        )
    if settings.query_providers is None:
        answer_generator = DeterministicFixtureAnswerGenerator(
            answerable_case=M0_0_FIXTURE_ANSWER_CASE,
            insufficient_message=M0_0_INSUFFICIENT_MESSAGE,
        )
        support_evaluator = DeterministicFixtureStatementSupportEvaluator(
            [
                FixtureStatementSupportRule(
                    statement=M0_0_FIXTURE_ANSWER_CASE.statement,
                    evidence_text=M0_0_FIXTURE_ANSWER_CASE.evidence_text,
                )
            ]
        )
        return AnswerServices(
            service(
                answer_generator=answer_generator,
                support_evaluator=support_evaluator,
                generation_profile=M0_0_GENERATION_PROFILE,
                validation_profile=M0_0_EVIDENCE_VALIDATION_PROFILE,
            )
        )

    if provider_operation_executor is None:
        raise RuntimeError("provider-backed answer services require an operation executor")
    generation = settings.rag.generation
    services = {}
    for answer_model in ResearchModel:
        profile = (
            citable_answer_profile(
                answer_model,
                statement_evidence_limit=generation.statement_evidence_limit,
                table_pairs=table_pairs,
                image_evidence=image_evidence,
                html_tables=html_tables,
            )
            if citable_units_enabled
            else AnswerGenerationProfile(
                generator_version=M1_ANSWER_GENERATOR_VERSION,
                generation_config_version=answer_config_version(answer_model),
                prompt_version=M1_ANSWER_PROMPT_VERSION,
            )
        )
        for support_model in ResearchModel:
            version = support_config_version(support_model)
            if citable_units_enabled:
                version = f"{version}-{M1_5_DOCUMENT_ATTRIBUTION_BATCH_VERSION}{table_suffix}"
            services[answer_model, support_model] = service(
                answer_generator=generators[answer_model],
                support_evaluator=evaluators[support_model],
                generation_profile=profile,
                validation_profile=_validation_profile(
                    support_model, citable_units_enabled, table_suffix
                ),
                generation_accounting=AnswerGenerationAccountingProfile(
                    provider="openai",
                    model=answer_model.value,
                    input_overhead_units=generation.input_overhead_limit,
                    maximum_output_units=OPENAI_ANSWER_MAX_OUTPUT_TOKENS,
                    cost_policy=_cost_policy(answer_model),
                ),
                statement_support_accounting=StatementSupportAccountingProfile(
                    provider="openai",
                    model=support_model.value,
                    configuration_version=version,
                    input_overhead_units=OPENAI_STATEMENT_SUPPORT_ACCOUNTING_INPUT_OVERHEAD_UNITS,
                    maximum_output_units=OPENAI_STATEMENT_SUPPORT_MAX_OUTPUT_TOKENS,
                    cost_policy=_cost_policy(support_model),
                ),
                rejection_diagnostic=(
                    _local_evidence_rejection_sink(answer_model, support_model)
                    if settings.local_model_failure_output
                    else None
                ),
            )
    return AnswerServices(services[DEFAULT_RESEARCH_MODEL, DEFAULT_RESEARCH_MODEL], services)
