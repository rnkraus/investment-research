"""Repeat the evidence checks of a run with a low and a medium reasoning effort.

While questions are answered, every check is stored with its exact input. The step "recheck" of
pdf_path_probe later sends each stored input several times with both efforts. So both judge the same
statements, and the answers of the run do not change. The application itself always uses "low".
"""

import json
from collections import Counter
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from contextvars import ContextVar
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from threading import Lock
from typing import Any, cast
from unittest.mock import patch

from openai import OpenAI

from investment_research.infrastructure.evidence.openai import (
    OPENAI_STATEMENT_SUPPORT_ACCOUNTING_INPUT_OVERHEAD_UNITS,
    OpenAIStatementSupportEvaluator,
)
from investment_research.infrastructure.openai_models import RESEARCH_MODEL_PRICES
from investment_research.modules.evidence.contracts import (
    ContextualStatementSupportInput,
    StatementSupportBatchResult,
)
from investment_research.modules.evidence.ports import (
    ContextualSupportBatch,
    StatementSupportProviderError,
)
from investment_research.modules.operations.application import ProviderCostPolicy
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.research.contracts import ResearchModel

# More reasoning needs more output. With today's limit, "medium" could fail for that reason only.
EFFORTS = {"low": 1, "medium": 4}
REPEATS = 3
PARALLEL_CHECKS = 3
ATTEMPTS = 2
MAX_FAILURES = 5

# The question that the current thread answers.
asked: ContextVar[str] = ContextVar("asked", default="")


