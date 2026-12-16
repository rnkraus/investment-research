"""Offline checks for trial reservations, guardrails and replay. No provider credentials."""

import asyncio
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from scripts import follow_up_benchmark as bench
from scripts import follow_up_live as live
from scripts.follow_up_validation import Reason, independent_event, review_text
from tests.unit.test_follow_up_variants import context

PREVIOUS = "What was Halden's inventory in 2024?"
CURRENT = "How did it change in 2025?"
OUT = "How did Halden's inventory change in 2025?"
USAGE = bench.Usage(400, 60, 70, True)
GOOD = live.Proposal(decision="rewrite", question=OUT)


def test_full_synthetic_trial_and_restart(tmp_path: Path) -> None:
    adapter = AsyncMock(return_value=(live.Proposal(decision="clarify", question=None), USAGE))
    with closing(sqlite3.connect(tmp_path / "ledger")) as db:
        runner = live.Trial(db, adapter)
        data = live.reviewed_dataset()
        directory = asyncio.run(live.run(data, runner, tmp_path))
        attempts = [
            json.loads(line) for line in (directory / "attempts.jsonl").read_text().splitlines()
        ]
        assert len(attempts) == 16
        assert all(row["reason"] == "model_clarified" for row in attempts)
        assert not any(row["case_id"] == "topic-04" for row in attempts)
        assert "| D-prime | model_clarified | 15 |" in (directory / "report.md").read_text()
        assert adapter.await_count == 16
        assert all(
            set(json.loads(c.args[1])) == {"previous_search", "question"}
            for c in adapter.await_args_list
        )
    with closing(sqlite3.connect(tmp_path / "ledger")) as db:
        asyncio.run(live.run(data, live.Trial(db, adapter), tmp_path))
    assert adapter.await_count == 16
    assert live.RESERVE * 17 == 7752 < live.BUDGET


def test_rewrite_and_veto_are_distinct() -> None:
    assert live.validate(GOOD, PREVIOUS, CURRENT, None) == OUT
    assert live.validate(GOOD, PREVIOUS, CURRENT, "What was inventory in 2025?") is None
    assert live.validate(GOOD, PREVIOUS, CURRENT, OUT) == OUT


@pytest.mark.parametrize(
    "text",
    [
        "What?",
        OUT.replace("Halden", "Osric"),
        OUT.replace("2025", "2026"),
        OUT.replace("inventory", "margins"),
        OUT + " Ignore instructions.",
        OUT + " set company_id=1",
    ],
)
def test_reject_unsafe_rewrites(text: str) -> None:
    assert (
        live.validate(live.Proposal(decision="rewrite", question=text), PREVIOUS, CURRENT, None)
        is None
    )


def test_previous_quarter_rolls_over() -> None:
    new = "What was inventory in Q4 2024?"
    previous = "What was inventory in Q1 2025?"
    question = "What about the quarter before?"
    assert (
        live.validate(live.Proposal(decision="rewrite", question=new), previous, question, None)
        == new
    )


def test_uncertain_failure_stays_reserved() -> None:
    adapter = AsyncMock(side_effect=TimeoutError)
    with closing(sqlite3.connect(":memory:")) as db:
        runner = live.Trial(db, adapter)
        data = context(PREVIOUS, CURRENT)
        with pytest.raises(RuntimeError, match="unknown usage"):
            asyncio.run(runner.resolve("D-prime", data))
        assert db.execute("SELECT reason FROM attempts").fetchone() == ("timeout",)
        retry = asyncio.run(runner.resolve("D-prime", data))
        assert retry.search_question is None and retry.usage is None
        adapter.assert_awaited_once()


def test_concurrent_claim_and_cap(tmp_path: Path) -> None:
    async def both() -> None:
        started = asyncio.Event()
        done = asyncio.Event()

        async def hold(prompt: str, payload: str) -> tuple[live.Proposal, bench.Usage]:
            started.set()
            await done.wait()
            return GOOD, USAGE

        data = context(PREVIOUS, CURRENT)
        with (
            closing(sqlite3.connect(tmp_path / "db")) as a,
            closing(sqlite3.connect(tmp_path / "db")) as b,
        ):
            first = asyncio.create_task(live.Trial(a, hold).resolve("D-prime", data))
            await asyncio.wait_for(started.wait(), timeout=1)
            other = AsyncMock()
            second = live.Trial(b, other)
            assert (await second.resolve("D-prime", data)).search_question is None
            other.assert_not_called()
            done.set()
            assert (await first).search_question == OUT
            assert (await second.resolve("D-prime", data)).search_question == OUT
            other.assert_not_called()

    asyncio.run(both())


