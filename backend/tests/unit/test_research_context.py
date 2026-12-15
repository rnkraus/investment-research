"""The shared research context builder fixes one context before any output mode acts on it."""

from typing import cast
from unittest.mock import create_autospec
from uuid import UUID

import pytest

from investment_research.modules.research.answer_validation import GenerateValidatedAnswerService
from investment_research.modules.research.application import AnswerResearchRequestService
from investment_research.modules.research.citable_unit_contracts import (
    CitableUnitLimitDetails,
    CitableUnitLimitError,
)
from investment_research.modules.research.contracts import (
    AnswerGenerationInput,
    ResearchContext,
    ResearchContextFallback,
    ResearchModel,
    ResearchRetrievalInput,
    ResearchRetrievalResult,
)
from investment_research.modules.research.domain import AnswerState
from investment_research.modules.research.ports import AnswerGenerationInputBuilder
from investment_research.modules.research.research_context import BuildResearchContextService
from investment_research.modules.research.retrieval import RetrieveResearchService
from investment_research.modules.search.domain import RetrievalMode
from investment_research.modules.search.fusion_contracts import (
    LUNA_POINTWISE_SELECTOR_VERSION,
    LUNA_RERANK_SELECTOR_VERSION,
)
from tests.unit.test_research_provider_policy import StaticRetrievalService
from tests.unit.test_validated_answer_generation import (
    RecordingAnswerValidationUnitOfWork,
    StaticAnswerGenerator,
    make_answer_proposal,
    make_context,
    make_retrieval_result,
    make_service,
)

BASELINE_SELECTOR_VERSION = "test-hybrid-v1"


def make_hybrid_result(
    *, selector_config_version: str = BASELINE_SELECTOR_VERSION
) -> ResearchRetrievalResult:
    """Return one persisted dual-lane result with two ranked canonical sources."""

    original = make_retrieval_result()
    first_candidate = original.candidates[0]
    first_source = original.sources[0]
    other_candidate = first_candidate.model_copy(
        update={"id": UUID(int=201), "chunk_id": UUID(int=202), "rank": 2}
    )
    other_source = first_source.model_copy(
        update={"retrieval_candidate_id": other_candidate.id, "chunk_id": other_candidate.chunk_id}
    )
    return ResearchRetrievalResult(
        request=original.request,
        retrieval_run=original.retrieval_run.model_copy(
            update={
                "mode": RetrievalMode.DUAL_LANE,
                "embedding_config_version": "test-embedding-v1",
                "dense_index_config_version": "test-index-v1",
                "selector_config_version": selector_config_version,
                "dense_candidate_limit": 10,
                "context_chunk_limit": 2,
                "context_character_limit": 1000,
            }
        ),
        candidates=(first_candidate, other_candidate),
        sources=(first_source, other_source),
    )


def make_budgeted_service(
    monkeypatch: pytest.MonkeyPatch, *, source_limit: int
) -> tuple[GenerateValidatedAnswerService, StaticAnswerGenerator, list[int]]:
    """Return a real generation service whose local preflight accepts at most source_limit."""

    builder = create_autospec(AnswerGenerationInputBuilder, instance=True)
    builder.build.side_effect = lambda _, result: (
        GenerateValidatedAnswerService._build_generation_input(result)
    )
    service, generator = make_service(
        RecordingAnswerValidationUnitOfWork(),
        make_answer_proposal(),
        generation_input_builder=builder,
    )
    preflight_sizes: list[int] = []

    def preflight(generation_input: AnswerGenerationInput) -> None:
        size = len(generation_input.sources)
        preflight_sizes.append(size)
        if size > source_limit:
            raise CitableUnitLimitError(
                "synthetic metadata budget exceeded",
                details=CitableUnitLimitDetails(
                    kind="input_metadata", observed=size + 10, limit=source_limit + 10
                ),
            )

    monkeypatch.setattr(generator, "preflight", preflight, raising=False)
    return service, generator, preflight_sizes


def make_builder(
    retrieval: StaticRetrievalService, generation: GenerateValidatedAnswerService
) -> BuildResearchContextService:
    return BuildResearchContextService(
        retrieval_service=cast(RetrieveResearchService, retrieval),
        generation_service=generation,
    )


