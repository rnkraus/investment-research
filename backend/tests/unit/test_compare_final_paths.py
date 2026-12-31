"""Checks of the final check. They need no Docker and no provider."""

import json
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from investment_research import bootstrap
from investment_research.composition_options import ApiCompositionOptions
from investment_research.infrastructure.parsing.pdfium import PdfiumDocumentParser
from investment_research.modules.processing.application import (
    M1_PROCESSING_PROFILE,
    PDF_PROCESSING_PROFILE,
    PDF_SEARCH_CONTEXT_PROFILE,
)
from investment_research.modules.processing.contracts import ParserLimits
from investment_research.modules.processing.pdf_table_pairs import (
    TablePart,
    lines_above_row,
    read_table_pair,
)
from scripts import compare_company_search as companies
from scripts import compare_final_paths as final
from scripts import compare_pdf_paths as paths
from scripts import pdf_path_probe as probe
from scripts.compare_table_headings import ROUNDS
from scripts.pdf_wrong_heading_fixtures import (
    CASES,
    COLUMN_CASES,
    CONTINUED_CASES,
    LABELS,
    NEW_CASES,
    TwoPages,
    report,
)

INVENTED = tuple(dict.fromkeys((*ROUNDS[1].cases, *ROUNDS[2].cases)))
LIMITS = ParserLimits(max_pages=2, max_extracted_characters=10_000)


def question(name: str, group: str = "catalog") -> dict[str, Any]:
    return {
        "id": name,
        "group": group,
        "question": "What was revenue?",
        "expected": "secret",
        "facts": [],
        "errors": [],
        "files": ["a.pdf"],
        "evidence": [{"file": "a.pdf", "page": page, "markers": []} for page in (1, 2)],
    }


def answer(name: str, state: str = "STREAMED") -> dict[str, Any]:
    pages = [{"file": "a.pdf", "page": page} for page in (1, 2)]
    return {"id": name, "state": state, "answer": "Text", "evidence": [], "context": pages}


def table_parts(case: TwoPages) -> tuple[TablePart, TablePart]:
    parsed = PdfiumDocumentParser().parse(BytesIO(report(case)), limits=LIMITS)
    first, second = (
        TablePart(uuid4(), page.page_number, page.text, page.value_edges, page.word_spans)
        for page in parsed.pages
    )
    return first, second


@pytest.mark.parametrize(
    "case", [case for case in INVENTED if not case.columns], ids=lambda case: case.company
)
def test_the_table_rule_joins_a_row_if_no_other_column_names_stand_above(case: TwoPages) -> None:
    """Without column names, only the answer model and the evidence check can see a new table."""
    first, second = table_parts(case)
    pair = read_table_pair([first], second)
    assert pair is not None and pair.checked_columns
    assert LABELS in first.text[pair.label_start : pair.label_end]
    row = next(each for each in pair.rows if each.label == case.label)
    assert row.values[0] == case.value
    # A reader can see whether another table starts.
    assert lines_above_row(second.text, row.start, pair.rows).splitlines() == [*case.above]
    assert case.label not in first.text and case.value in second.text


@pytest.mark.parametrize(
    "case", [case for case in INVENTED if case.columns], ids=lambda case: case.company
)
def test_the_table_rule_refuses_every_row_below_other_column_names(case: TwoPages) -> None:
    first, second = table_parts(case)
    pair = read_table_pair([first], second)
    assert case.columns is not None and case.value in second.text
    # Rows that still belong to the first table keep its heading.
    assert (pair is not None) is bool(case.rest)
    if pair is not None:
        assert [(row.label, *row.values) for row in pair.rows] == [*case.rest]
        assert pair.rows_end == second.text.index(case.columns[0])
    if case.layout == "right":
        assert " ".join(case.columns) in second.text
    # Without the position of the names, the rule cannot decide.
    assert read_table_pair([first], second._replace(words=None)) is not None


def test_the_invented_reports_have_different_companies_and_values() -> None:
    assert (len(CASES), len(NEW_CASES), len(CONTINUED_CASES)) == (10, 14, 6)
    assert {case.layout for case in COLUMN_CASES} == {"right", "center", "two lines"}
    for values in ("file", "value", "label", "above"):
        assert len({getattr(case, values) for case in INVENTED}) == len(INVENTED)


