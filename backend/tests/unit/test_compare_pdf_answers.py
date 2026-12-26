"""One-shot A.9 controls. All data, provider calls and cost persistence are synthetic."""

import json
import sys
from hashlib import sha256
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from scripts import compare_pdf_answers as runner
from scripts import compare_pdf_dense as dense
from scripts import pdf_answer_probe as probe
from scripts import pdf_hybrid_replay as replay
from scripts.compare_pdf_chunking import candidates
from scripts.compare_pdf_hybrid import verified_sizes
from scripts.pdf_comparison_corpus import SCOPE
from tests.unit.test_compare_pdf_chunking import report


def sample() -> probe.Arm:
    chunks = list(candidates(report(), True))
    case = replay.CaseRanks(
        key="1A57", numeric=[True], bm25=[1], postgres=[0], dense=[0, 1], matches=[[0]]
    )
    layout = replay.Layout.model_construct(
        chunker="test", cases=[case], sizes=dict(enumerate(verified_sizes(chunks)))
    )
    return runner.arm(layout, chunks, case.key, "Which capacity?")


def test_second_member_preserves_exact_source_and_blind_prompt() -> None:
    arm = sample()
    blocks = {(b.id, b.document_version_id, b.processing_run_id): b.text for b in report().blocks}
    sources = probe.slices(arm, blocks)
    assert sources[1] == "Capacity reached 500 MW."
    assert arm.refs[1].start == 0
    assert "500 MW" not in arm.model_dump_json()
    body = probe.prompt(arm, sources)
    assert arm.key not in body and "preview" not in body and str(SCOPE) not in body
    answer = probe.Answer(claims=[probe.Claim(statement="500 MW", citations=[2])])
    assert json.loads(probe.support_input(answer, sources))[0]["evidence"] == [sources[1]]
    key = next(iter(blocks))
    with pytest.raises(ValueError):
        probe.slices(arm, blocks | {key: "Changed"})
    with pytest.raises(KeyError):
        probe.slices(arm, {})


@pytest.mark.parametrize("ids", [[1, 1], [0], [-1], [2]])
def test_invalid_citations_never_reach_support(ids: list[int]) -> None:
    with pytest.raises(ValueError):
        probe.support_input(
            probe.Answer(claims=[probe.Claim(statement="claim", citations=ids)]), ["x"]
        )


def test_incomplete_or_duplicate_verdicts_and_abstention() -> None:
    arm = sample()
    assert probe.score(arm, True, probe.Answer(claims=[]), None, 2).claims == 0
    claim = probe.Claim(statement="500 MW", citations=[1])
    answer = probe.Answer(claims=[claim, claim])
    item = probe.Verdict(claim=1, supported=False, numbers="incorrect")
    for items in [[item], [item, item]]:
        with pytest.raises(ValueError):
            probe.score(arm, False, answer, probe.Review(judgments=items), 3)
    review = probe.Review(
        judgments=[item, probe.Verdict(claim=2, supported=True, numbers="correct")]
    )
    result = probe.score(arm, False, answer, review, 3)
    assert result.unsupported == result.numeric_errors == 1
    assert result.numeric_claims == 2 and "500 MW" not in result.model_dump_json()


def synthetic(monkeypatch: pytest.MonkeyPatch) -> tuple[MagicMock, probe.Experiment]:
    app = MagicMock()
    app.identity_context_provider.resolve.return_value.workspace_id = SCOPE
    app.settings.environment = "development"
    app.settings.runtime_location = "container"
    app.settings.research_profile = "m1-5-citable-units"
    app.settings.provider_monthly_budget_micro_usd = 500000
    app.luna_answer_generator_provider.model = probe.MODEL
    db = app.session_factory.begin.return_value.__enter__.return_value
    db.scalar.return_value = None
    ledger = MagicMock()
    ledger.return_value.summarize_cost.return_value.accounted_cost_micro_usd = 0
    monkeypatch.setattr(probe, "SqlAlchemyProviderOperationRepository", ledger)
    arm = sample()
    monkeypatch.setattr(
        probe, "QUESTIONS", sha256(json.dumps([arm.question] * 12).encode()).hexdigest()
    )
    trial = probe.Trial(
        workspace=SCOPE, arms=[arm.model_copy(update={"key": k}) for k in probe.KEYS * 2]
    )
    monkeypatch.setattr(probe, "passages_for", lambda *_: ["x", "y", "z"])
    return app, probe.Experiment(app, probe.Trial.model_validate_json(trial.model_dump_json()))


def test_free_preflight_budget_and_duplicate_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    app, trial = synthetic(monkeypatch)
    db = app.session_factory.begin.return_value.__enter__.return_value
    check = trial.run(False)
    assert "baseline" not in runner.summary(check)
    assert check.calls == check.booked_micro_usd == 0
    assert check.reserved_ceiling_micro_usd == 468000
    app.settings.provider_monthly_budget_micro_usd = 467999
    with pytest.raises(ValueError, match="budget"):
        trial.run(True)
    app.settings.provider_monthly_budget_micro_usd = 500000
    db.scalar.return_value = uuid4()
    with pytest.raises(ValueError, match="duplicate"):
        trial.run(True)
    db.add.assert_not_called()
    app.provider_operation_executor.execute.assert_not_called()
    with pytest.raises(ValueError):
        probe.encode("📈" * 23000)


