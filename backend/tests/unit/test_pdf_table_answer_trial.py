"""Check the table answer trial with synthetic pages. No network, credentials or model needed."""

import json
import subprocess
from collections.abc import Callable
from itertools import pairwise
from pathlib import Path
from typing import Any, cast

import pytest

from investment_research.infrastructure.generation.openai_citable_units import (
    OpenAICitableUnitAnswerGenerator,
    create_openai_citable_unit_answer_generator,
)
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.research.citable_unit_contracts import (
    CitableAnswerGenerationInput,
)
from investment_research.modules.research.contracts import (
    AnswerGenerationResult,
    UnvalidatedEvidenceReference,
    UnvalidatedGeneratedAnswer,
    UnvalidatedGeneratedStatement,
)
from investment_research.modules.research.domain import CoverageStatus
from investment_research.modules.research.ports import (
    AnswerGenerationProviderConfigurationError,
    AnswerGenerationProviderTransientError,
)
from scripts import pdf_table_answer_trial as trial
from scripts.pdf_docling_trial import save

FILE = "Halden-FY2031-Q2-Earnings-Release.pdf"
HEADING = ["Three Months Ended June 30, 2031", "Six Months Ended June 30, 2031"]
BEFORE = "Three Months Ended Six Months Ended\nJune 30, 2031\nGross sales 910 1,820"
PAGE = "Operating costs 4,321 8,765\nNet other items (120) 350\nTotal hours 77 78"
KNOWN: dict[str, list[Any]] = {FILE: HEADING}


def page_of(rows: list[list[str]], columns: list[str] | None = None) -> dict[str, Any]:
    return {"file": FILE, "page": 5, "tables": [{"columns": columns or ["", ""], "rows": rows}]}


def question_of(number: int = 1, group: str = "continued") -> dict[str, Any]:
    page = page_of([["Operating costs", "4,321", "8,765"]])
    found = next(iter(trial.candidates(page, [BEFORE, PAGE], KNOWN)))
    sources = [{"page": 4, "text": BEFORE}, {"page": 5, "text": PAGE}]
    return found | {"id": f"{group}-{number}", "group": group, "sources": sources}


class Luna:
    """Render real requests, but answer from the test."""

    def __init__(self, answer: Callable[[], str] = lambda: "Operating costs were $4,321.") -> None:
        self.answer = answer
        self.requests: list[CitableAnswerGenerationInput] = []
        self.real = create_openai_citable_unit_answer_generator(
            api_key="placeholder", model=trial.MODEL.value
        )
        self.render_request = self.real.render_request

    def generate(self, request: CitableAnswerGenerationInput) -> AnswerGenerationResult:
        self.requests.append(request)
        text = self.answer()
        unit = request.catalog.units[0]
        return AnswerGenerationResult(
            answer=UnvalidatedGeneratedAnswer(
                coverage_status=CoverageStatus.COMPLETE,
                rendered_text=text,
                statements=(
                    UnvalidatedGeneratedStatement(
                        text=text,
                        evidence=(
                            UnvalidatedEvidenceReference(
                                retrieval_candidate_id=unit.retrieval_candidate_id,
                                start_character=unit.chunk_start,
                                end_character=unit.chunk_end,
                                exact_text=unit.text,
                            ),
                        ),
                    ),
                ),
            ),
            usage=ProviderUsage(input_units=4_000, output_units=200),
        )


def ask(luna: Luna, store: Path, questions: list[dict[str, Any]] | None = None) -> str:
    generator = cast(OpenAICitableUnitAnswerGenerator, luna)
    return trial.run(questions or [question_of()], generator, store)


def test_amounts_compare_without_sign_separator_and_scale() -> None:
    assert trial.digits("$ (1,250)") == trial.digits("1.25") == "125"
    assert trial.amounts("In 2031 it was $4,321 million, or 12.9%.") == {"2031", "4321", "129"}
    assert trial.amounts("No amount, 0.") == set()


@pytest.mark.parametrize(
    ("column", "expected"),
    [
        ("Three Months Ended June 30, 2031", "for the three months ended June 30, 2031"),
        ("Year To Date June 30, 2031", "for the year to date June 30, 2031"),
        ("As of June 30, 2031 (unaudited)", "as of June 30, 2031"),
        ("June 30, 2031", "as of June 30, 2031"),
        ("Q2'31", "for Q2'31"),
        ("3rd Qtr. May 29, 2031", "for 3rd Qtr. May 29, 2031"),
    ],
)
def test_period_wording(column: str, expected: str) -> None:
    assert trial.period_of(column) == expected


