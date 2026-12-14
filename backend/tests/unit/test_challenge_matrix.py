"""Verify the challenge matrix without connecting to the archive."""

from scripts.challenge_matrix import plans
from scripts.run_portfolio_evaluation import failure_types, preview


def test_diagnostics_exclude_provider_messages_and_bound_cycles() -> None:
    outer = RuntimeError("outer details")
    inner = TimeoutError("inner details")
    outer.__cause__ = inner
    assert failure_types(outer) == ["RuntimeError", "TimeoutError"]
    inner.__cause__ = outer
    assert len(failure_types(outer)) == 6


def test_challenge_matrix_is_bounded_and_retrieval_only() -> None:
    batch = plans()
    assert len(batch) == 6
    assert len(batch[0].cases) == 50
    assert len({case.question for case in batch[0].cases}) == 50
    for plan in batch:
        assert plan.cases == batch[0].cases
        assert plan.profile.mode == "retrieval_live"
        assert plan.profile.scope == "whole_archive"
        assert preview(plan)["generates_answers"] is False
        assert preview(plan)["new_research_requests"] == 50
        assert plan.rag.context.chunk_limit == 8
        assert plan.rag.context.character_limit == 24_000
    assert [
        (
            p.profile.retrieval.lexical_strategy,
            p.profile.retrieval.effective_query_decomposition_mode.value,
            p.profile.reranking.strategy,
        )
        for p in batch
    ] == [
        ("weighted_or", "off", "none"),
        ("websearch", "off", "none"),
        ("weighted_or", "always", "none"),
        ("weighted_or", "auto", "none"),
        ("weighted_or", "off", "luna"),
        ("weighted_or", "always", "luna"),
    ]


def test_pointwise_runs_alone_on_same_cases() -> None:
    (plan,) = plans(pointwise=True)
    assert plan.profile.name == "pointwise"
    assert plan.cases == plans()[0].cases
    assert plan.profile.reranking.strategy == "luna"
    assert plan.profile.budget.max_provider_calls == 300
    assert not preview(plan)["generates_answers"]