def test_only_one_attempt_per_call_and_no_text_in_report(monkeypatch: pytest.MonkeyPatch) -> None:
    app, trial = synthetic(monkeypatch)
    client = app.luna_answer_generator_provider.client
    generator = client.with_options.return_value.responses.parse
    answer = probe.Answer(claims=[probe.Claim(statement="Private synthetic", citations=[1])])
    review = probe.Review(judgments=[probe.Verdict(claim=1, supported=True, numbers="absent")])
    generator.side_effect = [
        MagicMock(
            status="completed",
            model=probe.MODEL,
            output_parsed=value,
            usage=MagicMock(input_tokens=20, output_tokens=2),
        )
        for value in [answer, review] * 24
    ]
    app.provider_operation_executor.execute.side_effect = lambda *args: args[2]()
    result = trial.run(True)
    assert result.calls == generator.call_count == 48
    assert result.booked_micro_usd == 144
    assert len(result.results) == 24
    totals = runner.summary(result)
    for label in ("baseline", "preview"):
        group = totals[label]
        assert isinstance(group, dict)
        assert group["answered"] == group["claims"] == group["citations"] == 12
        assert group["abstentions"] == [] and group["unsupported"] == 0
    with pytest.raises(ValueError, match="incomplete trial"):
        runner.summary(result.model_copy(update={"results": result.results[:-1]}))
    with pytest.raises(ValueError, match="unexpected preflight activity"):
        runner.summary(result.model_copy(update={"live": False}))
    assert "Private synthetic" not in result.model_dump_json()
    assert all(call.kwargs == {"max_retries": 0} for call in client.with_options.call_args_list)
    assert all(
        not call.kwargs["store"] and not call.kwargs["tools"] for call in generator.call_args_list
    )
    with pytest.raises(ValueError, match="cap"):
        trial.call("x", probe.Answer)


