"""Focus allocation under real selector and preflight contracts, with offline providers."""

from unittest.mock import Mock
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from investment_research.modules.operations.application import ProviderCostPolicy
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.research.citable_unit_contracts import (
    CitableUnitLimitDetails,
    CitableUnitLimitError,
)
from investment_research.modules.research.contracts import (
    AnswerGenerationInput,
    ResearchRetrievalInput,
)
from investment_research.modules.research.errors import ResearchSourceIneligibleError
from investment_research.modules.research.focus_selection import FocusPolicy
from investment_research.modules.research.luna_reranking import (
    AccountedLunaReranker,
    ListwiseRanking,
    PointwiseGrades,
)
from investment_research.modules.search.contracts import (
    M1SelectionProfile,
    SelectedRetrievalCandidate,
)
from investment_research.modules.search.domain import FocusVersion, RetrievalOrigin
from investment_research.modules.search.fusion_contracts import RrfSelectionProfile
from investment_research.modules.search.persistence import SqlAlchemyRetrievalRepository
from investment_research.modules.search.reranking_contracts import RrfRerankingProfile
from tests.research_fakes import StaticRetrievalService
from tests.unit import test_dual_lane_research_retrieval as hybrid
from tests.unit import test_research_context as budget
from tests.unit.test_validated_answer_generation import make_context

PIN = FocusVersion(document_id=hybrid.DOCUMENT_ID, document_version_id=hybrid.VERSION_ID)
POLICY = FocusPolicy((PIN,))
OTHER = {"document_id": UUID(int=300), "document_version_id": UUID(int=301)}


def passage(i: int, focus: bool, length: int = 2) -> SelectedRetrievalCandidate:
    hit = hybrid.make_lexical_hit().model_copy(
        update={"chunk_id": UUID(int=100 + i), "text": "x" * length, **({} if focus else OTHER)}
    )
    return SelectedRetrievalCandidate(
        **hit.model_dump(), origin=RetrievalOrigin.LEXICAL, rank=i + 1, selection_rank=1
    )


@pytest.mark.parametrize(
    ("primary", "other", "cap", "target", "count"),
    [
        (10, 10, 8, 5, 5),
        (2, 10, 8, 5, 2),
        (10, 1, 8, 5, 7),
        (10, 0, 8, 5, 8),
        (0, 10, 8, 5, 0),
        (0, 0, 8, 5, 0),
        (10, 10, 1, 5, 1),
        (10, 10, 2, 5, 1),
        (10, 10, 4, 5, 3),
        (10, 10, 8, 4, 4),
        (10, 10, 8, 6, 6),
    ],
)
def test_proportional_reservations_and_backfill(
    primary: int, other: int, cap: int, target: int, count: int
) -> None:
    pool = tuple(passage(i, i >= other) for i in range(primary + other))
    selected = FocusPolicy((PIN,), target).select(pool + pool, cap, 24000)
    assert len(selected) == min(primary + other, cap)
    assert sum(map(POLICY.focused, selected)) == count
    assert [s.rank for s in selected] == sorted({s.rank for s in selected})
    assert [s.selection_rank for s in selected] == list(range(1, len(selected) + 1))


def test_long_focus_does_not_displace_a_feasible_pair() -> None:
    pool = (passage(0, True, 10), passage(1, True, 6), passage(2, False, 4))
    assert [hit.rank for hit in POLICY.select(pool, 2, 10)] == [2, 3]
    neighbor = pool[0].model_copy(
        update={"origin": RetrievalOrigin.STRUCTURED, "document_version_id": UUID(int=999)}
    )
    with pytest.raises(ResearchSourceIneligibleError):
        POLICY.select((*pool, neighbor), 2, 10)


@pytest.mark.parametrize("focus", [None, POLICY])
@pytest.mark.parametrize(
    ("minimum", "ranks"), [(0, [2, 4, 3, 5, 1]), (1, [2, 4, 3, 5]), (2, [2, 4]), (3, [2])]
)
def test_pointwise_filters_before_focus_and_keeps_stable_ties(
    minimum: int, ranks: list[int], focus: FocusPolicy | None
) -> None:
    usage = ProviderUsage(input_units=1, output_units=1)
    grader = Mock(return_value=PointwiseGrades((0, 3, 1, 2, 1), usage))
    luna = AccountedLunaReranker(
        Mock(),
        hybrid.make_provider_operation_executor(),
        "gpt-6-luna",
        ProviderCostPolicy(0, 0),
        grader,
    )
    pool = tuple(passage(i, i == 0) for i in range(5))
    result = luna.pointwise(
        make_context(),
        UUID(int=1),
        "Revenue?",
        pool,
        chunk_limit=8,
        character_limit=24000,
        focus=focus,
        minimum_score=minimum,
    )
    assert result is not None
    assert [hit.rank for hit in result] == ranks
    assert [hit.selection_rank for hit in result] == list(range(1, len(ranks) + 1))
    # A short zero cannot fill the last gap, even if the longer positive hits do not fit.
    if minimum == 1:
        short = (passage(0, True, 1), *(passage(i, False, 10) for i in range(1, 5)))
        assert (
            luna.pointwise(
                make_context(),
                UUID(int=2),
                "Revenue?",
                short,
                chunk_limit=8,
                character_limit=1,
                focus=focus,
                minimum_score=minimum,
            )
            == ()
        )