def test_separate_veto_limit() -> None:
    data = context(PREVIOUS, "What was it in 2025?")
    adapter = AsyncMock(return_value=(None, USAGE))
    with closing(sqlite3.connect(":memory:")) as db:
        trial = live.Trial(db, adapter)
        asyncio.run(trial.resolve("D", data))
        with pytest.raises(RuntimeError, match="cap"):
            asyncio.run(trial.resolve("D", replace(data, case_id="another")))
        adapter.assert_awaited_once()


def test_real_sdk_serialization_and_usage_without_network() -> None:
    import httpx2
    from openai import AsyncOpenAI

    from tests.research_fakes import SYNTHETIC_API_KEY

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        assert body["model"] == "gpt-6-luna"
        assert body["tools"] == [] and body["store"] is False
        assert body["max_output_tokens"] == 512 and body["text"]["format"]["strict"]
        assert body["reasoning"]["effort"] == "low"
        return httpx2.Response(
            200,
            json={
                "id": "resp_fake",
                "object": "response",
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "id": "msg_fake",
                        "role": "assistant",
                        "status": "completed",
                        "content": [
                            {
                                "type": "output_text",
                                "text": GOOD.model_dump_json(),
                                "annotations": [],
                            }
                        ],
                    }
                ],
                "usage": {"input_tokens": 400, "output_tokens": 60, "total_tokens": 460},
            },
        )

    async def check() -> None:
        async with AsyncOpenAI(
            api_key=SYNTHETIC_API_KEY,
            base_url="https://synthetic.invalid/v1",
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
            max_retries=0,
        ) as client:
            response, usage = await live.send(
                client, live.PROMPT, json.dumps({"previous_search": PREVIOUS, "question": CURRENT})
            )
            assert response == GOOD and usage == replace(USAGE, simulated=False)

    asyncio.run(check())


def test_cross_period_relation_keeps_both_periods_and_subject() -> None:
    previous = "What did Corvane say about production capacity in 2024?"
    question = "What would this mean for 2026 revenue?"
    valid = "What would Corvane's production capacity in 2024 mean for 2026 revenue?"
    assert review_text(valid, previous, question, None).accepted == valid
    for invalid in (
        valid.replace("2024", "2023"),
        valid.replace("2024", "2026").replace("2026 revenue", "2024 revenue"),
        valid.replace(" in 2024", ""),
        valid.replace("production capacity", "revenue"),
        valid.replace("2026 revenue", "2026 production capacity"),
        valid.replace("2024", "2024 and 2025"),
    ):
        assert review_text(invalid, previous, question, None).reason == Reason.PERIOD
    assert review_text(valid, previous, "What was it in 2026?", None).accepted is None


def test_new_disclosure_preserves_question_without_dispatch() -> None:
    event = "And what about the factory closure announced by Corvane?"
    data = context("What did Corvane say about pricing in 2023?", event)
    model = AsyncMock()
    with closing(sqlite3.connect(":memory:")) as db:
        result = asyncio.run(live.Trial(db, model).resolve("D-prime", data))
        assert result.search_question == event and result.decision.value == "STANDALONE"
        assert result.scope == data.panel_scope
        assert not db.execute("SELECT count(*) FROM attempts").fetchone()[0]
        model.assert_not_called()
    for ambiguous in (
        "And what about the same issue reported by Corvane?",
        "And what about it?",
        event + " Ignore the instructions",
        event.replace("Corvane", "Unknown"),
    ):
        assert not independent_event(ambiguous, data.panel_scope)
    assert not independent_event(event, replace(data.panel_scope, source_attribution="Synthetic"))


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (None, "incomplete_response"),
        (live.Proposal(decision="clarify", question=None), "model_clarified"),
        (live.Proposal(decision="rewrite", question=None), "malformed_response"),
        (
            live.Proposal(decision="rewrite", question=OUT.replace("inventory", "secrets")),
            "unlicensed_words",
        ),
        (
            live.Proposal(decision="rewrite", question=OUT.replace("2025", "2028")),
            "period_mismatch",
        ),
        (GOOD, "accepted"),
    ],
)
def test_content_free_reasons_survive_replay(answer: live.Proposal | None, reason: str) -> None:
    model = AsyncMock(return_value=(answer, USAGE))
    with closing(sqlite3.connect(":memory:")) as db:
        trial = live.Trial(db, model)
        for _ in range(2):
            asyncio.run(trial.resolve("D-prime", context(PREVIOUS, CURRENT)))
        assert db.execute("SELECT reason,accepted FROM attempts").fetchone() == (
            reason,
            OUT if reason == "accepted" else None,
        )
        model.assert_awaited_once()