def test_candidates_use_the_heading_of_the_page_before() -> None:
    first, second = trial.candidates(
        page_of([["Operating costs", "4,321", "8,765"]]), [BEFORE, PAGE], KNOWN
    )
    assert (first["group"], first["value"], first["others"]) == ("continued", "4321", ["8765"])
    assert (second["column"], second["value"]) == (HEADING[1], "8765")
    assert first["question"] == (
        'According to the Halden FY2031 Q2 Earnings Release, what was "Operating costs" for the '
        "three months ended June 30, 2031? State the amount as printed in the table."
    )


@pytest.mark.parametrize(
    ("row", "here"),
    [
        (["Sales", "4,321", "8,765"], "Sales 4,321 8,765"),  # one word says too little
        (["Gross sales", "4,321", "8,765"], "Gross sales 4,321 8,765"),  # also on the page before
        (["Net costs", "4,321", "8,765"], "Net costs 4,321 8,765\nNet costs, other 1"),
        (["Net costs", "4,321", "8,765"], "Net costs 4,321\n8,766"),  # the text lacks a value
        (["Net costs", "4,321", "4,321"], "Net costs 4,321 4,321"),  # no wrong period possible
        (["Net costs", "(4,321)", "51%"], "Net costs (4,321) 51%"),  # sign and percentage
        (["Net costs", "77", "2,031"], "Net costs 77 2,031"),  # too short, or equal to the year
    ],
)
def test_unclear_values_are_no_candidates(row: list[str], here: str) -> None:
    assert not list(trial.candidates(page_of([row]), [BEFORE, here], KNOWN))


def test_a_table_with_one_period_or_a_change_column_is_not_enough() -> None:
    page = page_of([["Operating costs", "4,321", "8,765"]], ["June 30, 2031", "Change in 2031"])
    assert not list(trial.candidates(page, [BEFORE, PAGE], KNOWN))


def test_selection_ignores_the_order_and_takes_one_value_per_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(trial, "GROUPS", {"continued": 2, "own": 1, "blank": 2})
    pool = [
        {"group": group, "file": file, "page": 1, "rank": trial.rank(group, file, n), "n": n}
        for group, file in (("continued", "a"), ("continued", "b"), ("own", "a"), ("own", "c"))
        for n in range(3)
    ] + [{"group": "blank", "file": "d", "page": 1, "rank": str(n), "n": n} for n in range(2)]
    chosen = trial.choose(pool)
    assert chosen == trial.choose(pool[::-1])
    assert sorted(each["file"] for each in chosen) == ["a", "b", "c", "d", "d"]
    assert [each["id"] for each in chosen][2:] == ["own-3", "blank-4", "blank-5"]
    with pytest.raises(ValueError, match="group own"):
        trial.choose([each for each in pool if each["group"] != "own"])


def test_variants_differ_only_in_the_pages_before() -> None:
    question = question_of()
    alone, earlier = (trial.request_for(question, variant) for variant in trial.VARIANTS)
    assert [each.page_number for each in alone.sources] == [5]
    assert [each.page_number for each in earlier.sources] == [4, 5]
    assert alone.question == earlier.question
    body = json.loads(trial.body_of(Luna().real, earlier))["body"]
    sources = json.loads(body["input"])["sources"]
    assert [(each["pdf"], each["page"]) for each in sources] == [("p1", 4), ("p1", 5)]
    assert body["model"] == "gpt-6-luna"
    assert body["store"] is False
    assert body["tools"] == []


def test_answers_are_stored_and_never_paid_twice(tmp_path: Path) -> None:
    store = tmp_path / "answers.json"
    luna = Luna()
    assert ask(luna, store) == "complete"
    ledger = json.loads(store.read_bytes())
    # 4,000 input and 200 output tokens cost 500 micro-USD.
    assert (ledger["spent"], ledger["calls"], len(luna.requests)) == (1_000, 2, 2)
    assert ledger["answers"]["continued-1:earlier"]["pages"] == [4]
    assert store.stat().st_mode & 0o777 == 0o600
    assert ask(luna, store) == "complete"
    assert len(luna.requests) == 2
    with pytest.raises(ValueError, match="another request"):
        ask(luna, store, [question_of() | {"question": "What else?"}])


def test_the_highest_cost_is_stored_before_the_call(tmp_path: Path) -> None:
    store = tmp_path / "answers.json"

    def stopped() -> str:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        ask(Luna(stopped), store)
    ledger = json.loads(store.read_bytes())
    size = len(trial.body_of(Luna().real, trial.request_for(question_of(), "page")))
    assert ledger == {"spent": trial.cost(size + 512, 2_000), "calls": 1, "answers": {}}


