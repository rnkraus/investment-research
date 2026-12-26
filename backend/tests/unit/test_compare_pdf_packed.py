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
