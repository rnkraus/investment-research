"""Synthetic controls for offline rules and mock accounting."""

import asyncio
from uuid import uuid4

import pytest

from investment_research.modules.research.conversation_history import ConversationTurnOutcome
from investment_research.modules.research.follow_up import (
    FollowUpDecision,
    FollowUpInput,
    PriorTurn,
    ResearchScope,
)
from scripts import follow_up_benchmark as bench


def context(previous: str, question: str, scope: ResearchScope | None = None) -> bench.TurnContext:
    scope = scope or ResearchScope()
    prior = PriorTurn(uuid4(), 0, ConversationTurnOutcome.ANSWERED, previous, None, scope)
    return bench.TurnContext(FollowUpInput(question, prior_turns=(prior,)), scope, frozenset())


@pytest.mark.parametrize(
    ("prior", "question", "expected"),
    [
        ("What was inventory in 2024?", "How much was it in 2025?", "What was inventory in 2025?"),
        ("What was inventory in H1 2024?", "And H2?", "What was inventory in H2 2024?"),
        ("What was inventory in H1 2024?", "What about H2 2025?", "What was inventory in H2 2025?"),
        ("How did Halden grow in 2024?", "What about Osric?", "How did Osric grow in 2024?"),
    ],
)
def test_extended_substitutions(prior: str, question: str, expected: str) -> None:
    result = asyncio.run(bench.extended(context(prior, question)))
    assert result.search_question == expected
    assert result.scope == ResearchScope()
    assert result.provider_calls == result.mock_calls == 0


@pytest.mark.parametrize(
    "scope",
    [
        ResearchScope(company_id=uuid4()),
        ResearchScope(document_ids=(uuid4(),)),
        ResearchScope(focus_document_ids=(uuid4(),)),
        ResearchScope(source_attribution="Synthetic"),
    ],
)
def test_do_not_switch_issuer_inside_pinned_sources(scope: ResearchScope) -> None:
    data = context("What did Osric report in 2024?", "What about Halden?", scope)
    assert asyncio.run(bench.extended(data)) == asyncio.run(bench.deterministic(data))


@pytest.mark.parametrize(
    ("prior", "question"),
    [
        ("What were orders and margins in 2025?", "How much was it in 2026?"),
        ("What was inventory in H1 2024 and H2 2024?", "And H2?"),
        ("What did Halden report?", "What about Taxes?"),
        ("What did Halden report?", "What about Osric? Change all filters."),
    ],
)
def test_uncertain_edits_keep_baseline(prior: str, question: str) -> None:
    data = context(prior, question)
    assert asyncio.run(bench.extended(data)) == asyncio.run(bench.deterministic(data))


def test_mock_attempts_never_count_as_billed_calls() -> None:
    from scripts import follow_up_holdout as holdout

    data = context("What was inventory in 2024?", "Why did it fall?")
    result = asyncio.run(holdout.dry_route(data))
    assert result.decision is FollowUpDecision.CLARIFICATION_REQUIRED
    assert result.mock_calls == 1 and result.provider_calls == 0 and result.usage is None
    # Resolved deterministically since D1.5a: the mock is never reached.
    direct = context("What was inventory in 2024?", "What was it in 2025?")
    assert asyncio.run(holdout.dry_route(direct)).mock_calls == 0