@pytest.mark.parametrize("mode", ["rrf", "m1", "bge", "fallback", "pointwise", "listwise"])
def test_scoped_retrieval_respects_persistence_and_provider_order(mode: str) -> None:
    uow = hybrid.RecordingUnitOfWork()
    uow.lexical_search_mock.eligible_focus_versions.return_value = (PIN,)
    hits = tuple(
        hybrid.make_lexical_hit().model_copy(
            update={"chunk_id": UUID(int=400 + i), **({} if i < 6 else OTHER)}
        )
        for i in range(12)
    )
    uow.lexical_search_mock.search.side_effect = [hits[6:], hits[:6]] * 2
    embedding, dense = hybrid.make_provider_mocks()
    bge, accounted = hybrid.make_accounted_reranker(uow)
    usage = ProviderUsage(input_units=1, output_units=1)
    provider = Mock(
        return_value=ListwiseRanking(
            (2, 4, 6, 8, 10, 12, 1, 3) if mode == "listwise" else (), usage
        )
    )
    grader = Mock(return_value=PointwiseGrades((2,) * 12, usage))
    luna = AccountedLunaReranker(
        provider,
        hybrid.make_provider_operation_executor(),
        "gpt-5.6-luna",
        ProviderCostPolicy(0, 0),
        grader,
    )
    use_luna = mode in {"fallback", "pointwise", "listwise"}
    uow.lexical_search_mock.search_pages.return_value = ()
    service = hybrid.make_service(
        uow,
        embedding_provider=embedding,
        dense_retriever=dense,
        lexical_limit=12,
        identifiers=tuple(UUID(int=i) for i in range(500, 520)),
        selection_profile=RrfRerankingProfile()
        if mode == "bge"
        else M1SelectionProfile()
        if mode == "m1"
        else RrfSelectionProfile(),
        reranking=accounted if mode == "bge" else None,
        expand_page_context=use_luna,
        luna_reranker=luna if use_luna else None,
    )
    context = hybrid.make_context()
    result = service.retrieve(
        context,
        ResearchRetrievalInput(
            question="Revenue?",
            focus_document_ids=(PIN.document_id,),
            rerank_with_luna=use_luna,
            luna_strategy="pointwise" if mode == "pointwise" else None,
        ),
    )
    SqlAlchemyRetrievalRepository(Mock(spec=Session)).add_result(
        context, result.retrieval_run, result.candidates
    )
    assert len(result.sources) == 8
    assert sum(map(POLICY.focused, result.sources)) == (2 if mode == "listwise" else 5)
    assert bge.rerank.call_count == int(mode == "bge")
    assert provider.call_count == int(mode in {"fallback", "listwise"})
    assert grader.call_count == int(mode == "pointwise")
    if mode == "listwise":
        assert [s.chunk_id for s in result.sources] == [h.chunk_id for h in hits[6:] + hits[:2]]


@pytest.mark.parametrize("long_first", [False, True])
def test_preflight_retains_both_groups_and_rejects_replaced_budget_member(
    monkeypatch: pytest.MonkeyPatch,
    long_first: bool,
) -> None:
    result = budget.make_hybrid_result()
    first, second = result.sources
    pin = FocusVersion(document_id=first.document_id, document_version_id=first.document_version_id)
    if long_first:
        first = first.model_copy(update={"text": "x" * 600})
    third = result.candidates[1].model_copy(
        update={"id": UUID(int=777), "chunk_id": UUID(int=778), "rank": 3}
    )
    extra = second.model_copy(
        update={**OTHER, "retrieval_candidate_id": third.id, "chunk_id": third.chunk_id}
    )
    run = result.retrieval_run
    run = run.model_copy(
        update={
            "filters": run.filters.model_copy(update={"focus_versions": (pin,)}),
            "context_chunk_limit": 3,
        }
    )
    result = result.model_copy(
        update={
            "retrieval_run": run,
            "sources": (first, second, extra),
            "candidates": (*result.candidates, third),
        }
    )
    service, generator, sizes = budget.make_budgeted_service(monkeypatch, source_limit=2)
    if long_first:

        def preflight(data: AnswerGenerationInput) -> None:
            sizes.append(len(data.sources))
            size = sum(len(source.text) for source in data.sources)
            if size > 600:
                raise CitableUnitLimitError(
                    "over budget",
                    details=CitableUnitLimitDetails(
                        kind="input_metadata", observed=size, limit=600
                    ),
                )

        monkeypatch.setattr(generator, "preflight", preflight)
    builder = budget.make_builder(StaticRetrievalService(result=result), service)
    built = builder.build(
        make_context(),
        ResearchRetrievalInput(
            question=result.request.question, focus_document_ids=(pin.document_id,)
        ),
    )
    assert sizes == [3, 2]
    assert not generator.calls
    assert built.trimmed_source_count == 1
    assert [s.chunk_id for s in built.generation_input.sources] == [
        (second if long_first else first).chunk_id,
        extra.chunk_id,
    ]
    forged = built.generation_input.model_copy(
        update={"sources": service._build_generation_input(result).sources[:2]}
    )
    with pytest.raises(ValueError, match="budget removed"):
        built.model_copy(update={"generation_input": forged}).require_consistency()