def rows_of(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def recorded(path: Path) -> AbstractContextManager[object]:
    """Store the input of every batched check before it is sent."""
    original = OpenAIStatementSupportEvaluator.evaluate_contextual_batch
    lock = Lock()

    def evaluate(
        self: OpenAIStatementSupportEvaluator, requests: ContextualSupportBatch
    ) -> StatementSupportBatchResult:
        texts = {str(ordinal): each.model_dump_json() for ordinal, each in requests.items()}
        digest = sha256(json.dumps(texts, sort_keys=True).encode()).hexdigest()[:8]
        row = {"id": f"{asked.get()}/{digest}", "question": asked.get(), "requests": texts}
        with lock, path.open("a", encoding="utf-8") as journal:
            journal.write(json.dumps(row, ensure_ascii=False) + "\n")
        return original(self, requests)

    return patch.object(OpenAIStatementSupportEvaluator, "evaluate_contextual_batch", evaluate)


def stored_checks(folder: Path, arm: str) -> dict[str, dict[str, Any]]:
    """Return every stored check once, also if the application had to repeat it."""
    return {row["id"]: row for row in rows_of(folder / f"checks-{arm}.jsonl")}


def finished(folder: Path, arm: str) -> dict[tuple[int, str, str], dict[str, Any]]:
    """Return the last complete result for each repetition, check and effort."""
    return {
        (row["repeat"], row["check"], row["effort"]): row
        for row in rows_of(folder / f"rechecks-{arm}.jsonl")
        if row["state"] == "CHECKED"
    }


def planned(checks: Mapping[str, object]) -> Iterator[tuple[int, str, str]]:
    """Order by repetition, so that a run that stops early still compares both efforts."""
    for repeat in range(1, REPEATS + 1):
        for check in checks:
            for effort in EFFORTS:
                yield repeat, check, effort


def missing(folder: Path, arm: str) -> int:
    done = finished(folder, arm)
    return sum(each not in done for each in planned(stored_checks(folder, arm)))


class _Requests:
    """Change only the effort and the output limit of a request."""

    def __init__(self, client: OpenAI, effort: str) -> None:
        self.client, self.effort = client, effort

    def parse(self, **request: Any) -> Any:
        request["reasoning"] = {"effort": self.effort}
        request["max_output_tokens"] *= EFFORTS[self.effort]
        return self.client.responses.parse(**request)


class _EffortClient:
    def __init__(self, client: OpenAI, effort: str) -> None:
        self.responses = _Requests(client, effort)


def with_effort(
    evaluator: OpenAIStatementSupportEvaluator, effort: str
) -> OpenAIStatementSupportEvaluator:
    client = cast(OpenAI, _EffortClient(evaluator.client, effort))
    return replace(evaluator, client=client, local_validation_output=None)


def highest_cost(
    policy: ProviderCostPolicy,
    evaluator: OpenAIStatementSupportEvaluator,
    check: Mapping[str, Any],
    effort: str,
) -> int:
    """Return the most that one call can cost. A token holds at least one byte."""
    size = sum(len(text.encode()) for text in check["requests"].values())
    statements = len(check["requests"])
    return policy.cost_for(
        ProviderUsage(
            input_units=OPENAI_STATEMENT_SUPPORT_ACCOUNTING_INPUT_OVERHEAD_UNITS
            + size
            + 100 * statements,
            output_units=evaluator.max_output_tokens * statements * EFFORTS[effort],
        )
    )


def repeat_checks(
    folder: Path, arm: str, evaluator: OpenAIStatementSupportEvaluator, budget: int
) -> None:
    """Send every open repetition within the budget and store verdicts, tokens and costs."""
    checks = stored_checks(folder, arm)
    price = RESEARCH_MODEL_PRICES[ResearchModel(evaluator.model)]
    policy = ProviderCostPolicy(
        input_micro_usd_per_million_units=price.input_micro_usd_per_million_tokens,
        output_micro_usd_per_million_units=price.output_micro_usd_per_million_tokens,
    )
    evaluators = {effort: with_effort(evaluator, effort) for effort in EFFORTS}
    project = f"checks {datetime.now(UTC).isoformat()}"
    lock = Lock()
    spent = failures = 0
    stopped = False

    def send(task: tuple[int, str, str]) -> None:
        nonlocal spent, failures, stopped
        repeat, name, effort = task
        check = checks[name]
        reserved = highest_cost(policy, evaluator, check, effort)
        with lock:
            stopped = stopped or failures >= MAX_FAILURES or spent + reserved > budget
            if stopped:
                return
            spent += reserved
        row: dict[str, Any] = {"repeat": repeat, "check": name, "effort": effort}
        cost = reserved
        try:
            result = evaluators[effort].evaluate_contextual_batch(
                {
                    int(ordinal): ContextualStatementSupportInput.model_validate_json(text)
                    for ordinal, text in check["requests"].items()
                }
            )
            cost = policy.cost_for(result.usage)
            row |= {
                "state": "CHECKED",
                "supported": {
                    str(ordinal): each.decision.supported
                    for ordinal, each in result.judgments.items()
                },
                "reasons": {
                    str(ordinal): each.diagnostic_reason
                    for ordinal, each in result.judgments.items()
                },
                "output_units": result.usage.output_units,
                "micro_usd": cost,
            }
        except StatementSupportProviderError as error:
            # A failed call may have cost something, so its highest cost stays reserved.
            row |= {"state": "FAILED", "error": type(error).__name__}
        with lock:
            spent += cost - reserved
            failures = 0 if row["state"] == "CHECKED" else failures + 1
            with (folder / f"rechecks-{arm}.jsonl").open("a", encoding="utf-8") as journal:
                journal.write(json.dumps(row, ensure_ascii=False) + "\n")
            with (folder / f"spent-{arm}.jsonl").open("a") as ledger:
                ledger.write(json.dumps({"project": project, "micro_usd": spent}) + "\n")

    for _ in range(ATTEMPTS):
        done = finished(folder, arm)
        with ThreadPoolExecutor(PARALLEL_CHECKS) as pool:
            list(pool.map(send, [each for each in planned(checks) if each not in done]))
    print(f"{arm}: {missing(folder, arm)} repeated checks are open, {spent} micro-USD", flush=True)


def statements(folder: Path, arm: str) -> Iterator[dict[str, str]]:
    """List every checked statement for the reader, without any verdict."""
    for name, check in stored_checks(folder, arm).items():
        for ordinal, text in check["requests"].items():
            request = ContextualStatementSupportInput.model_validate_json(text)
            yield {
                "key": f"{name}/{ordinal}",
                "question": check["question"],
                "statement": request.statement,
            }


def compare(folder: Path, arm: str, grades: Mapping[str, str]) -> dict[str, Any]:
    """Count for each effort how often wrong statements pass and right ones are rejected.

    Only repetitions that are complete for both efforts count.
    """
    done = finished(folder, arm)
    counts: Counter[tuple[str, str, bool]] = Counter()
    costs: Counter[str] = Counter()
    calls = 0
    for repeat, name in sorted({(repeat, name) for repeat, name, _ in done}):
        pair = {effort: done.get((repeat, name, effort)) for effort in EFFORTS}
        if None in pair.values():
            continue
        calls += 1
        for effort, row in pair.items():
            assert row is not None
            costs[effort] += row["micro_usd"]
            for ordinal, supported in row["supported"].items():
                counts[effort, grades.get(f"{name}/{ordinal}", "to read"), supported] += 1
    result: dict[str, Any] = {
        "calls with each effort": calls,
        "open calls": missing(folder, arm),
    }
    for effort in EFFORTS:
        total = {
            grade: counts[effort, grade, True] + counts[effort, grade, False]
            for grade in ("right", "wrong", "to read")
        }
        result[effort] = {
            "wrong statements accepted": f"{counts[effort, 'wrong', True]} of {total['wrong']}",
            "right statements rejected": f"{counts[effort, 'right', False]} of {total['right']}",
            "statements to read": total["to read"],
            "micro-USD for each call": round(costs[effort] / calls) if calls else 0,
        }
    if counts and not any(grade == "to read" for _, grade, _ in counts):
        result["medium is better"] = (
            counts["medium", "wrong", True] < counts["low", "wrong", True]
            and counts["medium", "right", False] <= counts["low", "right", False]
        )
    return result
