"""Offline behavior of the product diagnostics. No external model or archive."""

import json
from hashlib import sha256
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from investment_research.modules.operations.application import (
    ProviderCostPolicy,
    ProviderOperationAttempt,
)
from investment_research.modules.operations.domain import ProviderOperationKind, ProviderUsage
from scripts import compare_pdf_product as host
from scripts import pdf_product_probe as probe
from tests.unit import test_validated_answer_generation as fixture


def test_minimum_one_filters_pool_positions_without_refill() -> None:
    grades = [0, 3, 1, 2, 0, 1]
    kept = [1, 3, 2, 0, 4]
    assert host.selected_positions(kept, grades, 0) == kept
    assert host.selected_positions(kept, grades, 1) == [1, 3, 2]
    assert host.selected_positions([4, 0], grades, 1) == []


def test_score_one_is_an_independent_trial_and_rejects_zero_grade() -> None:
    app = MagicMock()
    ctx = fixture.make_context()
    app.identity_context_provider.resolve.return_value = ctx
    hit = probe.Hit(
        document=uuid4(),
        version=uuid4(),
        run=uuid4(),
        blocks=[uuid4()],
        page=1,
        digest="a" * 64,
        separators="",
        grade=0,
    )
    case = probe.Case(key="1A57", layout="baseline", question="Question", hits=[hit])
    original = probe.Trial(workspace=ctx.workspace_id, cases=[case] * 24)
    filtered = probe.Trial(workspace=ctx.workspace_id, cases=original.cases, minimum_score=1)
    assert original.version == "pdf-pointwise-product-a97-v1"
    assert probe.Replay(app, original).owner != probe.Replay(app, filtered).owner
    assert host.REPORT.parent != host.SCORE_ONE_REPORT.parent
    with pytest.raises(ValueError, match="below minimum score"):
        filtered.verify(ctx)


def test_product_budget_blocks_retries_other_models_and_overspend() -> None:
    owner = uuid4()
    budget = probe.Budget(owner)
    attempt = ProviderOperationAttempt(
        correlation_id=owner,
        research_request_id=owner,
        processing_run_id=None,
        operation=ProviderOperationKind.ANSWER_GENERATION,
        provider="openai",
        model="gpt-6-luna",
        configuration_version="test",
        maximum_usage=ProviderUsage(input_units=1000, output_units=100),
        cost_policy=ProviderCostPolicy(100000, 500000),
    )
    from dataclasses import replace

    for invalid in [
        replace(attempt, model="other"),
        replace(attempt, research_request_id=uuid4()),
        replace(attempt, operation=ProviderOperationKind.RERANKING),
    ]:
        with pytest.raises(ValueError):
            budget.admit(invalid)
    budget.limit = 149
    with pytest.raises(ValueError):
        budget.admit(attempt)
    budget.limit = probe.LIMIT
    budget.admit(attempt)
    with pytest.raises(ValueError):
        budget.admit(attempt)
    budget.finish(attempt, MagicMock(actual_cost_micro_usd=100))
    assert budget.cost == 100
    with pytest.raises(ValueError):
        budget.admit(attempt)
    support = replace(attempt, operation=ProviderOperationKind.STATEMENT_SUPPORT)
    budget.admit(support)
    budget.finish(support, MagicMock(actual_cost_micro_usd=100))
    with pytest.raises(ValueError):
        budget.admit(support)
    budget.next = attempt.operation
    budget.cost = probe.LIMIT - 149
    with pytest.raises(ValueError):
        budget.admit(attempt)
    budget.cost = 0
    budget.calls = 48
    with pytest.raises(ValueError):
        budget.admit(attempt)


@pytest.mark.parametrize("valid", [True, False])
def test_product_validates_exact_quotations_before_reporting(valid: bool) -> None:
    unit = fixture.RecordingAnswerValidationUnitOfWork()
    unit.evidence_mock.get_or_add_span.side_effect = lambda _, span: span
    proposed = fixture.make_answer_proposal(
        exact_text=fixture.EVIDENCE_TEXT if valid else "invented"
    )
    svc, _ = fixture.make_service(unit, proposed)
    replay = probe.Replay(MagicMock(), MagicMock())
    replay.ctx = fixture.make_context()
    replay.owner = fixture.REQUEST_ID
    result = fixture.make_retrieval_result()
    replay.current = result.model_copy(
        update={"request": result.request.model_copy(update={"incognito": True})}
    )
    data = svc.prepare_generation_input(replay.ctx, replay.current)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(replay, "prepare", MagicMock(return_value=(data, "{}", 1)))
        with pytest.raises(ValueError, match="changed context"):
            replay.evaluate(svc, MagicMock(), "mismatch")
        output = replay.evaluate(
            svc, MagicMock(key="1A57", layout="preview"), sha256(b"{}").hexdigest()
        )
    assert bool(output["accepted"]) == valid
    assert bool(output["failures"]) != valid
    json.dumps(output)


def test_temporary_reads_rollback_even_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    app = MagicMock()
    session = app.session_factory.return_value.__enter__.return_value
    replay = probe.Replay(app, MagicMock())
    replay.current = fixture.make_retrieval_result()
    replay.ctx = fixture.make_context()
    monkeypatch.setattr(probe, "SqlAlchemyRetrievalRepository", MagicMock())
    monkeypatch.setattr(probe, "SqlAlchemyResearchRepository", MagicMock())
    with pytest.raises(ValueError, match="stop"), replay.temporary():
        raise ValueError("stop")
    session.rollback.assert_called_once()
    session.commit.assert_not_called()


def test_product_summary_requires_full_pairs_without_disclosing_text() -> None:
    rows: list[dict[str, object]] = [
        dict(
            key=key,
            layout=layout,
            proposal=dict(statements=["private statement"]),
            support={"0": {"supported": False, "reason": "private explanation"}},
            accepted=[],
            used=1,
            blocks=2,
            elapsed_ms=1,
            cost_micro_usd=4,
        )
        for key in probe.KEYS
        for layout in ("baseline", "preview")
    ]
    report = host.overview(rows)
    assert "private" not in json.dumps(report)
    group = report["baseline"]
    assert isinstance(group, dict)
    assert (
        group["checked"] == 12
        and group["with_validated_claims"] == 0
        and group["booked_micro_usd"] == 48
    )
    with pytest.raises(ValueError, match="unpaired"):
        host.overview([*rows[:-1], rows[0]])
