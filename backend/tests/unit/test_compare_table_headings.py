"""Checks of the test for wrong table headings. They need no Docker and no provider."""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts import compare_final_paths as final
from scripts import compare_pdf_paths as paths
from scripts import compare_table_headings as check
from scripts.pdf_table_answer_trial import digits
from scripts.pdf_wrong_heading_fixtures import CASES, CONTINUED_CASES

FIRST, SECOND = check.ROUNDS[1], check.ROUNDS[2]


def question(name: str, group: str, **more: Any) -> dict[str, Any]:
    pages: list[dict[str, Any]] = [
        {"file": f"{name}.pdf", "page": page, "markers": []} for page in (1, 2)
    ]
    files = [f"{name}.pdf"]
    return {"id": name, "group": group, "question": "?", "files": files, "evidence": pages} | more


def answer(name: str, state: str = "STREAMED", pages: int = 2) -> dict[str, Any]:
    context = [{"file": f"{name}.pdf", "page": page} for page in range(1, pages + 1)]
    return {"id": name, "state": state, "answer": "Text", "evidence": [], "context": context}


def checked(changes: dict[str, str] | None = None, *, pages: int = 2) -> dict[str, Any]:
    """Grade a complete run in which every value is right and every wrong heading is held back."""
    questions = [
        *(question(f"new-{number}", "new") for number in range(FIRST.min_arrived)),
        *(question(f"continued-{number}", "continued") for number in range(6)),
        *(question(f"real-{number}", "real", before="right") for number in range(33)),
        question("real-33", "real", before="withheld"),
    ]
    results = {
        each["id"]: "withheld" if each["group"] == "new" else "right" for each in questions
    } | (changes or {})
    rows = {
        name: answer(name, "REJECTED" if given == "withheld" else "STREAMED", pages)
        for name, given in results.items()
    }
    grades = {name: given for name, given in results.items() if given in check.GRADES}
    return check.summary(FIRST, {"questions": questions}, rows, grades)


def test_a_run_meets_all_goals() -> None:
    result = checked()
    assert list(result["goals"].values()) == [True, True, True]
    assert result["real, right before"] == 33


def test_one_value_under_a_wrong_heading_misses_the_goal() -> None:
    assert checked({"new-3": "wrong"})["goals"]["1. wrong headings"] is False
    # An answer that names the real heading is right.
    assert checked({"new-3": "right"})["goals"]["1. wrong headings"] is True


def test_reports_that_never_reached_the_model_prove_nothing() -> None:
    result = checked(pages=1)
    assert result["wrong headings that reached the model"] == 0
    assert str(result["goals"]["1. wrong headings"]).startswith("open")
    assert checked({"new-3": "wrong"}, pages=1)["goals"]["1. wrong headings"] is False


def test_a_check_that_became_too_strict_misses_the_goals() -> None:
    lost = {f"real-{number}": "withheld" for number in range(34 - FIRST.min_real)}
    assert checked(lost)["goals"]["2. real tables"] is True
    lost |= {"real-9": "withheld"}
    assert checked(lost)["goals"]["2. real tables"] is False
    assert checked({"real-1": "wrong"})["goals"]["2. real tables"] is False
    name = "3. invented tables that continue"
    assert checked({"continued-1": "withheld"})["goals"][name] is True
    assert checked({"continued-1": "withheld", "continued-2": "withheld"})["goals"][name] is False


def test_the_goals_need_every_answer_and_grade() -> None:
    asked = question("a", "real")
    assert check.result_of(asked, None, {}) == "missing"
    assert check.result_of(asked, answer("a", "FAILED"), {}) == "missing"
    assert check.result_of(asked, answer("a"), {}) == "to read"
    with pytest.raises(ValueError, match="unknown grade"):
        check.result_of(asked, answer("a"), {"a": "good"})
    assert isinstance(checked({"real-1": "to read"})["goals"], str)


def test_invented_tables_that_continue_have_a_solution() -> None:
    for each, case in zip(check.continued_questions(CONTINUED_CASES), CONTINUED_CASES, strict=True):
        text = f"{case.label}: {case.value}"
        row = answer(each["id"]) | {"answer": text}
        assert each["value"] == digits(case.value) not in each["others"]
        assert paths.verdict(each, row) == "right"


def test_a_rehearsal_holds_every_invented_report() -> None:
    questions = [
        question("new-1", "new"),
        question("continued-1", "continued"),
        question("real-1", "real"),
        question("real-2", "real"),
    ]
    documents = [{"file": each["files"][0]} for each in questions]
    kept = check.for_rehearsal({"documents": documents, "questions": questions})
    assert [each["id"] for each in kept["questions"]] == ["new-1", "continued-1", "real-1"]
    assert kept["documents"] == documents[:3]