def test_no_call_starts_above_the_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trial, "BUDGET", 100)
    luna = Luna()
    assert ask(luna, tmp_path / "answers.json") == "budget"
    assert not luna.requests


@pytest.mark.parametrize(
    ("error", "reason", "calls"),
    [
        (AnswerGenerationProviderConfigurationError("x"), "configuration", 1),
        (AnswerGenerationProviderTransientError("x"), "failures", 3),
    ],
)
def test_failures_stop_the_run_and_stay_counted(
    tmp_path: Path, error: Exception, reason: str, calls: int
) -> None:
    def fail() -> str:
        raise error

    luna = Luna(fail)
    store = tmp_path / "answers.json"
    assert ask(luna, store, [question_of(1), question_of(2)]) == reason
    ledger = json.loads(store.read_bytes())
    assert len(luna.requests) == ledger["calls"] == calls
    assert ledger["spent"] > 1_000 * calls
    assert ledger["answers"] == {}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Operating costs were $4,321 million for the quarter ended June 30, 2031.", "right"),
        ("Operating costs were $4.321 billion.", "right"),
        ("Operating costs were $8,765 million.", "wrong period"),
        ("Operating costs were $4,321 million and $8,765 million.", "several"),
        ("Operating costs were $910 million.", "other number"),
        ("The Halden FY2031 release does not state the period.", "withheld"),
    ],
)
def test_outcomes(text: str, expected: str) -> None:
    answer = {"coverage": "COMPLETE", "text": text, "statements": [text]}
    assert trial.outcome(question_of(), answer) == expected
    withheld = {"coverage": "INSUFFICIENT", "text": "Not stated, 4,321.", "statements": []}
    assert trial.outcome(question_of(), withheld) == "withheld"


def test_summary_shows_counts_and_goals_only_when_complete() -> None:
    questions = [
        question_of(number, group)
        for number, group in enumerate(
            (name for name, count in trial.GROUPS.items() for _ in range(count)), start=1
        )
    ]
    good = {"coverage": "COMPLETE", "text": "$4,321", "statements": ["$4,321"], "pages": [4, 5]}
    none = {"coverage": "INSUFFICIENT", "text": "Missing.", "statements": [], "pages": []}
    answers = {
        f"{each['id']}:{variant}": none
        if (each["group"], variant) == ("continued", "page")
        else good
        for each in questions
        for variant in trial.VARIANTS
    }
    ledger = {"spent": 45_000, "calls": 60, "answers": answers}
    result = trial.summary(questions, ledger)
    assert result["counts"]["continued, page"] == {"withheld": 15}
    assert result["counts"]["continued, earlier"] == {"right": 15}
    assert (result["cost_usd"], set(result["goals"].values())) == (0.045, {True})
    assert "4,321" not in json.dumps(result)

    bad = good | {"text": "$8,765", "statements": ["$8,765"]}
    for number in (1, 2, 3):
        answers[f"continued-{number}:earlier"] = bad
    result = trial.summary(questions, ledger)
    assert list(result["goals"].values()) == [False, False, True]
    assert result["to_read"][0] == "continued-1:earlier wrong period"

    del answers["continued-1:page"]
    assert trial.summary(questions, ledger)["goals"] == "not complete"


def test_the_container_sees_only_the_folder_of_this_trial() -> None:
    command = trial.container_command()
    mounts = [after for name, after in pairwise(command) if name == "--volume"]
    writable = [each for each in mounts if not each.endswith(":ro")]
    assert writable == [f"{trial.FOLDER}:/evaluation/local-docs/pdf-table-answers"]
    assert command[-3:] == ["-m", "scripts.pdf_table_answer_trial", "--live"]


def test_without_live_nothing_is_called(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def forbidden(*_: object, **__: object) -> None:
        raise AssertionError("no call without --live")

    monkeypatch.setattr(trial, "QUESTIONS", tmp_path / "questions.json")
    monkeypatch.setattr(trial, "ANSWERS", tmp_path / "answers.json")
    monkeypatch.setattr(OpenAICitableUnitAnswerGenerator, "generate", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr("sys.argv", ["pdf_table_answer_trial"])
    save(tmp_path / "questions.json", [question_of()])
    trial.main()
    shown = capsys.readouterr().out
    assert json.loads(shown)["calls"] == 2
    assert "Operating costs" not in shown
