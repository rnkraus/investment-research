"""Check the comparison of period lines with a synthetic filing. No network or model needed."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from investment_research.infrastructure.evidence.openai import OpenAIStatementSupportEvaluator
from investment_research.infrastructure.generation.openai_citable_units import (
    OpenAICitableUnitAnswerGenerator,
)
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.research.citable_unit_contracts import (
    CitableAnswerGenerationInput,
)
from investment_research.modules.research.citable_units import resolve_citable_unit_ids
from investment_research.modules.research.domain import CoverageStatus
from scripts import sec_period_line_trial as trial
from scripts import sec_table_answer_trial as first

LINE = "Third Quarter 2031 Highlights"
FILING = f"""<html><body><p>HALDEN INC.</p><p>{LINE}</p>
<p>Free cash flow was $4.4 billion, compared to $3.1 billion last year.</p>
<p>Halden plans to invest $2.0 billion in new plants.</p></body></html>""".encode()


@pytest.fixture
def questions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    path = tmp_path / "halden.html"
    path.write_bytes(FILING)
    cash, plan = (
        next(each.ordinal for each in first.published(FILING) if text in each.text)
        for text in ("Free cash", "plans")
    )
    asked = (
        "halden",
        cash,
        "How high was the free cash flow {}?",
        "Free cash flow was $4.4 billion {}.",
        4.4e9,
        ("3.1",),
        "Free cash flow was $3.1 billion {}.",
    )
    monkeypatch.setattr(trial, "PERIODS", {"halden": ("in Q3 2031", "in Q3 2030", "in 2031")})
    monkeypatch.setattr(trial, "ASKED", (asked,))
    monkeypatch.setattr(trial, "NOT_ASKED", (("halden", plan, "Halden invested $2.0 billion."),))
    monkeypatch.setattr(trial, "MORE_RIGHT", 1)
    found = trial.document_questions(("halden", "Halden Inc. Quarterly Report 2031-10", path))
    return list(json.loads(json.dumps([{"id": f"{each['group']}-1", **each} for each in found])))


class Luna:
    """Cite the whole sentence with the free cash flow."""

    def __init__(self) -> None:
        self.real, _ = trial.providers("placeholder")

    def render_request(self, request: CitableAnswerGenerationInput) -> Any:
        return self.real.render_request(request)

    def generate(self, request: CitableAnswerGenerationInput) -> Any:
        unit = next(each for each in request.catalog.units if "Free cash" in each.text)
        text = "Free cash flow was $4.4 billion in Q3 2031."
        evidence = resolve_citable_unit_ids(
            context=first.CONTEXT,
            research_request_id=request.catalog.research_request_id,
            catalog=request.catalog,
            source_unit_ids=(unit.source_unit_id,),
        )
        return SimpleNamespace(
            usage=ProviderUsage(input_units=5_000, output_units=300),
            answer=SimpleNamespace(
                coverage_status=CoverageStatus.COMPLETE,
                rendered_text=text,
                missing_information=None,
                statements=(SimpleNamespace(text=text, evidence=evidence),),
            ),
        )


class Check:
    """Judge by the statement and the period line that arrive at the evidence check."""

    def __init__(self, accepts: Any) -> None:
        self.accepts = accepts

    def evaluate_contextual_batch(self, requests: dict[int, Any]) -> Any:
        return SimpleNamespace(
            judgments={
                number: SimpleNamespace(
                    decision=SimpleNamespace(
                        supported=self.accepts(each.statement, each.evidence[0].period_line)
                    ),
                    diagnostic_reason="synthetic",
                )
                for number, each in requests.items()
            },
            usage=ProviderUsage(input_units=3_000, output_units=100),
        )


def start(questions: list[dict[str, Any]], accepts: Any, store: Path) -> dict[str, Any]:
    luna = cast(OpenAICitableUnitAnswerGenerator, Luna())
    check = cast(OpenAIStatementSupportEvaluator, Check(accepts))
    assert trial.run(questions, luna, check, store) == "complete"
    return trial.summary(questions, json.loads(store.read_bytes()))


def test_only_the_variant_with_the_line_sends_it(questions: list[dict[str, Any]]) -> None:
    asked = questions[0]
    generator, evaluator = trial.providers("not-a-key")
    try:
        bodies = {
            each: first.body_of(generator, trial.request_for(asked, each)).decode()
            for each in trial.VARIANTS
        }
    finally:
        generator.close()
        evaluator.close()
    assert "period_lines gives" in bodies["with"]
    assert "period_lines" not in bodies["without"]
    lines = [
        trial.claim_input(asked, each, "right").evidence[0].period_line for each in trial.VARIANTS
    ]
    assert lines == [None, LINE]


def test_a_useful_line_meets_every_goal(questions: list[dict[str, Any]], tmp_path: Path) -> None:
    store = tmp_path / "results.json"

    def accepts(statement: str, line: str | None) -> bool:
        return line is not None and not any(
            wrong in statement for wrong in ("2030", "in 2031", "3.1", "invested")
        )

    report = start(questions, accepts, store)
    # Two answers with their checks and five statements, each judged twice.
    assert report["calls"] == 2 * 2 + 2 * 5
    assert report["right statements accepted"] == {"without": 0, "with": 1}
    assert report["wrong statements accepted"] == {"without": 0, "with": 0}
    assert report["answers after the check"] == {"without": {"rejected": 1}, "with": {"right": 1}}
    assert all(report["goals"].values())
    assert start(questions, accepts, store)["calls"] == report["calls"]


def test_an_accepted_wrong_period_misses_the_goal(
    questions: list[dict[str, Any]], tmp_path: Path
) -> None:
    report = start(questions, lambda _, line: line is not None, tmp_path / "results.json")
    assert report["wrong statements accepted"] == {"without": 0, "with": 4}
    assert not report["goals"]["accepts no more wrong statements"]


def test_other_rules_cannot_continue_a_run(
    questions: list[dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "results.json"
    start(questions, lambda *_: True, store)
    monkeypatch.setattr(trial, "HTML_CONTEXT_VERSION", "other")
    with pytest.raises(ValueError, match="other questions or rules"):
        start(questions, lambda *_: True, store)


def test_a_sentence_without_a_line_stops_the_preparation(
    questions: list[dict[str, Any]], tmp_path: Path
) -> None:
    path = tmp_path / "plain.html"
    path.write_bytes(FILING.replace(LINE.encode(), b"Highlights"))
    with pytest.raises(ValueError, match="no period line"):
        trial.document_questions(("halden", "Halden Inc.", path))


def test_the_container_runs_only_this_script() -> None:
    assert trial.container_command()[-2:] == ["scripts.sec_period_line_trial", "--live"]
