"""The shared research context builder fixes one context before any output mode acts on it."""

from typing import cast
from unittest.mock import create_autospec
from uuid import UUID

import pytest

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.processing.domain import StructureBlock, StructureBlockType
from investment_research.modules.research.answer_validation import GenerateValidatedAnswerService
from investment_research.modules.research.application import AnswerResearchRequestService
from investment_research.modules.research.citable_unit_contracts import (
    CitableAnswerGenerationInput,
    CitableUnitError,
    CitableUnitLimitDetails,
    CitableUnitLimitError,
    CitableUnitSource,
)
from investment_research.modules.research.citable_units import build_citable_unit_catalog
from investment_research.modules.research.contracts import (
    AnswerGenerationInput,
    ResearchContext,
    ResearchContextFallback,
    ResearchModel,
    ResearchRetrievalInput,
    ResearchRetrievalResult,
)
from investment_research.modules.research.domain import AnswerState, ResearchScopeError
from investment_research.modules.research.ports import AnswerGenerationInputBuilder
from investment_research.modules.research.research_context import BuildResearchContextService
from investment_research.modules.research.retrieval import RetrieveResearchService
from investment_research.modules.search.domain import RetrievalMode
from investment_research.modules.search.fusion_contracts import (
    LUNA_POINTWISE_SELECTOR_VERSION,
    LUNA_RERANK_SELECTOR_VERSION,
)
from tests.research_fakes import StaticRetrievalService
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
        (True, "m1-5-rrf-page-luna-pointwise-v1", ()),
        (True, LUNA_POINTWISE_SELECTOR_VERSION, ()),
        (True, LUNA_POINTWISE_SELECTOR_VERSION + ":pdf-report-v1", ()),
        (True, "m1-5-rrf-page-luna-pointwise-min2-v2", ()),
        (True, "m1-5-rrf-page-luna-pointwise-min3-v2", ()),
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


def make_valid_context(
    *,
    keep: tuple[int, ...] = (0, 1),
    trimmed_source_count: int = 0,
    selector_config_version: str = BASELINE_SELECTOR_VERSION,
) -> ResearchContext:
    """Return a context that keeps the given retrieval positions in their original order."""

    result = make_hybrid_result(selector_config_version=selector_config_version)
    full_input = GenerateValidatedAnswerService._build_generation_input(result)
    reasons: list[ResearchContextFallback] = []
    if trimmed_source_count:
        reasons.append(ResearchContextFallback.SOURCES_TRIMMED_TO_BUDGET)
    if not keep:
        reasons.append(ResearchContextFallback.NO_ELIGIBLE_SOURCES)
    return ResearchContext(
        retrieval_result=result,
        generation_input=full_input.model_copy(
            update={"sources": tuple(full_input.sources[index] for index in keep)}
        ),
        trimmed_source_count=trimmed_source_count,
        fallback_reasons=tuple(reasons),
    )


@pytest.mark.parametrize(
    ("keep", "trimmed_source_count"),
    [
        pytest.param((0, 1), 0, id="complete"),
        pytest.param((1,), 0, id="eligibility-filtered-head"),
        pytest.param((0,), 0, id="eligibility-filtered-tail"),
        pytest.param((0,), 1, id="budget-trimmed-tail"),
        pytest.param((), 0, id="nothing-eligible"),
        pytest.param((), 2, id="everything-trimmed"),
    ],
)
def test_ordered_eligible_subsets_and_budget_prefixes_are_valid_contexts(
    keep: tuple[int, ...], trimmed_source_count: int
) -> None:
    research_context = make_valid_context(keep=keep, trimmed_source_count=trimmed_source_count)

    research_context.require_consistency()
    assert len(research_context.generation_input.sources) == len(keep)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("text", "Rewritten source text.", id="text"),
        pytest.param("document_id", UUID(int=301), id="document"),
        pytest.param("document_version_id", UUID(int=302), id="document-version"),
        pytest.param("chunk_id", UUID(int=303), id="chunk"),
        pytest.param("structure_block_id", UUID(int=304), id="structure-block"),
        pytest.param("page_number", 7, id="page"),
        pytest.param("source_locator_kind", SourceLocatorKind.TEXT_PASSAGE, id="locator-kind"),
    ],
)
def test_context_rejects_a_source_that_differs_from_its_canonical_record(
    field: str, value: object
) -> None:
    valid = make_valid_context()
    sources = valid.generation_input.sources
    tampered = valid.generation_input.model_copy(
        update={"sources": (sources[0].model_copy(update={field: value}), sources[1])}
    )

    with pytest.raises(ValueError, match="differs from its canonical retrieval source"):
        valid.model_copy(update={"generation_input": tampered}).require_consistency()


