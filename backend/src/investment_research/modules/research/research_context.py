"""Build the one final research context that every research output mode consumes."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from uuid import UUID

from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.research.answer_validation import GenerateValidatedAnswerService
from investment_research.modules.research.contracts import (
    DEFAULT_RESEARCH_MODEL,
    PreparedGenerationInput,
    ResearchContext,
    ResearchContextFallback,
    ResearchModel,
    ResearchProgressStage,
    ResearchRetrievalInput,
    ResearchRetrievalResult,
)
from investment_research.modules.research.retrieval import RetrieveResearchService
from investment_research.modules.search.fusion_contracts import LUNA_SELECTOR_VERSIONS

_LEGACY_MODEL_PAIRS = frozenset(
    {
        (DEFAULT_RESEARCH_MODEL, DEFAULT_RESEARCH_MODEL),
        (ResearchModel.TERRA, ResearchModel.TERRA),
    }
)


@dataclass(frozen=True, slots=True)
class BuildResearchContextService:
    """Run retrieval, reranking, eligibility, and budget fitting once for any output mode."""

    retrieval_service: RetrieveResearchService
    generation_service: GenerateValidatedAnswerService
    model_services: (
        Mapping[tuple[ResearchModel, ResearchModel], GenerateValidatedAnswerService] | None
    ) = None

    def generation_service_for(
        self, retrieval_input: ResearchRetrievalInput
    ) -> GenerateValidatedAnswerService:
        """Return the service whose generator budget fits the selected model pair."""

        selected_models = (retrieval_input.generation_model, retrieval_input.support_model)
        if self.model_services is None:
            if selected_models not in _LEGACY_MODEL_PAIRS:
                raise ValueError("selected research models are unavailable in this runtime")
            return self.generation_service
        selected_service = self.model_services.get(selected_models)
        if selected_service is None:
            raise ValueError("selected research models are unavailable in this runtime")
        return selected_service

    def build(
        self,
        context: WorkspaceContext,
        retrieval_input: ResearchRetrievalInput,
        *,
        progress: Callable[[UUID, ResearchProgressStage], None] | None = None,
        on_recorded: Callable[[UUID], None] | None = None,
    ) -> ResearchContext:
        """Persist one retrieval result and fit its eligible sources to the generation budget."""

        return self.build_with_service(
            self.generation_service_for(retrieval_input),
            context,
            retrieval_input,
            progress=progress,
            on_recorded=on_recorded,
        )

    def build_with_service(
        self,
        generation_service: GenerateValidatedAnswerService,
        context: WorkspaceContext,
        retrieval_input: ResearchRetrievalInput,
        *,
        progress: Callable[[UUID, ResearchProgressStage], None] | None = None,
        on_recorded: Callable[[UUID], None] | None = None,
    ) -> ResearchContext:
        """Build the context with a service the caller already resolved for this input."""

        if progress is None and on_recorded is None:
            retrieval_result = self.retrieval_service.retrieve(context, retrieval_input)
        elif on_recorded is None:
            retrieval_result = self.retrieval_service.retrieve(
                context, retrieval_input, progress=progress
            )
        else:
            retrieval_result = self.retrieval_service.retrieve(
                context, retrieval_input, progress=progress, on_recorded=on_recorded
            )
        prepared = generation_service.prepare_traced_generation_input(context, retrieval_result)
        return ResearchContext(
            retrieval_result=retrieval_result,
            generation_input=prepared.generation_input.model_copy(
                update={"chat_context": retrieval_input.chat_context}
            )
            if retrieval_input.chat_context
            else prepared.generation_input,
            trimmed_source_count=prepared.trimmed_source_count,
            fallback_reasons=_fallback_reasons(retrieval_input, retrieval_result, prepared),
        )


def _fallback_reasons(
    retrieval_input: ResearchRetrievalInput,
    retrieval_result: ResearchRetrievalResult,
    prepared: PreparedGenerationInput,
) -> tuple[ResearchContextFallback, ...]:
    """Derive fallback reasons only from persisted selection records and the budget result."""

    reasons: list[ResearchContextFallback] = []
    if (
        retrieval_input.rerank_with_luna
        and retrieval_result.retrieval_run.selector_config_version not in LUNA_SELECTOR_VERSIONS
    ):
        reasons.append(ResearchContextFallback.LUNA_RERANKING_UNAVAILABLE)
    if prepared.trimmed_source_count:
        reasons.append(ResearchContextFallback.SOURCES_TRIMMED_TO_BUDGET)
    if not prepared.generation_input.sources:
        reasons.append(ResearchContextFallback.NO_ELIGIBLE_SOURCES)
    return tuple(reasons)