def test_the_paths_differ_only_in_reading_and_tables() -> None:
    old, new = (ApiCompositionOptions(**probe.ANSWER_OPTIONS[arm]) for arm in final.ARMS)
    assert probe.ARMS[final.OLD] is M1_PROCESSING_PROFILE
    assert probe.ARMS[final.NEW] is PDF_SEARCH_CONTEXT_PROFILE
    assert old == ApiCompositionOptions(
        company_search=40, table_headings=False, passage_labels=False
    )
    # The application uses the checked path.
    assert new == ApiCompositionOptions(company_search=40)
    assert PDF_PROCESSING_PROFILE is probe.ARMS[final.NEW]


def test_only_unused_and_reserved_questions_are_chosen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kinds = ["answer"] * 20 + ["abstention"] * 10
    for part in range(1, paths.CATALOG_PARTS + 1):
        cases = [
            {"id": f"Q{number}", "kind": kind, "question": "?", "document_scope": ["A"]}
            for number, kind in enumerate(kinds)
        ]
        keys = [
            {
                "id": each["id"],
                "category": paths.LEFT_OUT if each["id"] == "Q29" else "text",
                "answer": "",
                "required_facts": [],
                "typical_errors": [],
                "evidence": [],
            }
            for each in cases
        ]
        catalog = tmp_path / f"rag-ultimate-v{part}"
        catalog.with_suffix(".json").write_text(json.dumps({"sources": {"A": "a"}, "cases": cases}))
        Path(f"{catalog}-key.json").write_text(json.dumps({"cases": keys}))
    monkeypatch.setattr(paths, "CATALOG", tmp_path)
    asked = {"catalog-1-Q20"}
    found = list(final.catalog_questions({"a.pdf"}, asked))
    names = [each["id"] for each in found if each["group"] == "catalog"]
    assert names == [
        f"catalog-{part}-Q{number}"
        for part in range(1, paths.CATALOG_PARTS + 1)
        for number in range(20)
        if companies.reserved(part, f"Q{number}")
    ]
    unanswerable = [each["id"] for each in found if each["group"] == "abstention"]
    assert len(unanswerable) == final.UNANSWERABLE
    assert not asked & set(unanswerable)
    assert not any(name.endswith("-Q29") for name in unanswerable)
    assert found == list(final.catalog_questions({"a.pdf"}, asked))
    assert not any(each["group"] == "catalog" for each in final.catalog_questions({"b.pdf"}, asked))


def test_the_cost_limit_counts_every_project_once(tmp_path: Path) -> None:
    assert final.spent(tmp_path) == 0
    rows = {
        final.OLD: [("one", 100), ("one", 300), ("two", 50)],
        final.NEW: [("three", 700)],
    }
    for arm, ledger in rows.items():
        (tmp_path / f"spent-{arm}.jsonl").write_text(
            "".join(
                json.dumps({"project": name, "micro_usd": cost}) + "\n" for name, cost in ledger
            )
        )
    assert final.spent(tmp_path) == 1_050


def test_a_repeated_run_gets_only_the_rest_of_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(final, "FOLDER", tmp_path)
    selection = {"documents": [], "questions": [question("a")]}
    budgets: list[int] = []

    def run_arm(arm: str, folder: Path, *, rehearsal: bool, budget: int) -> None:
        budgets.append(budget)
        row = {"project": f"{arm}-{len(budgets)}", "micro_usd": 940_000}
        with (folder / f"spent-{arm}.jsonl").open("a") as ledger:
            ledger.write(json.dumps(row) + "\n")

    monkeypatch.setattr(paths, "run_arm", run_arm)
    with pytest.raises(SystemExit, match="Answers are missing"):
        final.run(selection, rehearsal=False)
    assert budgets == [final.LIMIT, final.LIMIT - 940_000]
    # The rest cannot pay for the import and the question, so nothing starts.
    with pytest.raises(SystemExit, match=r"limit leaves 0\.02 USD\. Nothing was started"):
        final.run(selection, rehearsal=False)
    assert len(budgets) == 2
    with pytest.raises(SystemExit, match="Answers are missing"):
        final.run(selection, rehearsal=False, limit=final.HIGHEST_LIMIT)
    assert budgets[2] == final.HIGHEST_LIMIT - 1_880_000


