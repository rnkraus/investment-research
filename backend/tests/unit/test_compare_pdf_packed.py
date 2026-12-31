"""Offline gate for the paired A.13 run."""

from unittest.mock import MagicMock

import pytest

from scripts import pdf_answer_probe as ranking
from scripts import pdf_packed_probe as packed
from scripts import pdf_product_probe as product
from tests.unit.test_compare_pdf_answers import pointwise_trial


@pytest.mark.parametrize("first,second,expected", [(0, 1, [1]), (0, 0, []), (2, 3, [1, 0])])
def test_one_point_cutoff_preserves_empty_selection(
    monkeypatch: pytest.MonkeyPatch, first: int, second: int, expected: list[int]
) -> None:
    app, runner = pointwise_trial(monkeypatch)
    grades = MagicMock()
    grades.model_dump.return_value = {"id_0": first, "id_1": second}
    parse = app.luna_answer_generator_provider.client.with_options.return_value.responses.parse
    parse.return_value = MagicMock(
        status="completed",
        model=product.MODEL,
        output_parsed=grades,
        usage=MagicMock(input_tokens=20, output_tokens=2),
    )
    runner.preflight(False)
    positions, scores, _ = runner.rank_positions(runner.trial.arms[0], minimum_score=1)
    assert positions == expected and scores == [first, second]
    assert parse.call_count == 1


def test_packed_hit_rejects_changes_to_member_boundaries(monkeypatch: pytest.MonkeyPatch) -> None:
    _, runner = pointwise_trial(monkeypatch)
    passage = runner.trial.arms[0].pool[0]
    assert len(packed.hit(passage, 1).blocks) == 2
    for changes in ({"separators": " "}, {"page": None}):
        with pytest.raises(ValueError, match="invalid passage"):
            packed.hit(passage.model_copy(update=changes), 1)


def test_paired_check_has_no_charges_and_live_cutoff_excludes_empty_pools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, runner = pointwise_trial(monkeypatch)
    emitted: list[dict[str, object]] = []
    monkeypatch.setattr(product, "QUESTIONS", ranking.QUESTIONS)
    monkeypatch.setattr(product, "emit", emitted.append)
    monkeypatch.setattr(packed.PackedReplay, "service", MagicMock())
    prepare = MagicMock()
    monkeypatch.setattr(packed.PackedReplay, "prepare", prepare)
    packed.run(app, runner.trial, False)
    assert prepare.call_count == 24
    app.provider_operation_executor.execute.assert_not_called()
    app.session_factory.begin.return_value.__enter__.return_value.add.assert_not_called()
    assert len(emitted) == 1 and emitted[0]["status"] == "ready"
    grades = MagicMock()
    grades.model_dump.return_value = {"id_0": 0, "id_1": 0}
    parse = app.luna_answer_generator_provider.client.with_options.return_value.responses.parse
    parse.return_value = MagicMock(
        status="completed",
        model=product.MODEL,
        output_parsed=grades,
        usage=MagicMock(input_tokens=20, output_tokens=2),
    )
    packed.run(app, runner.trial, True)
    assert prepare.call_count == 48
    assert sum(r["status"] == "abstention" for r in emitted) == 24
    assert emitted[-1]["calls"] == 24 and emitted[-1]["booked_micro_usd"] == 72


def test_exact_quote_across_two_blocks_is_still_invalid() -> None:
    from uuid import uuid4

    from scripts.compare_pdf_packed import audit_answer
    from tests.unit.test_compare_pdf_chunking import question

    key = str(uuid4())
    target = question("500", "MW")
    ref = dict(retrieval_candidate_id=key, start_character=4, end_character=6, exact_text="MW")
    row = dict(
        used=1,
        accepted=["Capacity rose."],
        context=dict(
            question="Capacity", sources=[dict(units=[dict(before="500\n", text="MW")], after="")]
        ),
        locators=[dict(candidate=key, block="a", page=1, version=str(target.aliases["report"]))],
        members={"a": [dict(block="a", offset=0, length=3), dict(block="b", offset=4, length=2)]},
        proposal=dict(
            coverage_status="COMPLETE",
            rendered_text="Capacity rose.",
            statements=[dict(text="Capacity rose.", evidence=[ref])],
        ),
    )
    assert audit_answer(row, target) == (1, 0)
    ref.update(start_character=0, exact_text="500\nMW")
    with pytest.raises(ValueError, match="crosses members"):
        audit_answer(row, target)


