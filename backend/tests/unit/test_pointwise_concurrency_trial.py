"""Check the plan, the budget and the decision of the trial. No network or model needed."""

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from investment_research.modules.research.luna_reranking import (
    LunaRerankingUnavailableError,
    PointwiseGrades,
)
from scripts import pointwise_concurrency_trial as trial


def test_both_settings_see_the_same_work_and_take_turns() -> None:
    plan = trial.searches()
    assert len({each.company for each in plan}) == len(plan) == 20
    first = Counter((each.groups, each.setting) for each in plan[::2])
    assert sorted(first.values()) == [2, 2, 3, 3]
    for one, two in zip(plan[::2], plan[1::2], strict=True):
        assert {one.setting, two.setting} == {3, 6}
        assert trial.expected(one) == trial.expected(two)
        texts = [
            [each.text.replace(search.company, "X") for each in trial.passages(search)]
            for search in (one, two)
        ]
        assert texts[0] == texts[1]


def test_rehearsal_makes_all_calls_within_the_limit() -> None:
    preview = trial.rehearse()
    assert (preview["searches"], preview["calls"]) == (20, 100)
    assert 0.1 < preview["estimate_usd"] < preview["limit_usd"] == 0.165


def test_budget_stops_before_a_call_that_could_exceed_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(trial, "BUDGET", 20_000)
    store = tmp_path / "results.json"
    assert trial.run(trial.invented_grade, store, 0) == "budget"
    data = json.loads(store.read_bytes())
    assert 0 < data["spent"] <= 20_000
    assert trial.run(trial.invented_grade, store, 0) == "budget"
    assert json.loads(store.read_bytes())["spent"] <= 20_000


def test_repeated_failures_stop_the_run_and_keep_their_highest_cost(tmp_path: Path) -> None:
    def fail(_payload: str, _count: int) -> PointwiseGrades:
        try:
            raise TimeoutError
        except TimeoutError:
            raise LunaRerankingUnavailableError from None

    store = tmp_path / "results.json"
    assert trial.run(fail, store, 0) == "failures"
    data = json.loads(store.read_bytes())
    assert len(data["results"]) == trial.MAX_FAILURES
    for result in data["results"].values():
        assert result["selected"] is None
        assert set(result["errors"]) == {"TimeoutError"}
    assert data["spent"] == sum(each["cost"] for each in data["results"].values()) > 0
    assert trial.summary(data)["decision"] == "not complete"


@pytest.mark.parametrize(
    ("six_ms", "six_cost", "error", "met"),
    [
        (1_000, 100, False, [True, True, True, True]),
        (1_600, 100, False, [False, True, True, True]),
        (1_000, 110, False, [True, False, True, True]),
        (1_000, 100, True, [True, True, False, False]),
    ],
)
def test_decision_checks_time_cost_errors_and_choice(
    six_ms: int, six_cost: int, error: bool, met: list[bool]
) -> None:
    results: dict[str, Any] = {}
    for each in trial.searches():
        six = each.setting == 6
        failed = error and each.name == "1-4-6"
        results[each.name] = {
            "ms": six_ms if six else 2_000,
            "call_ms": [900],
            "together": 1,
            "cost": six_cost if six else 100,
            "errors": ["RateLimitError"] if failed else [],
            "selected": None if failed else trial.expected(each),
        }
    found = trial.summary({"results": results, "spent": 1, "calls": 100})
    assert list(found["decision"].values()) == met


def test_container_gets_the_source_and_one_writable_folder() -> None:
    command = trial.container_command()
    assert command[-2:] == ["scripts.pointwise_concurrency_trial", "--live"]
    mounts = [command[i + 1] for i, each in enumerate(command) if each == "--volume"]
    assert [each for each in mounts if not each.endswith(":ro")] == [
        f"{trial.FOLDER}:/evaluation/local-docs/pointwise-concurrency"
    ]