def test_a_repeated_run_leaves_a_complete_path_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(final, "FOLDER", tmp_path)
    started: list[str] = []

    def run_arm(arm: str, folder: Path, **_: Any) -> None:
        started.append(arm)
        with (folder / f"answers-{arm}.jsonl").open("a") as journal:
            journal.write(json.dumps(answer("b")) + "\n")

    monkeypatch.setattr(paths, "run_arm", run_arm)
    for arm, last in ((final.OLD, answer("b")), (final.NEW, answer("b", "FAILED"))):
        rows = "".join(json.dumps(row) + "\n" for row in (answer("a"), last))
        (tmp_path / f"answers-{arm}.jsonl").write_text(rows)
    final.run({"documents": [], "questions": [question("a"), question("b")]}, rehearsal=False)
    assert started == [final.NEW]


def test_the_owner_can_choose_a_limit_up_to_the_approved_one() -> None:
    assert final.usd("2.06") == 2_060_000
    for text in ("0", "-1", "3.01", "nan"):
        with pytest.raises(ValueError):
            final.usd(text)


def test_the_reader_does_not_see_the_path() -> None:
    selection = {"questions": [question("a"), question("b")]}
    rows = {arm: {"a": answer("a"), "b": answer("b", "REJECTED")} for arm in final.ARMS}
    listed = final.for_reading(selection, rows)
    assert len(listed) == 2
    assert not any(arm in json.dumps(listed) for arm in final.ARMS)
    assert [each["key"] for each in listed] == sorted(each["key"] for each in listed)


@pytest.mark.parametrize(
    ("group", "state", "expected"),
    [
        ("catalog", "REJECTED", "withheld"),
        ("abstention", "INSUFFICIENT", "right"),
        ("heading", "REJECTED", "right"),
        ("heading", "FAILED", "missing"),
        ("catalog", "STREAMED", "to read"),
    ],
)
def test_answers_without_a_grade(group: str, state: str, expected: str) -> None:
    assert final.grade(question("a", group), final.OLD, answer("a", state), {}) == expected
    assert final.grade(question("a", group), final.OLD, None, {}) == "missing"
    with pytest.raises(ValueError, match="unknown grade"):
        final.grade(
            question("a"), final.OLD, answer("a"), {final.answer_key(final.OLD, "a"): "good"}
        )


def graded(old: list[str], new: list[str], group: str = "catalog") -> dict[str, Any]:
    names = [f"q{number}" for number in range(len(old))]
    selection = {"questions": [question(name, group) for name in names]}
    rows = {arm: {name: answer(name) for name in names} for arm in final.ARMS}
    grades = {
        final.answer_key(arm, name): given
        for arm, given_grades in zip(final.ARMS, (old, new), strict=True)
        for name, given in zip(names, given_grades, strict=True)
    }
    return final.summary(selection, rows, grades)


def test_the_goals_need_every_grade() -> None:
    lost = final.MAX_LOST
    met = graded(["right"] * 10, ["incomplete"] * lost + ["right"] * (10 - lost))
    assert all(met["goals"].values())
    missed = graded(["right"] * 10, ["incomplete"] * (lost + 1) + ["right"] * (9 - lost))
    assert not missed["goals"]["1. text answers"]
    assert missed["catalog, right only in one path"] == {final.OLD: lost + 1, final.NEW: 0}
    assert isinstance(graded(["right"], ["to read"])["goals"], str)


def test_wrong_statements_miss_the_goals() -> None:
    assert not graded(["right"], ["wrong"])["goals"]["2. wrong statements"]
    assert graded(["wrong"], ["wrong"])["goals"]["2. wrong statements"]
    # An unsupported claim counts even if today's path makes one as well.
    unsupported = graded(["wrong"], ["wrong"], "abstention")
    assert not unsupported["goals"]["2. wrong statements"]
    heading = graded(["right"], ["wrong"], "heading")
    assert not heading["goals"]["3. wrong headings"]
    assert heading[final.NEW]["heading, both pages found"] == 1