def test_context_rejects_a_changed_question_and_reordered_sources() -> None:
    valid = make_valid_context()
    sources = valid.generation_input.sources

    with pytest.raises(ValueError, match="question differs from the research request"):
        ResearchContext(
            retrieval_result=valid.retrieval_result,
            generation_input=valid.generation_input.model_copy(
                update={"question": "A different synthetic question?"}
            ),
            trimmed_source_count=0,
        )
    with pytest.raises(ValueError, match="must keep the retrieval order"):
        ResearchContext(
            retrieval_result=valid.retrieval_result,
            generation_input=valid.generation_input.model_copy(
                update={"sources": (sources[1], sources[0])}
            ),
            trimmed_source_count=0,
        )


@pytest.mark.parametrize(
    ("keep", "trimmed_source_count", "message"),
    [
        pytest.param((0,), 2, "trimmed source count exceeds", id="more-trimmed-than-removed"),
        pytest.param((0, 1), 1, "trimmed source count exceeds", id="trimmed-but-complete"),
        pytest.param((1,), 1, "source the budget removed", id="source-from-trimmed-tail"),
    ],
)
def test_context_rejects_impossible_budget_trimming(
    keep: tuple[int, ...], trimmed_source_count: int, message: str
) -> None:
    result = make_hybrid_result()
    full_input = GenerateValidatedAnswerService._build_generation_input(result)

    with pytest.raises(ValueError, match=message):
        ResearchContext(
            retrieval_result=result,
            generation_input=full_input.model_copy(
                update={"sources": tuple(full_input.sources[index] for index in keep)}
            ),
            trimmed_source_count=trimmed_source_count,
            fallback_reasons=(ResearchContextFallback.SOURCES_TRIMMED_TO_BUDGET,),
        )


@pytest.mark.parametrize(
    ("keep", "trimmed_source_count", "reasons", "selector_version", "message"),
    [
        pytest.param(
            (0,), 1, (), BASELINE_SELECTOR_VERSION, "budget fallback", id="missing-trim-reason"
        ),
        pytest.param(
            (0, 1),
            0,
            (ResearchContextFallback.SOURCES_TRIMMED_TO_BUDGET,),
            BASELINE_SELECTOR_VERSION,
            "budget fallback",
            id="spurious-trim-reason",
        ),
        pytest.param(
            (), 0, (), BASELINE_SELECTOR_VERSION, "empty-context fallback", id="missing-empty"
        ),
        pytest.param(
            (0, 1),
            0,
            (ResearchContextFallback.NO_ELIGIBLE_SOURCES,),
            BASELINE_SELECTOR_VERSION,
            "empty-context fallback",
            id="spurious-empty",
        ),
        pytest.param(
            (0, 1),
            0,
            (ResearchContextFallback.LUNA_RERANKING_UNAVAILABLE,),
            LUNA_RERANK_SELECTOR_VERSION,
            "contradicts a Luna-selected",
            id="luna-reason-on-luna-run",
        ),
        pytest.param(
            (0, 1),
            0,
            (
                ResearchContextFallback.LUNA_RERANKING_UNAVAILABLE,
                ResearchContextFallback.LUNA_RERANKING_UNAVAILABLE,
            ),
            BASELINE_SELECTOR_VERSION,
            "must be unique",
            id="duplicate-reason",
        ),
    ],
)
def test_context_rejects_fallback_reasons_that_contradict_its_records(
    keep: tuple[int, ...],
    trimmed_source_count: int,
    reasons: tuple[ResearchContextFallback, ...],
    selector_version: str,
    message: str,
) -> None:
    valid = make_valid_context(
        keep=keep,
        trimmed_source_count=trimmed_source_count,
        selector_config_version=selector_version,
    )

    with pytest.raises(ValueError, match=message):
        valid.model_copy(update={"fallback_reasons": reasons}).require_consistency()


def test_answer_generation_rejects_a_tampered_copy_before_callbacks_or_model_calls() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    service, generator = make_service(unit_of_work, make_answer_proposal())
    valid = make_valid_context()
    tampered = valid.model_copy(
        update={
            "generation_input": valid.generation_input.model_copy(
                update={"question": "A different synthetic question?"}
            )
        }
    )
    observed: list[AnswerGenerationInput] = []

    with pytest.raises(ValueError, match="question differs"):
        service.generate_with_context(make_context(), tampered, on_context=observed.append)

    assert observed == generator.calls == []
    assert unit_of_work.enter_count == 0


