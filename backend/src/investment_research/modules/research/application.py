"""Validated answer services and stable research application imports."""

from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from uuid import UUID

from investment_research.modules.evidence.ports import (
    StatementSupportProviderError,
    StatementSupportProviderTransientError,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import (
    ProviderBudgetExceededError,
    ProviderUsageExceededReservationError,
)
from investment_research.modules.operations.ports import OperationTracer
from investment_research.modules.research.answer_validation import (
    AnswerGenerationAccountingProfile as AnswerGenerationAccountingProfile,
)
from investment_research.modules.research.answer_validation import (
    GenerateValidatedAnswerService as GenerateValidatedAnswerService,
)
from investment_research.modules.research.answer_validation import RejectionDiagnostic
from investment_research.modules.research.answer_validation import (
    StatementSupportAccountingProfile as StatementSupportAccountingProfile,
)
from investment_research.modules.research.citable_unit_contracts import CitableUnitLimitError
from investment_research.modules.research.contracts import (
    DEFAULT_RESEARCH_MODEL,
    AnswerGenerationInput,
    ResearchModel,
    ResearchProgressStage,
    ResearchRetrievalInput,
    ValidatedAnswerResult,
)
from investment_research.modules.research.domain import AnswerState
from investment_research.modules.research.errors import (
    ResearchProviderUnavailableError as ResearchProviderUnavailableError,
)
from investment_research.modules.research.ports import (
    AnswerGenerationProviderError,
    AnswerGenerationProviderTransientError,
)
from investment_research.modules.research.retrieval import (
    M1QueryRetrievalDependencies as M1QueryRetrievalDependencies,
)
from investment_research.modules.research.retrieval import (
    QueryEmbeddingAccountingProfile as QueryEmbeddingAccountingProfile,
)
from investment_research.modules.research.retrieval import (
    RetrieveResearchService as RetrieveResearchService,
)
from investment_research.modules.research.retrieval import (
    build_effective_retrieval_filters as build_effective_retrieval_filters,
)


@dataclass(frozen=True, slots=True)
class AnswerResearchRequestService:
    """Run retrieval and validated answer persistence as one application use case."""

    retrieval_service: RetrieveResearchService
    generation_service: GenerateValidatedAnswerService
    model_services: (
        Mapping[tuple[ResearchModel, ResearchModel], GenerateValidatedAnswerService] | None
    ) = None
    tracer: OperationTracer | None = None

    def answer(
        self,
        context: WorkspaceContext,
        retrieval_input: ResearchRetrievalInput,
        *,
        progress: Callable[[UUID, ResearchProgressStage], None] | None = None,
        on_context: Callable[[AnswerGenerationInput], None] | None = None,
        on_rejection: RejectionDiagnostic | None = None,
    ) -> ValidatedAnswerResult:
        """Return only the validated terminal result of one research request."""

        with self.tracer.start_span("research.answer") if self.tracer else nullcontext() as span:
            try:
                result = self._answer(
                    context,
                    retrieval_input,
                    progress=progress,
                    on_context=on_context,
                    on_rejection=on_rejection,
                )
            except Exception as error:
                if span is not None:
                    span.set_attribute("outcome", "failed")
                    if isinstance(error, ResearchProviderUnavailableError):
                        span.set_attribute("research.request.id", str(error.research_request_id))
                        span.record_error("provider_unavailable")
                    elif isinstance(error, CitableUnitLimitError):
                        span.record_error("context_limit")
                    else:
                        span.record_error("research_failed")
                raise

            if span is not None:
                answer = result.answer
                span.set_attribute("research.request.id", str(answer.research_request_id))
                span.set_attribute("lifecycle.state", answer.state.value)
                span.set_attribute(
                    "outcome",
                    "accepted"
                    if answer.state is AnswerState.STREAMED
                    else answer.state.value.lower(),
                )
            return result

    def _answer(
        self,
        context: WorkspaceContext,
        retrieval_input: ResearchRetrievalInput,
        *,
        progress: Callable[[UUID, ResearchProgressStage], None] | None,
        on_context: Callable[[AnswerGenerationInput], None] | None,
        on_rejection: RejectionDiagnostic | None,
    ) -> ValidatedAnswerResult:
        """Run the selected retrieval and generation services inside the request span."""

        selected_models = (retrieval_input.generation_model, retrieval_input.support_model)
        if self.model_services is None:
            if selected_models not in (
                (DEFAULT_RESEARCH_MODEL, DEFAULT_RESEARCH_MODEL),
                (ResearchModel.TERRA, ResearchModel.TERRA),
            ):
                raise ValueError("selected research models are unavailable in this runtime")
            generation_service = self.generation_service
        else:
            selected_service = self.model_services.get(selected_models)
            if selected_service is None:
                raise ValueError("selected research models are unavailable in this runtime")
            generation_service = selected_service

        if progress is None:
            retrieval_result = self.retrieval_service.retrieve(context, retrieval_input)
        else:
            retrieval_result = self.retrieval_service.retrieve(
                context, retrieval_input, progress=progress
            )
        try:
            if on_rejection is not None:
                return generation_service.generate(
                    context,
                    retrieval_result,
                    progress=progress,
                    on_context=on_context,
                    on_rejection=on_rejection,
                )
            if on_context is not None:
                return generation_service.generate(
                    context, retrieval_result, progress=progress, on_context=on_context
                )
            if progress is None:
                return generation_service.generate(context, retrieval_result)
            return generation_service.generate(context, retrieval_result, progress=progress)
        except (
            AnswerGenerationProviderError,
            StatementSupportProviderError,
            ProviderBudgetExceededError,
            ProviderUsageExceededReservationError,
        ) as error:
            retriable = isinstance(
                error,
                (
                    AnswerGenerationProviderTransientError,
                    StatementSupportProviderTransientError,
                ),
            )
            raise ResearchProviderUnavailableError(
                retrieval_result.request.id,
                retriable=retriable,
            ) from error
