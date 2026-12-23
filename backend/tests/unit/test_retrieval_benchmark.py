"""Check the frozen diagnostic groups and strict marker scoring on synthetic data."""

from uuid import UUID

import pytest

from scripts.portfolio_snapshots import RecordedPassage, RecordedSelection
from scripts.retrieval_benchmark import GROUPS, rank_summary, score
from scripts.score_portfolio_retrieval import Case, EvidencePassage, Target

CASE = Case(
    id="A01",
    kind="answer",
    question="What changed?",
    expected="New capacity.",
    context_targets=(
        Target(
            id="capacity",
            source="report",
            pages=(2,),
            markers=("new capacity",),
            alternatives=(EvidencePassage(source="letter", pages=(4,), markers=("expansion",)),),
        ),
    ),
)


def selection(*pages: int | None, source: str = "report", text: str = "other") -> RecordedSelection:
    return RecordedSelection(
        case="A01",
        question=CASE.question,
        stage="final_generation_context",
        selected=tuple(
            RecordedPassage(chunk_id=UUID(int=i), source=source, page=p, text=text)
            for i, p in enumerate(pages, 1)
        ),
        candidate_evidence_ranks={"capacity": {"rrf": (12,)}},
    )


def test_diagnostics_have_six_disjoint_groups_of_five() -> None:
    assert all(len(group.split()) == 5 for group in GROUPS.values())
    assert len({key for group in GROUPS.values() for key in group.split()}) == 30


def test_two_anchors_one_miss_and_no_credit_for_page_alone() -> None:
    result = score(CASE, selection(1, 2, 3), 5)
    assert not result.found
    assert result.previous == result.following == result.adjacent_misses == {"capacity"}
    assert result.fused == {"capacity"}
    assert not result.preflight


def test_alternative_and_repeated_marker_only_count_once() -> None:
    result = score(CASE, selection(3, 4, 4, source="letter", text="Expansion"), 5)
    assert result.found == result.targets == {"capacity"}
    assert not result.adjacent_misses


def test_no_cross_source_or_unpaged_neighbors() -> None:
    assert not score(CASE, selection(3, source="unrelated"), 5).adjacent_misses
    assert not score(CASE, selection(None), 5).adjacent_misses


def test_negative_controls_with_partial_evidence_are_unscored() -> None:
    negative = CASE.model_copy(update={"kind": "abstention", "id": "U01"})
    row = selection(2, text="new capacity").model_copy(update={"case": "U01"})
    result = score(negative, row, 5)
    assert not result.targets and not result.found and not result.fused


def test_reject_oversized_or_intermediate_or_unmeasured_context() -> None:
    assert score(CASE, selection(1, text="x" * 24_000), 5).characters == 24_000
    for row in (
        selection(1, text="x" * 24_001),
        selection(1).model_copy(update={"stage": "selection_before_generation_preflight"}),
        selection(1).model_copy(update={"candidate_evidence_ranks": None}),
    ):
        with pytest.raises(ValueError):
            score(CASE, row, 5)


def test_page_cohort_uses_first_hit_and_rejects_unstable_alternatives() -> None:
    row = selection(1, 2, 2, text="new capacity")
    result = score(CASE, row, 5)
    assert result.page_anchored and result.final_ranks == (2,) and result.rrf_ranks == (12,)
    for alternative in (
        EvidencePassage(source="letter", pages=(None,), markers=("expansion",)),
        EvidencePassage(source="letter", chunk_id=UUID(int=42)),
    ):
        target = CASE.context_targets[0].model_copy(update={"alternatives": (alternative,)})
        case = CASE.model_copy(update={"context_targets": (target,)})
        assert not score(case, row, 5).page_anchored


def test_rank_summary_counts_all_targets_but_only_first_hit_for_mrr() -> None:
    assert rank_summary([(5, 2), (6,), (None, 4)], 5) == (
        "@5 recall=3/5 (60.00%) complete=1/3 MRR=0.2500"
    )
    with pytest.raises(ValueError):
        rank_summary([], 5)
