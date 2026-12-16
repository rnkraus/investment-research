"""Integrity checks only. Keep the held-out comparison out of normal CI."""

import ast
import asyncio
from collections import Counter
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from scripts import follow_up_benchmark as bench
from scripts import follow_up_holdout as holdout
from scripts import follow_up_live as live
from tests.unit.test_follow_up_variants import context


def test_holdout_is_frozen_disjoint_and_balanced() -> None:
    data = holdout.dataset()
    assert data.version != bench.DATASET_VERSION
    assert len(data.cases) == data.turn_count == 50
    assert all(len(case.turns) == 1 for case in data.cases)
    assert {case.category for case in data.cases} == set(bench.CATEGORIES)
    questions = {bench._normalize(case.turns[0].question) for case in data.cases}
    assert len(questions) == 50
    known = {
        bench._normalize(turn.question)
        for case in bench.load_dataset().cases
        for turn in case.history
        if turn.question
    }
    known.update(bench._normalize(t.question) for c in bench.load_dataset().cases for t in c.turns)
    for path in Path(__file__).parent.glob("test_*follow_up*.py"):
        known.update(
            bench._normalize(node.value)
            for node in ast.walk(ast.parse(path.read_text()))
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        )
    assert questions.isdisjoint(known)
    assert Counter(c.turns[0].expected.decision.value for c in data.cases) == {
        "RESOLVED": 24,
        "STANDALONE": 14,
        "CLARIFICATION_REQUIRED": 12,
    }


def test_holdout_references_score_without_executing_a_variant() -> None:
    for case in holdout.dataset().cases:
        turn = case.turns[0]
        expected = turn.expected
        if not expected.proceeds:
            continue
        assert expected.scope is not None
        previous = case.history[-1]
        score = bench.score_turn(
            expected,
            bench.VariantResult(expected.decision, expected.intent, expected.scope.to_scope()),
            question=turn.question,
            referent_text=None if turn.reset else previous.search_question or previous.question,
            previous_scope=None,
        )
        assert score.correct_intent and score.exact_intent, case.id


def test_dry_route_has_no_live_client_or_ledger(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client = AsyncMock()
    monkeypatch.setattr(live, "AsyncOpenAI", client)
    monkeypatch.setattr(live, "ROOT", tmp_path)
    result = asyncio.run(
        holdout.dry_route(
            context("How did Halden describe solar costs in 2024?", "How did those change in 2025?")
        )
    )
    assert result.mock_calls == 1 and not result.provider_calls and result.usage is None
    client.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_holdout_paid_path_cap_and_replay_with_mock(tmp_path: Path) -> None:
    import json
    import sqlite3
    from contextlib import closing
    from dataclasses import replace

    data = holdout.dataset()
    assert live.output_root(data.sha256) != live.ROOT
    assert live.HOLDOUT_LIMITS == {"D-prime": 12}
    assert live.RESERVE * 12 == 5472 < live.BUDGET
    adapter = AsyncMock(
        return_value=(
            live.Proposal(decision="clarify", question=None),
            bench.Usage(400, 60, 70, True),
        )
    )
    for _ in range(2):
        with closing(sqlite3.connect(tmp_path / "ledger.sqlite3")) as db:
            trial = live.Trial(db, adapter, data.sha256)
            directory = asyncio.run(live.run(data, trial, tmp_path))
            attempts = [
                json.loads(line) for line in (directory / "attempts.jsonl").read_text().splitlines()
            ]
            assert len(attempts) == 12 and {a["variant"] for a in attempts} == {"D-prime"}
            assert adapter.await_count == 12
            extra = replace(
                context(
                    "What did Osric report about freight costs in 2024?", "Why did they decline?"
                ),
                case_id="extra",
            )
            with pytest.raises(RuntimeError, match="cap"):
                asyncio.run(trial.resolve("D-prime", extra))
            with pytest.raises(ValueError, match="variant"):
                asyncio.run(trial.resolve("D", extra))
            with pytest.raises(ValueError, match="mismatch"):
                asyncio.run(live.run(live.reviewed_dataset(), trial, tmp_path))
            assert adapter.await_count == 12


def test_holdout_compose_preserves_explicit_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    from unittest.mock import Mock

    command = Mock()
    monkeypatch.setattr("scripts.follow_up_live.subprocess.run", command)
    monkeypatch.setattr(sys, "argv", ["follow_up_live", "--holdout"])
    live.main()
    command.assert_not_called()
    monkeypatch.setattr(
        sys, "argv", ["follow_up_live", "--holdout", "--execute", "--confirm-public-synthetic"]
    )
    live.main()
    command.assert_called_once()
    assert command.call_args.args[0][-4:] == [
        "scripts.follow_up_live",
        "--holdout",
        "--execute",
        "--confirm-public-synthetic",
    ]
