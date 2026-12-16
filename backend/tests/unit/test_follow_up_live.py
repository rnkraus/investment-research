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
        assert len((directory / "attempts.jsonl").read_text().splitlines()) == 17
        assert adapter.await_count == 17
        assert all(
            set(json.loads(c.args[1])) == {"previous_search", "question"}
            for c in adapter.await_args_list
        )
    with closing(sqlite3.connect(tmp_path / "ledger")) as db:
        asyncio.run(live.run(data, live.Trial(db, adapter), tmp_path))
    assert adapter.await_count == 17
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