def test_answer_generation_rejects_citable_input_scoped_to_another_workspace() -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    service, generator = make_service(unit_of_work, make_answer_proposal())
    valid = make_valid_context()
    foreign = make_context().model_copy(update={"workspace_id": UUID(int=999)})
    citable_input = CitableAnswerGenerationInput.model_construct(
        research_request_id=valid.generation_input.research_request_id,
        question=valid.generation_input.question,
        sources=valid.generation_input.sources,
        context=foreign,
        catalog=None,
    )
    observed: list[AnswerGenerationInput] = []

    with pytest.raises(ResearchScopeError, match="outside the research workspace"):
        service.generate_with_context(
            make_context(),
            valid.model_copy(update={"generation_input": citable_input}),
            on_context=observed.append,
        )

    assert observed == generator.calls == []
    assert unit_of_work.enter_count == 0


def test_context_rejects_a_negative_trimmed_source_count_from_a_copy() -> None:
    valid = make_valid_context()

    with pytest.raises(ValueError, match="must not be negative"):
        valid.model_copy(update={"trimmed_source_count": -1}).require_consistency()


def make_citable_context() -> ResearchContext:
    """Return a valid context whose generation input carries a real scoped unit catalog."""

    result = make_retrieval_result()
    canonical = result.sources[0]
    block = StructureBlock(
        id=canonical.structure_block_id,
        workspace_id=make_context().workspace_id,
        processing_run_id=UUID(int=401),
        document_version_id=canonical.document_version_id,
        source_locator_kind=canonical.source_locator_kind,
        page_number=canonical.page_number,
        block_type=StructureBlockType.PARAGRAPH,
        ordinal=0,
        text=canonical.text,
        start_character=0,
        end_character=len(canonical.text),
        created_at=result.request.created_at,
    )
    catalog = build_citable_unit_catalog(
        context=make_context(),
        research_request_id=result.request.id,
        sources=(CitableUnitSource(block=block, source=canonical),),
    )
    return ResearchContext(
        retrieval_result=result,
        generation_input=CitableAnswerGenerationInput.from_catalog(
            context=make_context(), question=result.request.question, catalog=catalog
        ),
        trimmed_source_count=0,
    )


def tamper_catalog(research_context: ResearchContext, case: str) -> ResearchContext:
    """Return a copy whose outer input stays valid while its nested catalog is changed."""

    generation_input = cast(CitableAnswerGenerationInput, research_context.generation_input)
    catalog = generation_input.catalog
    item = catalog.sources[0]
    match case:
        case "workspace":
            tampered = catalog.model_copy(update={"workspace_id": UUID(int=999)})
        case "research-request":
            tampered = catalog.model_copy(update={"research_request_id": UUID(int=998)})
        case "source-provenance":
            tampered = catalog.model_copy(
                update={
                    "sources": (
                        item.model_copy(
                            update={
                                "source": item.source.model_copy(
                                    update={"document_id": UUID(int=997)}
                                )
                            }
                        ),
                    )
                }
            )
        case "source-content":
            tampered = catalog.model_copy(
                update={
                    "sources": (
                        item.model_copy(
                            update={
                                "block": item.block.model_copy(
                                    update={"text": "Rewritten synthetic block text."}
                                )
                            }
                        ),
                    )
                }
            )
        case _:
            raise AssertionError(case)
    return research_context.model_copy(
        update={"generation_input": generation_input.model_copy(update={"catalog": tampered})}
    )


CATALOG_CASES = ("workspace", "research-request", "source-provenance", "source-content")


def test_valid_citable_context_passes_consistency() -> None:
    make_citable_context().require_consistency()


@pytest.mark.parametrize("case", CATALOG_CASES)
def test_context_rejects_a_tampered_nested_catalog(case: str) -> None:
    with pytest.raises(CitableUnitError, match="contains an invalid catalog"):
        tamper_catalog(make_citable_context(), case).require_consistency()


@pytest.mark.parametrize("case", CATALOG_CASES)
def test_answer_generation_rejects_a_tampered_catalog_before_callbacks_or_model_calls(
    case: str,
) -> None:
    unit_of_work = RecordingAnswerValidationUnitOfWork()
    service, generator = make_service(unit_of_work, make_answer_proposal())
    observed: list[AnswerGenerationInput] = []

    with pytest.raises(CitableUnitError, match="contains an invalid catalog"):
        service.generate_with_context(
            make_context(),
            tamper_catalog(make_citable_context(), case),
            on_context=observed.append,
        )

    assert observed == generator.calls == []
    assert unit_of_work.enter_count == 0