def test_recheck_reuses_only_frozen_qualified_positions(monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    from hashlib import sha256

    from scripts import compare_pdf_recheck as recheck

    _, runner = pointwise_trial(monkeypatch)
    monkeypatch.setattr(product, "QUESTIONS", ranking.QUESTIONS)
    ranks = [
        dict(key=arm.key, layout=label, grades=[2, 1], kept=[1] if label == "baseline" else [0])
        for arm, label in packed.ordered(runner.trial)
    ]
    with pytest.raises(ValueError, match="changed rankings"):
        recheck.selections(runner.trial, ranks)
    monkeypatch.setattr(
        recheck, "RANK_DIGEST", sha256(json.dumps(ranks, sort_keys=True).encode()).hexdigest()
    )
    trial = recheck.selections(runner.trial, ranks)
    trial.verify(runner.context)
    assert trial.version != packed.VERSION
    assert [len(c.hits[0].blocks) for c in trial.cases[:4]] == [1, 2, 2, 1]
    trial.cases[0].hits[0].grade = 0
    with pytest.raises(ValueError, match="below minimum score"):
        trial.verify(runner.context)
    trial.cases[0].hits[0].grade = 1
    trial.cases[0].hits = trial.cases[1].hits
    with pytest.raises(ValueError, match="unexpected replay layout"):
        trial.verify(runner.context)


@pytest.mark.parametrize("changed", ["generation", "validation"])
def test_recheck_rejects_profile_drift(changed: str) -> None:
    from scripts import compare_pdf_recheck as recheck

    header = dict(
        status="ready",
        version="pdf-only-product-a134-min1-v1",
        generation=recheck.GENERATION,
        validation=recheck.VALIDATION,
        minimum_score=1,
        contexts=0,
        limit=product.LIMIT,
    )
    end = dict(status="complete", live=True, calls=0, booked_micro_usd=0)
    with pytest.raises(ValueError, match="unpaired"):
        recheck.summary([header, end])
    header[changed] = {}
    with pytest.raises(ValueError, match="invalid trial"):
        recheck.summary([header, end])


def test_paired_metrics_keep_losses_and_compare_costs_on_the_same_questions() -> None:
    import json
    from typing import Any

    from scripts.compare_pdf_recheck import paired_outcomes

    def row(key: str, layout: str, ms: int, cost: int, *, accepted: bool = True) -> dict[str, Any]:
        return dict(
            key=key,
            layout=layout,
            elapsed_ms=ms,
            cost_micro_usd=cost,
            used=int(cost > 0),
            accepted=["private"] if accepted else [],
            proposal=dict(statements=["private"] if cost else []),
        )

    rows = [
        row("A", "baseline", 300, 10),
        row("B", "preview", 90, 8, accepted=False),
        row("C", "preview", 110, 12),
        row("B", "baseline", 100, 15),
        row("C", "baseline", 200, 25, accepted=False),
        row("A", "preview", 1, 0, accepted=False),
    ]
    result = paired_outcomes(rows)
    assert result["lost"] == {"A": "empty_context", "B": "validation_rejected"}
    assert result["gained"] == ["C"]
    assert result["both_with_context"] == 2
    assert result["baseline"] == dict(median_ms=150, booked_micro_usd=40)
    assert result["preview"] == dict(median_ms=100, booked_micro_usd=20)
    assert "private" not in json.dumps(result)
    with pytest.raises(ValueError, match="unpaired"):
        paired_outcomes(rows[:-1])
    with pytest.raises(ValueError, match="unpaired"):
        paired_outcomes([*rows, rows[0]])

    empty = [row("D", side, 1, 0, accepted=False) for side in ("preview", "baseline")]
    assert paired_outcomes(empty)["baseline"]["median_ms"] is None
    with pytest.raises(ValueError, match="answer without context"):
        paired_outcomes([empty[0], row("D", "baseline", 0, 0)])
    with pytest.raises(ValueError, match="invalid paired measurement"):
        paired_outcomes([empty[0], row("D", "baseline", 1, -1, accepted=False)])


def test_rollout_rejects_unapproved_pools_before_provider_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, runner = pointwise_trial(monkeypatch)
    with pytest.raises(ValueError, match="unapproved candidate pools"):
        packed.run(app, runner.trial, True, rollout=True)
    app.provider_operation_executor.execute.assert_not_called()


@pytest.mark.parametrize(
    "coverage,assessment",
    [("COMPLETE", "partial"), ("PARTIAL", "none"), ("COMPLETE", "bad"), ("PARTIAL", None)],
)
def test_rollout_cannot_overstate_fulfillment(coverage: str, assessment: str | None) -> None:
    from scripts.compare_pdf_rollout import check_coverage

    with pytest.raises(ValueError):
        check_coverage(
            dict(
                accepted=["One fact."],
                support={"0": {"supported": True}},
                coverage=coverage,
                fulfillment=dict(status=assessment, reason="One fact.") if assessment else None,
            )
        )


def test_rollout_tracks_lost_complete_answer_even_with_accepted_claims(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typing import Any

    from investment_research.modules.evidence.contracts import FULFILLMENT_VALIDATION
    from scripts import compare_pdf_packed, compare_pdf_recheck
    from scripts import compare_pdf_rollout as rollout

    monkeypatch.setattr(compare_pdf_packed, "overview", lambda *args, **kwargs: {})
    rows: list[dict[str, Any]] = [
        dict(
            status="ready",
            generation=compare_pdf_recheck.GENERATION,
            validation=dict(validation_config_version=FULFILLMENT_VALIDATION),
        )
    ]
    for label, status in (("baseline", "complete"), ("preview", "partial")):
        rows.append(dict(status="ranking", layout=label, key="q", elapsed_ms=21))
        rows.append(
            dict(
                status="case",
                result=dict(
                    key="q",
                    layout=label,
                    used=1,
                    elapsed_ms=15,
                    cost_micro_usd=1,
                    accepted=["Fact."],
                    support={"0": {"supported": True}},
                    coverage=status.upper(),
                    fulfillment=dict(status=status, reason="Checked."),
                ),
            )
        )
    result = rollout.summary(rows)
    assert result["lost_complete"] == ["q"]
    assert result["gained_complete"] == []
    assert result["preview_median_rank_and_answer_ms"] == 36