def test_preflight_hides_docker_errors_and_never_starts_live(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(sys, "argv", ["check"])
    monkeypatch.setattr(dense, "running_container", MagicMock(side_effect=RuntimeError("private")))
    with pytest.raises(SystemExit) as stopped:
        runner.main()
    assert str(stopped.value) == "A.9 preflight stopped at api_lookup. No provider calls."


def pointwise_trial(monkeypatch: pytest.MonkeyPatch) -> tuple[MagicMock, probe.Experiment]:
    app, previous = synthetic(monkeypatch)
    doc = report()
    chunks = list(candidates(doc, True))
    pool = [runner.passage(c, size) for c, size in zip(chunks, verified_sizes(chunks), strict=True)]
    trial = probe.Trial(
        workspace=SCOPE, arms=[a.model_copy(update={"pool": pool}) for a in previous.trial.arms]
    )
    blocks = {(b.id, b.document_version_id, b.processing_run_id): b.text for b in doc.blocks}
    monkeypatch.setattr(probe, "read_blocks", lambda *_: blocks)
    app.settings.provider_monthly_budget_micro_usd = probe.POINTWISE_CAP
    app.provider_operation_executor.reservation_service.reranking_usage.return_value = (10, 100)
    app.provider_operation_executor.execute.side_effect = lambda *args: args[2]()
    experiment = probe.Experiment(app, probe.Trial.model_validate_json(trial.model_dump_json()))
    assert experiment.owner != previous.owner
    return app, experiment


def test_pointwise_preflight_uses_quota_budget_and_exact_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, exp = pointwise_trial(monkeypatch)
    report = exp.run(False)
    assert report.planned_groups == 24 and report.calls == 0
    assert probe.ceiling() < report.reserved_ceiling_micro_usd <= probe.POINTWISE_CAP
    assert probe.ceiling() + 96 * probe.grade_bound("a" * 52000) <= probe.POINTWISE_CAP
    app.settings.provider_monthly_budget_micro_usd = report.reserved_ceiling_micro_usd - 1
    with pytest.raises(ValueError, match="budget"):
        exp.run(True)
    app.provider_operation_executor.reservation_service.reranking_usage.return_value = (77, 100)
    with pytest.raises(ValueError, match="quota"):
        exp.run(True)
    exp.trial.arms[-1].pool[1].digest = "0" * 64
    with pytest.raises(ValueError, match="pool drift"):
        exp.run(True)
    app.provider_operation_executor.execute.assert_not_called()
    app.session_factory.begin.return_value.__enter__.return_value.add.assert_not_called()


def test_pointwise_uses_product_grades_and_saves_no_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app, exp = pointwise_trial(monkeypatch)
    parse = app.luna_answer_generator_provider.client.with_options.return_value.responses.parse
    answer = probe.Answer(claims=[probe.Claim(statement="A claim", citations=[1])])
    review = probe.Review(judgments=[probe.Verdict(claim=1, supported=True, numbers="absent")])
    grades = MagicMock()
    grades.model_dump.return_value = {"id_0": 1, "id_1": 3}
    parse.side_effect = [
        MagicMock(
            status="completed",
            model=probe.MODEL,
            output_parsed=value,
            usage=MagicMock(input_tokens=20, output_tokens=2),
        )
        for value in [grades, answer, review] * 24
    ]
    result = exp.run(True)
    assert result.calls == parse.call_count == 72
    assert result.booked_micro_usd == 216 and result.ranking_micro_usd == 72
    assert all(r.grades == [1, 3] and r.kept == [1, 0] for r in result.rankings)
    assert "Grade each passage independently" in parse.call_args_list[0].kwargs["instructions"]
    assert "500 MW" in parse.call_args_list[0].kwargs["input"]
    assert "preview" not in parse.call_args_list[0].kwargs["input"]
    assert runner.summary(result)["pointwise"]
    saved = runner.Recording(source_sha256="b" * 64, version=probe.POINTWISE_VERSION, report=result)
    path = tmp_path / "rankings.json"
    runner.save(path, saved)
    with pytest.raises(FileExistsError):
        runner.save(path, saved)
    assert runner.Recording.model_validate_json(path.read_bytes()) == saved
    assert all(
        s not in path.read_text() for s in ("500 MW", "A claim", "Which capacity?", str(SCOPE))
    )


def test_partial_pointwise_is_never_reported_as_a_reranked_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, exp = pointwise_trial(monkeypatch)
    response = app.luna_answer_generator_provider.client.with_options.return_value.responses.parse
    response.return_value.status = "incomplete"
    with pytest.raises(ValueError, match="incomplete ranking"):
        exp.run(True)
    assert response.call_count == 1 and exp.stage == "reranking"
    assert not exp.rankings


def test_pointwise_offline_retention_counts_and_ties() -> None:
    case = replay.CaseRanks(
        key="1A57",
        bm25=[12],
        postgres=[],
        dense=list(range(10)),
        matches=[[0], [9]],
        numeric=[True, False],
    )
    sizes = {i: replay.Size(characters=100, units=1) for i in range(10)}
    layout = replay.Layout.model_construct(cases=[case], sizes=sizes)
    snapshot = replay.Snapshot.model_construct(baseline=layout, preview=layout)
    row = probe.score(sample(), False, probe.Answer(claims=[]), None, 10)
    r = probe.Ranking(grades=[0] + [1] * 8 + [3], kept=[9, 1, 2, 3, 4, 5, 6, 7], elapsed_ms=1)
    result = probe.Report(
        live=True,
        calls=2,
        reserved_ceiling_micro_usd=500000,
        booked_micro_usd=5,
        results=[row],
        pointwise=True,
        rankings=[r],
        planned_groups=1,
    )
    assert runner.changes(result, snapshot)["baseline"] == dict(
        targets=2,
        before=1,
        after=1,
        gained=["1A57.2"],
        lost=["1A57.1"],
        graded=10,
        median_ranking_ms=1,
    )
    result.rankings[0].kept.reverse()
    with pytest.raises(ValueError, match="selection drift"):
        runner.changes(result, snapshot)


def test_pointwise_lifts_a_late_hit_and_stops_on_second_group_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, exp = pointwise_trial(monkeypatch)
    arm = exp.trial.arms[0]
    first = arm.pool[1]
    blocks: probe.Blocks = {}
    arm.pool = []
    for i in range(22):
        body = f"Passage {i}."
        anchor = first.refs[0].model_copy(
            update={
                "block": uuid4(),
                "start": 0,
                "end": len(body),
                "sha256": sha256(body.encode()).hexdigest(),
            }
        )
        blocks[anchor.block, anchor.version, anchor.run] = body
        arm.pool.append(first.model_copy(update={"refs": [anchor], "digest": anchor.sha256}))
    monkeypatch.setattr(probe, "read_blocks", lambda *_: blocks)
    parse = app.luna_answer_generator_provider.client.with_options.return_value.responses.parse

    def response(scores: list[int]) -> MagicMock:
        result = MagicMock(status="completed", usage=MagicMock(input_tokens=20, output_tokens=2))
        result.output_parsed.model_dump.return_value = {f"id_{i}": s for i, s in enumerate(scores)}
        return result

    parse.side_effect = [
        response([1] * 20),
        response([3, 1]),
        response([1] * 20),
        MagicMock(status="incomplete"),
    ]
    exp.planned_groups = 4
    selected = exp.rerank(arm)
    assert exp.rankings[0].kept == [20, 0, 1, 2, 3, 4, 5, 6]
    assert selected.refs[0].block == arm.pool[20].refs[0].block
    assert [r.chunk for r in selected.refs] == list(range(1, 9))
    with pytest.raises(ValueError, match="incomplete ranking"):
        exp.rerank(arm)
    assert len(exp.rankings) == 1 and parse.call_count == 4


def test_pointwise_keeps_whole_chunks_at_citation_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    _, exp = pointwise_trial(monkeypatch)
    arm = exp.trial.arms[0]
    arm.pool[1].refs *= 255
    selected, kept = probe.selected_arm(arm, [1, 0])
    assert kept == [1] and len(selected.refs) == 255
