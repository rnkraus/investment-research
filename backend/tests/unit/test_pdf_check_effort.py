"""Checks of the comparison of two reasoning efforts. They call no provider."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from typing import Any, cast

import pytest
from openai import APITimeoutError, OpenAI

from investment_research.infrastructure.evidence import openai as openai_module
from investment_research.infrastructure.evidence.openai import OpenAIStatementSupportEvaluator
from investment_research.modules.evidence.contracts import ContextualStatementSupportInput
from investment_research.modules.research.contracts import ResearchModel
from scripts import pdf_check_effort as effort
from tests.unit.test_statement_support_context import (
    make_document_source_and_reference,
    prepare_document,
)

ARM = "tables"


class Provider:
    """Accept every statement with low effort and none with medium effort."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.responses = self
        self.fails = False
        self.lock = Lock()

    def parse(self, **request: Any) -> Any:
        with self.lock:
            self.calls.append(request)
        if self.fails:
            raise APITimeoutError(request=cast(Any, None))
        given = json.loads(request["input"])["statements"]
        low = request["reasoning"]["effort"] == "low"
        output = 100 if low else 300
        return SimpleNamespace(
            model=request["model"],
            status="completed",
            output_parsed=openai_module._BatchSupportResponse(
                judgments=tuple(
                    openai_module._BatchSupportDecision(
                        statement_ordinal=each["statement_ordinal"], supported=low, reason="Why."
                    )
                    for each in given
                )
            ),
            output=(),
            usage=SimpleNamespace(
                input_tokens=1_000, output_tokens=output, total_tokens=1_000 + output
            ),
        )


def evaluator(provider: Provider) -> OpenAIStatementSupportEvaluator:
    return OpenAIStatementSupportEvaluator(
        client=cast(OpenAI, provider),
        model=ResearchModel.LUNA_6.value,
        include_attribution_context=True,
        include_document_attribution_context=True,
        include_decision_reason=True,
    )


def request(statement: str) -> ContextualStatementSupportInput:
    prepared = prepare_document(*make_document_source_and_reference())
    assert prepared is not None
    return prepared.model_copy(update={"statement": statement})


def record(folder: Path, provider: Provider, *names: str) -> None:
    def answer(name: str) -> None:
        effort.asked.set(name)
        evaluator(provider).evaluate_contextual_batch({0: request(f"{name} A"), 2: request("B")})

    with (
        effort.recorded(folder / f"checks-{ARM}.jsonl"),
        ThreadPoolExecutor(3) as pool,
    ):
        list(pool.map(answer, names))


def test_a_stored_check_is_repeated_with_the_same_input_and_only_another_effort(
    tmp_path: Path,
) -> None:
    provider = Provider()
    record(tmp_path, provider, "q1")
    (original,) = provider.calls
    assert original["reasoning"] == {"effort": "low"}
    effort.repeat_checks(tmp_path, ARM, evaluator(provider), 1_000_000)

    repeated = provider.calls[1:]
    assert len(repeated) == 2 * effort.REPEATS
    for call in repeated:
        name = call["reasoning"]["effort"]
        expected = original | {
            "reasoning": {"effort": name},
            "max_output_tokens": original["max_output_tokens"] * effort.EFFORTS[name],
        }
        assert call == expected
    assert effort.missing(tmp_path, ARM) == 0
    # A second start pays for nothing.
    effort.repeat_checks(tmp_path, ARM, evaluator(provider), 1_000_000)
    assert len(provider.calls) == 1 + 2 * effort.REPEATS


def test_every_check_keeps_the_question_of_its_own_thread(tmp_path: Path) -> None:
    names = [f"q{number}" for number in range(8)]
    record(tmp_path, Provider(), *names)

    found = {each["question"]: each["statement"] for each in effort.statements(tmp_path, ARM)}
    assert found.keys() == set(names)
    first = [each for each in effort.statements(tmp_path, ARM) if each["key"].endswith("/0")]
    assert all(each["statement"] == f"{each['question']} A" for each in first)
    # The reader sees no verdict.
    assert all(each.keys() == {"key", "question", "statement"} for each in first)


def test_the_budget_holds_and_the_first_repetition_covers_both_efforts(tmp_path: Path) -> None:
    provider = Provider()
    record(tmp_path, provider, "q1", "q2", "q3")
    provider.calls.clear()
    effort.repeat_checks(tmp_path, ARM, evaluator(provider), 100)
    assert provider.calls == []

    effort.repeat_checks(tmp_path, ARM, evaluator(provider), 12_000)
    rows = effort.rows_of(tmp_path / f"spent-{ARM}.jsonl")
    assert 0 < rows[-1]["micro_usd"] <= 12_000
    assert rows[-1]["micro_usd"] == sum(
        row["micro_usd"] for row in effort.rows_of(tmp_path / f"rechecks-{ARM}.jsonl")
    )
    assert next(iter(effort.planned({"a": 1, "b": 2}))) == (1, "a", "low")
    assert [each[0] for each in effort.planned({"a": 1, "b": 2})] == [1] * 4 + [2] * 4 + [3] * 4


def test_failed_calls_count_with_their_highest_cost_and_stop_the_run(tmp_path: Path) -> None:
    provider = Provider()
    record(tmp_path, provider, "q1", "q2", "q3")
    provider.calls.clear()
    provider.fails = True
    effort.repeat_checks(tmp_path, ARM, evaluator(provider), 1_000_000)

    # Calls that already run may still end after the last allowed failure.
    assert effort.MAX_FAILURES <= len(provider.calls) < effort.MAX_FAILURES + effort.PARALLEL_CHECKS
    assert effort.missing(tmp_path, ARM) == 3 * 2 * effort.REPEATS
    assert effort.rows_of(tmp_path / f"spent-{ARM}.jsonl")[-1]["micro_usd"] > 1_000


@pytest.mark.parametrize(("grade", "better"), [("wrong", True), ("right", False)])
def test_the_summary_counts_both_kinds_of_mistakes(
    tmp_path: Path, grade: str, better: bool
) -> None:
    provider = Provider()
    record(tmp_path, provider, "q1")
    effort.repeat_checks(tmp_path, ARM, evaluator(provider), 1_000_000)
    keys = [each["key"] for each in effort.statements(tmp_path, ARM)]

    assert "medium is better" not in effort.compare(tmp_path, ARM, {keys[0]: grade})
    result = effort.compare(tmp_path, ARM, dict.fromkeys(keys, grade))
    assert result["medium is better"] is better
    total = 2 * effort.REPEATS
    wrong = total if grade == "wrong" else 0
    assert result["low"]["wrong statements accepted"] == f"{wrong} of {wrong}"
    assert result["medium"]["wrong statements accepted"] == f"0 of {wrong}"
    assert result["medium"]["right statements rejected"] == f"{total - wrong} of {total - wrong}"
    assert result["low"]["micro-USD for each call"] == 150