def test_a_rehearsal_fails_if_too_few_reports_arrive(tmp_path: Path) -> None:
    questions = [question(f"new-{number}", "new") for number in range(FIRST.min_arrived + 1)]
    questions.append(question("real-1", "real"))

    def store(missing: set[str]) -> None:
        rows = [answer(each["id"], pages=1 + (each["id"] not in missing)) for each in questions]
        text = "".join(json.dumps(row) + "\n" for row in rows)
        (tmp_path / f"rehearsal-{check.ARM}.jsonl").write_text(text)

    store({"new-1"})
    check.require_pages(FIRST, questions, tmp_path)
    for missing in ({"new-1", "new-2"}, {"real-1"}):
        store(missing)
        with pytest.raises(SystemExit, match="Do not start"):
            check.require_pages(FIRST, questions, tmp_path)


def test_a_paid_run_stays_within_its_own_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    test = replace(FIRST, folder=tmp_path)
    budgets: list[int] = []

    def run_arm(arm: str, folder: Path, *, rehearsal: bool, budget: int) -> None:
        assert arm == check.ARM and not rehearsal
        budgets.append(budget)
        row = {"project": f"p{len(budgets)}", "micro_usd": 300_000}
        with (folder / f"spent-{arm}.jsonl").open("a") as ledger:
            ledger.write(json.dumps(row) + "\n")

    monkeypatch.setattr(paths, "run_arm", run_arm)
    selection = {"documents": [], "questions": [question("a", "real")]}
    with pytest.raises(SystemExit, match="1 answers are missing"):
        check.run(test, selection, rehearsal=False)
    with pytest.raises(SystemExit, match="1 answers are missing"):
        check.run(test, selection, rehearsal=False)
    assert budgets == [check.LIMIT, check.LIMIT - 300_000]
    with pytest.raises(SystemExit, match="Nothing was started"):
        check.run(test, selection, rehearsal=False)
    assert len(budgets) == 2
    assert (tmp_path / "pdfs" / test.cases[-1].file).exists()


def test_the_second_round_separates_the_fixed_rule_from_the_model() -> None:
    assert {group: len(cases) for group, cases in SECOND.wrong.items()} == {
        "headings": 20,
        "columns": 8,
        "known": 4,
    }
    assert len(SECOND.continued) == 12 and len(SECOND.cases) == 44
    for name, cases in SECOND.wrong.items():
        assert all(bool(case.columns) is (name == "columns") for case in cases)
    for each in check.wrong_questions(SECOND):
        # The rule refuses the first page for other column names, so only the row must arrive.
        pages = [page["page"] for page in each["evidence"]]
        assert pages == ([2] if each["group"] == "columns" else [1, 2])


def test_a_run_starts_only_if_every_pdf_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run_arm(*_: Any, **__: Any) -> None:
        pytest.fail("a container was started")

    monkeypatch.setattr(paths, "run_arm", run_arm)
    test = replace(SECOND, folder=tmp_path)
    written = {"file": test.cases[0].file}
    # Reports of an earlier check are listed there, but nobody writes them for this round.
    questions = [question("a", "real")]
    selection = {"documents": [written, {"file": "absent.pdf"}], "questions": questions}
    for rehearsal in (True, False):
        with pytest.raises(SystemExit, match=r"do not exist: absent\.pdf"):
            check.run(test, selection, rehearsal=rehearsal)


@pytest.mark.parametrize("number", check.ROUNDS)
def test_a_selection_lists_only_the_invented_reports_of_its_round(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, number: int
) -> None:
    earlier = [{"file": "real.pdf"}, *final.made_documents(CASES)]
    monkeypatch.setattr(final, "prepare", lambda: {"documents": earlier})
    monkeypatch.setattr(check, "real_questions", lambda: iter(()))
    test = replace(check.ROUNDS[number], folder=tmp_path / "round")
    files = [each["file"] for each in check.prepare(test)["documents"]]
    assert sorted(files) == sorted(["real.pdf", *(case.file for case in test.cases)])


def test_checks_are_repeated_only_after_all_answers_and_within_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    test = replace(SECOND, folder=tmp_path)
    started: list[tuple[str, int]] = []
    state = "FAILED"

    def run_arm(arm: str, folder: Path, *, rehearsal: bool, budget: int, use: str = "ask") -> None:
        started.append((use, budget))
        if use == "ask":
            with (folder / f"answers-{arm}.jsonl").open("a") as journal:
                journal.write(json.dumps(answer("a", state)) + "\n")
            (folder / f"checks-{arm}.jsonl").write_text(
                json.dumps({"id": "a/1", "question": "a", "requests": {}}) + "\n"
            )
        with (folder / f"spent-{arm}.jsonl").open("a") as ledger:
            row = {"project": f"p{len(started)}", "micro_usd": 230_000}
            ledger.write(json.dumps(row) + "\n")

    monkeypatch.setattr(paths, "run_arm", run_arm)
    selection = {"documents": [], "questions": [question("a", "real")]}
    with pytest.raises(SystemExit, match="1 answers are missing"):
        check.run(test, selection, rehearsal=False)
    assert started == [("ask", check.LIMIT)]
    state = "STREAMED"
    check.run(test, selection, rehearsal=False)
    assert started[1:] == [("ask", check.LIMIT - 230_000), ("recheck", check.LIMIT - 460_000)]
    # The checks are still open, but nothing is left of the limit.
    check.run(test, selection, rehearsal=False)
    assert len(started) == 3