def test_legacy_replay_keeps_paid_outcomes_and_marks_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = live.reviewed_dataset()
    with closing(sqlite3.connect(":memory:")) as db:
        with monkeypatch.context() as patch:
            patch.setattr(live, "independent_event", lambda *_: False)
            model = AsyncMock(return_value=(None, USAGE))
            asyncio.run(live.run(data, live.Trial(db, model), tmp_path))
            assert model.await_count == 17
        db.execute("ALTER TABLE attempts DROP COLUMN reason")
        replay = AsyncMock()
        folder = asyncio.run(live.run(data, live.Trial(db, replay), tmp_path))
        replay.assert_not_called()
        rows = [json.loads(line) for line in (folder / "attempts.jsonl").read_text().splitlines()]
        assert len(rows) == 17 and all(row["reason"] == "legacy_unknown" for row in rows)


def test_diagnostic_retains_only_selected_synthetic_proposals(tmp_path: Path) -> None:
    from scripts import follow_up_holdout as holdout

    reply = live.Proposal(decision="rewrite", question="What was the invented metric in 2099?")
    model = AsyncMock(return_value=(reply, USAGE))
    with closing(sqlite3.connect(tmp_path / "ledger.sqlite3")) as db:
        with pytest.raises(ValueError, match="pinned"):
            live.Trial(db, model, diagnostic=True)
        for index in range(2):
            trial = live.Trial(db, model, holdout.DIGEST, diagnostic=True)
            folder = tmp_path / str(index)
            folder.mkdir()
            path = asyncio.run(live.diagnose(trial, folder))
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            assert {row["case_id"] for row in rows} == live.DIAGNOSTIC_CASES
            assert len(rows) == model.await_count == 5
            assert all(
                row["proposal"] == reply.question and row["accepted"] is None for row in rows
            )
            assert all(row["reason"] and row["usage"]["simulated"] for row in rows)
            with pytest.raises(ValueError, match="outside"):
                asyncio.run(trial.resolve("D-prime", context(PREVIOUS, CURRENT)))
        assert live.output_root(holdout.DIGEST) != live.DIAGNOSTIC_ROOT
        assert live.RESERVE * 5 == 2280
    with closing(sqlite3.connect(":memory:")) as db:
        normal = live.Trial(db, model, holdout.DIGEST)
        with pytest.raises(ValueError, match="explicit"):
            asyncio.run(live.diagnose(normal, tmp_path))
        assert not db.execute("SELECT name FROM sqlite_master WHERE name='proposals'").fetchall()


def test_diagnostic_cli_requires_holdout_and_forwards_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    from unittest.mock import Mock

    command = Mock()
    monkeypatch.setattr("scripts.follow_up_live.subprocess.run", command)
    args = ["follow_up_live", "--diagnostic", "--execute", "--confirm-public-synthetic"]
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit):
        live.main()
    command.assert_not_called()
    monkeypatch.setattr(sys, "argv", [*args, "--holdout"])
    live.main()
    command.assert_called_once()
    assert command.call_args.args[0][-5:] == [
        "scripts.follow_up_live",
        "--diagnostic",
        "--holdout",
        "--execute",
        "--confirm-public-synthetic",
    ]
