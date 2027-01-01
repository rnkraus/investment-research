"""Check the SEC table trial with a synthetic filing. No network, credentials or model needed."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from investment_research.infrastructure.evidence.openai import OpenAIStatementSupportEvaluator
from investment_research.infrastructure.generation.openai_citable_units import (
    OpenAICitableUnitAnswerGenerator,
)
from investment_research.modules.evidence.contracts import ContextualStatementSupportInput
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.research.citable_unit_contracts import (
    CitableAnswerGenerationInput,
)
from investment_research.modules.research.citable_units import resolve_citable_unit_ids
from investment_research.modules.research.domain import CoverageStatus
from investment_research.modules.research.ports import AnswerGenerationProviderTransientError
from scripts import sec_table_answer_trial as trial
from scripts.pdf_table_answer_trial import digits


def context(name: str, start: str, end: str) -> str:
    return (
        f'<xbrli:context id="{name}"><xbrli:startDate>{start}</xbrli:startDate>'
        f"<xbrli:endDate>{end}</xbrli:endDate></xbrli:context>"
    )


def number(period: str, text: str) -> str:
    return (
        f'<td><ix:nonFraction contextRef="{period}" scale="6" unitRef="usd" '
        f'name="h:Value">{text}</ix:nonFraction></td>'
    )


FILING = (
    "<html><body><div style='display:none'>"
    + context("q", "2031-04-01", "2031-06-30")
    + context("h", "2031-01-01", "2031-06-30")
    + "</div><p>Halden Systems quarterly report</p><p>(In millions)</p><table>"
    "<tr><td></td><td>Three Months Ended June 30, 2031</td>"
    "<td>Six Months Ended June 30, 2031</td></tr>"
    f"<tr><td>Operating costs</td>{number('q', '4,321')}{number('h', '8,765')}</tr>"
    f"<tr><td>Marketing costs</td>{number('q', '654')}{number('h', '1,299')}</tr>"
    "</table></body></html>"
).encode()


@pytest.fixture
def question(tmp_path: Path) -> dict[str, Any]:
    path = tmp_path / "halden.html"
    path.write_bytes(FILING)
    (found,) = trial.document_questions(("halden", "HALD 10-Q 2031-06-30", path))
    return dict(json.loads(json.dumps({"id": "tagged-1", **found})))


class Luna:
    """Cite the cell with the right value, or fail."""

    def __init__(self, amount: float, *, fail: bool = False) -> None:
        self.amount, self.fail = amount, fail
        self.calls = 0
        self.real, _ = trial.providers("placeholder")

    def render_request(self, request: CitableAnswerGenerationInput) -> Any:
        return self.real.render_request(request)

    def generate(self, request: CitableAnswerGenerationInput) -> Any:
        self.calls += 1
        if self.fail:
            raise AnswerGenerationProviderTransientError("no answer")
        wanted = digits(f"{self.amount:.3f}")
        unit = next(each for each in request.catalog.units if digits(each.text) == wanted)
        evidence = resolve_citable_unit_ids(
            context=trial.CONTEXT,
            research_request_id=request.catalog.research_request_id,
            catalog=request.catalog,
            source_unit_ids=(unit.source_unit_id,),
        )
        text = f"It was ${self.amount / 1e6:,.0f} million."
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
    """Accept or reject everything and keep what was sent."""

    def __init__(self, *, accept: bool = True) -> None:
        self.accept = accept
        self.sent: list[ContextualStatementSupportInput] = []

    def evaluate_contextual_batch(self, requests: dict[int, Any]) -> Any:
        self.sent += requests.values()
        judgment = SimpleNamespace(
            decision=SimpleNamespace(supported=self.accept), diagnostic_reason="synthetic"
        )
        return SimpleNamespace(
            judgments=dict.fromkeys(requests, judgment),
            usage=ProviderUsage(input_units=3_000, output_units=100),
        )


def start(question: dict[str, Any], luna: Luna, check: Check, store: Path) -> str:
    return trial.run(
        [question],
        cast(OpenAICitableUnitAnswerGenerator, luna),
        cast(OpenAIStatementSupportEvaluator, check),
        store,
    )


def test_the_right_answer_comes_from_the_tags_of_the_issuer(question: dict[str, Any]) -> None:
    names = {"Operating costs": (4_321e6, 8_765e6), "Marketing costs": (654e6, 1_299e6)}
    short = question["period"] == "for the three months ended June 30, 2031"
    assert short or question["period"] == "for the six months ended June 30, 2031"
    assert question["amount"] == names[question["label"]][0 if short else 1]
    assert question["claims"].keys() == {"right", "wrong scale", "wrong period", "wrong row"}
    assert len(set(question["claims"].values())) == 4


def test_only_one_variant_gets_labels(question: dict[str, Any]) -> None:
    assert all(each.table is None for each in trial.bindings(question, "text"))
    (labeled,) = [each for each in trial.bindings(question, "table") if each.table]
    assert labeled.table is not None and labeled.table.unit == "(In millions)"
    for request in trial.claim_inputs(question).values():
        cell = request.evidence[0].table_cell
        assert cell is not None and cell.row == question["label"]


def test_a_run_asks_and_checks_once(question: dict[str, Any], tmp_path: Path) -> None:
    store, luna, check = tmp_path / "answers.json", Luna(question["amount"]), Check()
    assert start(question, luna, check, store) == "complete"
    ledger = json.loads(store.read_bytes())
    assert (luna.calls, len(check.sent), ledger["calls"]) == (2, 6, 8)
    result = trial.summary([question], ledger)
    assert result["after the evidence check"] == {
        "tagged, text": {"right": 1},
        "tagged, table": {"right": 1},
    }
    assert start(question, luna, check, store) == "complete"
    assert json.loads(store.read_bytes())["calls"] == 8


def test_a_rejected_statement_is_not_shown(question: dict[str, Any], tmp_path: Path) -> None:
    store = tmp_path / "answers.json"
    start(question, Luna(question["amount"]), Check(accept=False), store)
    result = trial.summary([question], json.loads(store.read_bytes()))
    assert result["written by the model"]["tagged, table"] == {"right": 1}
    assert result["after the evidence check"]["tagged, table"] == {"rejected": 1}


def test_lost_calls_stay_counted_and_the_budget_stops_the_run(
    question: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "lost.json"
    start(question, Luna(question["amount"], fail=True), Check(), store)
    lost = json.loads(store.read_bytes())
    assert lost["spent"] > 0 and "tagged-1:text" not in lost["results"]
    monkeypatch.setattr(trial, "BUDGET", 1)
    luna = Luna(question["amount"])
    assert start(question, luna, Check(), tmp_path / "empty.json") == "budget"
    assert luna.calls == 0


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("It was $4,321 million.", "right"),
        ("It was $4.321 billion.", "right"),
        ("It was $4,321 million, after $8,765 million.", "several"),
        ("It was $4,321.", "wrong or no scale"),
        ("It was $4,321 billion.", "wrong or no scale"),
        ("It was $8,765 million.", "other amount"),
    ],
)
def test_outcome_needs_the_right_amount_and_scale(text: str, expected: str) -> None:
    question = {"question": "What were the costs?", "amount": 4_321e6, "others": ["8765"]}
    result = {
        "coverage": CoverageStatus.COMPLETE.value,
        "text": text,
        "statements": [{"text": text}],
    }
    assert trial.outcome(question, result) == expected


def test_a_withheld_answer_is_not_wrong() -> None:
    result = {"coverage": CoverageStatus.INSUFFICIENT.value, "text": "Missing.", "statements": []}
    assert trial.outcome({"question": "", "amount": 1.0, "others": []}, result) == "withheld"