def test_builder_fits_the_budget_and_names_trimming_without_any_model_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    service, generator, preflight_sizes = make_budgeted_service(monkeypatch, source_limit=1)
    retrieval = StaticRetrievalService(result=make_hybrid_result())
    retrieval_input = ResearchRetrievalInput(question=retrieval.result.request.question)

    research_context = make_builder(retrieval, service).build(make_context(), retrieval_input)

    assert retrieval.calls == [(make_context(), retrieval_input)]
    assert research_context.retrieval_result == retrieval.result
    assert [source.chunk_id for source in research_context.generation_input.sources] == [
        retrieval.result.sources[0].chunk_id
    ]
    assert research_context.trimmed_source_count == 1
    assert research_context.fallback_reasons == (ResearchContextFallback.SOURCES_TRIMMED_TO_BUDGET,)
    assert (research_context.context_chunk_limit, research_context.context_character_limit) == (
        2,
        1000,
    )
    assert preflight_sizes == [2, 1]
    assert generator.calls == []
    assert unit_of_work.enter_count == 0


def test_identical_input_builds_an_identical_context_that_the_answer_path_consumes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, generator, _ = make_budgeted_service(monkeypatch, source_limit=2)
    retrieval = StaticRetrievalService(result=make_hybrid_result())
    retrieval_input = ResearchRetrievalInput(question=retrieval.result.request.question)
    builder = make_builder(retrieval, service)

    first = builder.build(make_context(), retrieval_input)
    second = builder.build(make_context(), retrieval_input)
    observed: list[AnswerGenerationInput] = []
    result = AnswerResearchRequestService(
        retrieval_service=cast(RetrieveResearchService, retrieval),
        generation_service=service,
    ).answer(make_context(), retrieval_input, on_context=observed.append)

    assert first == second
    assert first.fallback_reasons == ()
    assert observed == generator.calls == [first.generation_input]
    assert result.answer.state is AnswerState.STREAMED
    assert result.answer.research_request_id == first.retrieval_result.request.id


@pytest.mark.parametrize(
    ("rerank_with_luna", "selector_config_version", "expected"),
    [
        (True, BASELINE_SELECTOR_VERSION, (ResearchContextFallback.LUNA_RERANKING_UNAVAILABLE,)),
        (True, LUNA_RERANK_SELECTOR_VERSION, ()),
        (True, LUNA_POINTWISE_SELECTOR_VERSION, ()),
        (False, BASELINE_SELECTOR_VERSION, ()),
    ],
)
def test_luna_fallback_is_derived_from_the_persisted_selector_version(
    monkeypatch: pytest.MonkeyPatch,
    rerank_with_luna: bool,
    selector_config_version: str,
    expected: tuple[ResearchContextFallback, ...],
) -> None:
    service, _, _ = make_budgeted_service(monkeypatch, source_limit=2)
    retrieval = StaticRetrievalService(
        result=make_hybrid_result(selector_config_version=selector_config_version)
    )
    retrieval_input = ResearchRetrievalInput(
        question=retrieval.result.request.question, rerank_with_luna=rerank_with_luna
    )

    research_context = make_builder(retrieval, service).build(make_context(), retrieval_input)

    assert research_context.fallback_reasons == expected


def test_empty_eligible_context_is_named_instead_of_silently_passed_on() -> None:
    service, generator = make_service(RecordingAnswerValidationUnitOfWork(), make_answer_proposal())
    empty = make_retrieval_result().model_copy(update={"candidates": (), "sources": ()})
    retrieval = StaticRetrievalService(result=empty)

    research_context = make_builder(retrieval, service).build(
        make_context(), ResearchRetrievalInput(question=empty.request.question)
    )

    assert research_context.generation_input.sources == ()
    assert research_context.trimmed_source_count == 0
    assert research_context.fallback_reasons == (ResearchContextFallback.NO_ELIGIBLE_SOURCES,)
    assert generator.calls == []


def test_unavailable_model_pair_fails_before_retrieval() -> None:
    service, _ = make_service(RecordingAnswerValidationUnitOfWork(), make_answer_proposal())
    retrieval = StaticRetrievalService()

    with pytest.raises(ValueError, match="selected research models are unavailable"):
        make_builder(retrieval, service).build(
            make_context(),
            ResearchRetrievalInput(
                question=retrieval.result.request.question, support_model=ResearchModel.LUNA
            ),
        )

    assert retrieval.calls == []


def test_context_rejects_generation_input_from_another_request_or_source() -> None:
    result = make_retrieval_result()
    generation_input = GenerateValidatedAnswerService._build_generation_input(result)

    with pytest.raises(ValueError, match="does not belong to the research request"):
        ResearchContext(
            retrieval_result=result,
            generation_input=generation_input.model_copy(
                update={"research_request_id": UUID(int=999)}
            ),
            trimmed_source_count=0,
        )
    foreign_source = generation_input.sources[0].model_copy(
        update={"retrieval_candidate_id": UUID(int=998)}
    )
    with pytest.raises(ValueError, match="source outside the retrieval result"):
        ResearchContext(
            retrieval_result=result,
            generation_input=generation_input.model_copy(update={"sources": (foreign_source,)}),
            trimmed_source_count=0,
        )