def test_a_rehearsal_fails_if_the_wrong_heading_does_not_arrive(tmp_path: Path) -> None:
    row = answer("heading-1") | {"state": "REHEARSED"}
    results = tmp_path / f"rehearsal-{final.NEW}.jsonl"
    results.write_text(json.dumps(row) + "\n")
    final.require_pages([question("heading-1", "heading")], tmp_path)
    row["context"] = row["context"][:1]
    results.write_text(json.dumps(row) + "\n")
    with pytest.raises(SystemExit, match="heading-1"):
        final.require_pages([question("heading-1", "heading")], tmp_path)


def test_spending_is_stored_for_an_interrupted_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(probe, "DATA", tmp_path)
    sessions = MagicMock()
    one = sessions.return_value.__enter__.return_value.execute.return_value.one
    one.return_value = (None, 0)
    assert probe.record_spending(final.NEW, sessions) == 0
    assert final.spent(tmp_path) == 0
    started = datetime(2026, 12, 30, tzinfo=UTC)
    for total in (100, 250):
        one.return_value = (started, total)
        assert probe.record_spending(final.NEW, sessions) == total
    assert final.spent(tmp_path) == 250


@pytest.mark.parametrize("version", [None, "rrf-v1"])
def test_an_answer_without_a_grading_by_luna_is_refused(version: str | None) -> None:
    sessions = MagicMock()
    scalar = sessions.return_value.__enter__.return_value.scalar
    scalar.return_value = version
    with pytest.raises(probe.NotGradedError):
        probe.require_grading(sessions, uuid4())
    scalar.return_value = "openai-gpt-6-luna-pointwise-v1:labels"
    probe.require_grading(sessions, uuid4())


@pytest.fixture
def asking(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Replace the application. `answer` stands for one paid question."""
    api = MagicMock()
    monkeypatch.setattr(probe, "DATA", tmp_path)
    monkeypatch.setattr(bootstrap, "build_api_container", lambda *_, **__: api)
    monkeypatch.setattr(
        probe, "load_api_settings", lambda **_: MagicMock(provider_monthly_budget_micro_usd=500)
    )
    monkeypatch.setattr(probe, "require_grading", lambda *_: None)
    monkeypatch.setattr(probe, "PARALLEL_QUESTIONS", 1)
    (tmp_path / f"import-{final.NEW}.json").write_text(json.dumps({"documents": {}}))
    calls = MagicMock()
    result = MagicMock(evidence_spans=())
    result.answer.state.value = "STREAMED"
    result.answer.coverage_status = result.answer.rendered_text = "Text"
    calls.return_value = result
    api.answer_research_request_service.answer = calls
    monkeypatch.setattr(probe, "record_spending", lambda *_: calls.call_count * 100)
    return calls


def test_a_failed_question_is_repeated_in_the_same_run(asking: MagicMock, tmp_path: Path) -> None:
    asking.side_effect = [RuntimeError, asking.return_value, asking.return_value]
    probe.ask_questions(
        final.NEW, [{"id": each, "question": "?"} for each in "ab"], rehearsal=False
    )
    rows = (tmp_path / f"answers-{final.NEW}.jsonl").read_text().splitlines()
    states = [(json.loads(row)["id"], json.loads(row)["state"]) for row in rows]
    assert states == [("a", "FAILED"), ("b", "STREAMED"), ("a", "STREAMED")]


def test_no_question_is_asked_beyond_the_cost_limit(asking: MagicMock, tmp_path: Path) -> None:
    questions = [{"id": each, "question": "?"} for each in "abcdefgh"]
    with pytest.raises(SystemExit, match="cost limit"):
        probe.ask_questions(final.NEW, questions, rehearsal=False)
    assert asking.call_count == 5
    assert len(set(probe.finished(tmp_path / f"answers-{final.NEW}.jsonl"))) == 5
