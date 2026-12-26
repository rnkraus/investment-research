"""Offline checks for the bounded A.13.7 grade-only experiment."""

import json
from hashlib import sha256
from unittest.mock import MagicMock
from uuid import UUID

import pytest

from scripts import compare_pdf_stability as runner
from scripts import pdf_answer_probe as ranking
from scripts import pdf_diagnostics as audit
from scripts import pdf_product_probe as product
from scripts import pdf_stability_probe as probe
from scripts.compare_pdf_chunking import candidates
from tests.unit.test_compare_pdf_answers import pointwise_trial
from tests.unit.test_compare_pdf_chunking import report
from tests.unit.test_diagnose_pdf_losses import binding


def synthetic(monkeypatch: pytest.MonkeyPatch) -> tuple[MagicMock, bytes, list[audit.Row]]:
    app, _ = pointwise_trial(monkeypatch)
    chunk = next(iter(candidates(report(), False)))
    sources = [
        chunk.source.model_copy(
            update={"text": f"source {i}", "structure_block_id": UUID(int=i + 1)}
        )
        for i in range(38)
    ]
    hits = [binding(chunk).model_copy(update={"blocks": [s.structure_block_id]}) for s in sources]
    raw = probe.POOLS.dump_json(
        {name: probe.Pool(question="Synthetic?", hits=hits) for name in probe.ARMS}
    )
    monkeypatch.setattr(
        probe, "FROZEN", sha256(json.dumps(json.loads(raw), sort_keys=True).encode()).hexdigest()
    )
    monkeypatch.setattr(product, "sources_for_hits", lambda *_: sources)
    rows: list[audit.Row] = []
    monkeypatch.setattr(product, "emit", rows.append)

    def respond(**kwargs: str) -> MagicMock:
        passages = json.loads(kwargs["input"])["passages"]
        parsed = MagicMock()
        parsed.model_dump.return_value = {
            f"id_{i}": (3 if p["text"] == "source 0" else int(p["text"].split()[1]) % 3)
            for i, p in enumerate(passages)
        }
        return MagicMock(
            status="completed",
            model=ranking.MODEL,
            output_parsed=parsed,
            usage=MagicMock(input_tokens=20, output_tokens=2),
        )

    client = app.luna_answer_generator_provider.client
    client.with_options.return_value.responses.parse.side_effect = respond
    return app, raw, rows


def test_repeated_payloads_permutations_and_private_report(monkeypatch: pytest.MonkeyPatch) -> None:
    app, raw, rows = synthetic(monkeypatch)
    probe.run(app, raw)
    client = app.luna_answer_generator_provider.client
    client.with_options.assert_called_once_with(max_retries=0)
    calls = client.with_options.return_value.responses.parse.call_args_list
    assert len(calls) == 60
    assert all(c.kwargs["store"] is False and c.kwargs["truncation"] == "disabled" for c in calls)
    orders = [
        [int(p["text"].split()[1]) for p in json.loads(c.kwargs["input"])["passages"]]
        for c in calls
    ]
    assert orders.count(list(range(20))) == 20
    assert orders.count([0, *range(19, 0, -1)]) == 10
    assert orders.count([*range(1, 20), 0]) == 10
    assert orders.count(list(range(20, 38))) == 20
    assert "Synthetic?" not in json.dumps(rows) and "source 0" not in json.dumps(rows)
    summary = runner.summary(rows, raw)
    assert summary["calls"] == 60 and summary["booked_micro_usd"] == 180
    assert summary["shared"]["1A57"] == dict(identical=38, majority_disagrees=0, always_opposite=0)
    assert summary["reordered"]["1A57-preview-last"] == dict(
        identical=20, majority_disagrees=0, always_opposite=0
    )
    assert summary["page_19_2A70"] == {"2A70-baseline": [], "2A70-preview": []}
    assert all(seq == [3] * 5 for seq in summary["target_1A57"].values())
    grades = runner.collect(rows, probe.verify(raw))
    for arm in probe.ARMS[:2]:
        expected = [scores[:20] for scores in grades[arm]]
        assert grades[arm + "-last"] == grades[arm + "-reverse"] == expected
    with pytest.raises(ValueError):
        runner.summary(rows[:-1], raw)
    rows[1]["scores"][2] = True
    with pytest.raises(ValueError, match="invalid grades"):
        runner.summary(rows, raw)


def test_repeat_stats_distinguish_eligibility_from_grade_changes() -> None:
    assert runner.repeat_stats([[0, 1, 3], [1, 2, 3], [3, 2, 3]]) == dict(
        passages=3, score_varied=2, crossed_cutoff=1
    )
    assert runner.compare_cutoffs([(0, 5), (3, 2), (3, 4), (0, 1)]) == dict(
        identical=4, majority_disagrees=2, always_opposite=1
    )


@pytest.mark.parametrize("reason", ["unapproved input", "limits", "budget", "duplicate"])
def test_guard_before_first_call(monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    app, raw, rows = synthetic(monkeypatch)
    if reason == "limits":
        app.provider_operation_executor.reservation_service.reranking_usage.return_value = (41, 100)
    elif reason == "budget":
        app.settings.provider_monthly_budget_micro_usd = 1
    elif reason == "duplicate":
        app.session_factory.begin.return_value.__enter__.return_value.scalar.return_value = True
    else:
        raw = raw.replace(b"Synthetic?", b"Other?")
    with pytest.raises(ValueError, match=reason):
        probe.run(app, raw)
    assert not rows
    app.provider_operation_executor.execute.assert_not_called()


def test_no_retry_after_failed_grade(monkeypatch: pytest.MonkeyPatch) -> None:
    app, raw, rows = synthetic(monkeypatch)
    parse = app.luna_answer_generator_provider.client.with_options.return_value.responses.parse
    parse.side_effect = [MagicMock(status="incomplete")]
    with pytest.raises(ValueError, match="incomplete"):
        probe.run(app, raw)
    assert parse.call_count == 1 and [r["status"] for r in rows] == ["ready"]
