"""Check the comparison of both efforts with a synthetic filing. No network or model needed."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from investment_research.infrastructure.evidence.openai import OpenAIStatementSupportEvaluator
from investment_research.infrastructure.generation.openai_citable_units import (
    OpenAICitableUnitAnswerGenerator,
)
from investment_research.modules.evidence.ports import StatementSupportProviderTransientError
from investment_research.modules.operations.domain import ProviderUsage
from scripts import sec_check_effort_trial as trial
from scripts import sec_table_answer_trial as first
from scripts.pdf_check_effort import EFFORTS
from tests.unit.test_sec_table_answer_trial import FILING, Luna


@pytest.fixture
def questions(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "halden.html"
    path.write_bytes(FILING)
    found = trial.document_questions((("halden", "HALD 10-Q 2031-06-30", path), frozenset()))
    return list(json.loads(json.dumps([{"id": f"{each['group']}-1", **each} for each in found])))


class Check:
    """Accept what the test wants for this effort, or lose the call."""

    def __init__(self, accepts: Any, *, lose: bool = False) -> None:
        self.accepts, self.lose = accepts, lose

    def evaluate_contextual_batch(self, requests: dict[int, Any]) -> Any:
        if self.lose:
            raise StatementSupportProviderTransientError("lost")
        return SimpleNamespace(
            judgments={
                number: SimpleNamespace(
                    decision=SimpleNamespace(supported=self.accepts(each.statement)),
                    diagnostic_reason="synthetic",
                )
                for number, each in requests.items()
            },
            usage=ProviderUsage(input_units=3_000, output_units=100),
        )


def start(
    questions: list[dict[str, Any]],
    checks: dict[str, Check],
    store: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, Any]:
    monkeypatch.setattr(trial, "with_effort", lambda _, effort: checks[effort])
    monkeypatch.setattr(trial, "MORE_RIGHT", 1)
    asked = next(each for each in questions if each["group"] == "tagged")
    luna = cast(OpenAICitableUnitAnswerGenerator, Luna(asked["amount"]))
    unused = cast(OpenAIStatementSupportEvaluator, None)
    assert trial.run(questions, luna, unused, store) == "complete"
    return trial.summary(questions, json.loads(store.read_bytes()))


def right_claims(questions: list[dict[str, Any]]) -> set[str]:
    return {each["claims"]["right"] for each in questions}


def test_two_rows_of_a_filing_are_used_and_one_is_asked(questions: list[dict[str, Any]]) -> None:
    assert [each["group"] for each in questions] == ["tagged", "cell"]
    assert len({each["label"] for each in questions}) == 2


def test_rows_of_the_first_trial_are_not_used_again(tmp_path: Path) -> None:
    path = tmp_path / "halden.html"
    path.write_bytes(FILING)
    original = ("halden", "HALD 10-Q 2031-06-30", path)
    (only,) = trial.document_questions((original, frozenset({("halden", "operating costs")})))
    assert only["label"] == "Marketing costs"


def test_values_without_a_stated_scale_are_skipped(tmp_path: Path) -> None:
    path = tmp_path / "halden.html"
    path.write_bytes(FILING.replace(b"(In millions)", b"Unaudited"))
    original = ("halden", "HALD 10-Q 2031-06-30", path)
    assert trial.document_questions((original, frozenset())) == []


def test_both_efforts_judge_the_same_statements(
    questions: list[dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    right = right_claims(questions)
    checks = {
        "low": Check(lambda _: False),
        "medium": Check(lambda text: text in right or text.startswith("It was")),
    }
    report = start(questions, checks, tmp_path / "results.json", monkeypatch)
    # One answer and eight statements about cells, each checked twice.
    assert report["calls"] == 1 + 2 * 9
    assert report["right accepted"] == {"low": 0, "medium": 3}
    assert report["wrong accepted"] == {"low": 0, "medium": 0}
    assert report["answers after the check"] == {
        "tagged, low": {"rejected": 1},
        "tagged, medium": {"right": 1},
    }
    assert len(report["judged differently"]) == 3
    assert report["medium"]["is better"]
    again = start(questions, checks, tmp_path / "results.json", monkeypatch)
    assert again["calls"] == report["calls"]


def test_more_accepted_wrong_statements_rule_medium_out(
    questions: list[dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checks = {"low": Check(lambda _: False), "medium": Check(lambda _: True)}
    report = start(questions, checks, tmp_path / "results.json", monkeypatch)
    assert report["wrong accepted"] == {"low": 0, "medium": 6}
    assert not report["medium"]["is better"]


def test_lost_checks_leave_the_comparison_open(
    questions: list[dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("scripts.sec_table_answer_trial.MAX_FAILURES", 100)
    store = tmp_path / "results.json"
    checks = {"low": Check(lambda _: True), "medium": Check(lambda _: True, lose=True)}
    report = start(questions, checks, store, monkeypatch)
    assert report["lost checks"] == {"low": 0, "medium": 9}
    assert report["incomplete"] == 9
    assert "medium" not in report
    checks["medium"] = Check(lambda _: True)
    assert start(questions, checks, store, monkeypatch)["incomplete"] == 0


def test_other_rules_or_questions_cannot_continue_a_run(
    questions: list[dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "results.json"
    checks = {effort: Check(lambda _: True) for effort in EFFORTS}
    start(questions, checks, store, monkeypatch)
    monkeypatch.setattr(trial, "HTML_TABLE_VERSION", "other")
    with pytest.raises(ValueError, match="other questions or rules"):
        start(questions, checks, store, monkeypatch)


def test_medium_reserves_its_larger_output(questions: list[dict[str, Any]]) -> None:
    checks = {0: first.claim_inputs(questions[0])["right"]}
    more = trial.reserve_for(checks, "medium") - trial.reserve_for(checks, "low")
    assert more == first.cost(0, 3_000)


def test_the_container_runs_only_this_script() -> None:
    command = trial.container_command()
    assert command[-2:] == ["scripts.sec_check_effort_trial", "--live"]
    assert "scripts.sec_table_answer_trial" not in command
