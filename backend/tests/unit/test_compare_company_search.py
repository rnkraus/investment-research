"""The measurement of the company search counts pages and keeps its final check untouched."""

import json
from pathlib import Path
from typing import Any

import pytest

from scripts import compare_company_search as company
from scripts import compare_pdf_paths as paths
from scripts import pdf_path_probe as probe


def passage(rank: int, page: int, size: int = 100) -> list[Any]:
    return [rank, "a.pdf", page, size]


def test_only_passages_within_the_calls_of_the_reranking_count() -> None:
    many = [passage(rank, rank) for rank in range(1, 131)]
    assert [each[0] for each in company.graded(many[::-1], 6)] == list(range(1, 121))
    large = [passage(rank, rank, 25_000) for rank in range(1, 11)]
    assert len(company.graded(large, 4)) == 8


def test_the_summary_needs_every_page_of_a_question() -> None:
    questions = [
        {
            "id": "q",
            "group": "unused",
            "evidence": [{"file": "a.pdf", "page": 1}, {"file": "a.pdf", "page": 2}],
        }
    ]
    row = {"id": "q", "seconds": 0.5}
    result = company.summary(
        questions,
        [
            row | {"limit": 0, "companies": False, "found": [passage(1, 1)]},
            row | {"limit": 40, "companies": True, "found": [passage(1, 1), passage(2, 2)]},
        ],
    )
    before, after = result.values()
    assert (before["pages found"], before["all pages found"]) == (1, 0)
    assert (after["pages found"], after["all pages found"]) == (2, 1)


def test_the_choice_of_luna_is_compared_with_today() -> None:
    questions = [
        {"id": name, "group": "unused", "evidence": [{"file": "a.pdf", "page": 1}]} for name in "ab"
    ]

    def row(variant: str, name: str, page: int, state: str = "SELECTED") -> dict[str, Any]:
        return {"variant": variant, "id": name, "state": state, "pages": [["a.pdf", page]]}

    rows = [
        row("today", "a", 1),
        row("today", "b", 2),
        row("companies", "a", 2),
        {"variant": "companies", "id": "b", "state": "FAILED"},
        row("companies", "b", 1),
    ]
    result = company.selection_summary(questions, rows)
    assert result["today"]["all pages chosen"] == 1
    # The repeated question replaces its failure.
    assert result["companies"] == {
        "selected": 2,
        "pages needed": 2,
        "pages chosen": 1,
        "all pages chosen": 1,
        "all facts covered": 1,
        "won against today": 1,
        "lost against today": 1,
    }


def test_an_equally_valid_page_covers_a_fact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence = [
        {"document": "a", "page": 1, "also_valid": [{"document": "b", "page": 7}]},
        {"document": "a", "page": 2},
    ]
    for part in range(1, paths.CATALOG_PARTS + 1):
        content = {"cases": [{"id": "A1", "evidence": evidence}] if part == 1 else []}
        (tmp_path / f"rag-ultimate-v{part}-key.json").write_text(json.dumps(content))
    monkeypatch.setattr(paths, "CATALOG", tmp_path)
    stored = {
        "id": "catalog-1-A1",
        "evidence": [{"file": "a.pdf", "page": 1}, {"file": "a.pdf", "page": 2}],
    }
    assert not company.covers(stored, {("b.pdf", 7), ("a.pdf", 2)})
    (question,) = company.with_equal_pages([stored])
    assert company.covers(question, {("b.pdf", 7), ("a.pdf", 2)})
    assert not company.covers(question, {("b.pdf", 7), ("a.pdf", 1)})


def test_an_incomplete_choice_is_reported() -> None:
    questions = [{"id": "a"}]
    rows = [{"variant": name, "id": "a", "state": "SELECTED"} for name in probe.SELECTION_VARIANTS]
    assert company.unselected(questions, rows) == 0
    rows[-1]["state"] = "FALLBACK"
    assert company.unselected(questions, rows) == 1


def test_used_and_reserved_questions_stay_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cases = [
        {
            "id": f"A{number}",
            "kind": "answer",
            "category": "fact",
            "question": f"Question {number}?",
            "evidence": [{"document": "a", "page": 1}],
        }
        for number in range(20)
    ]
    for part in range(1, paths.CATALOG_PARTS + 1):
        content = {"cases": cases if part == 1 else []}
        (tmp_path / f"rag-ultimate-v{part}-key.json").write_text(json.dumps(content))
    monkeypatch.setattr(paths, "CATALOG", tmp_path)
    free = [f"catalog-1-A{number}" for number in range(20) if not company.reserved(1, f"A{number}")]
    assert 0 < len(free) < 20
    chosen = [each["id"] for each in company.unused_questions({"a.pdf"}, {free[0]})]
    assert chosen == free[1:]
    assert list(company.unused_questions({"b.pdf"}, set())) == []


@pytest.mark.parametrize("labels", [False, True])
def test_the_rehearsal_checks_the_labels(labels: bool) -> None:
    grader = probe.RehearsalGrader()
    passage = {"id": 0, "text": "Text"} | ({"report": "Halden Q1"} if labels else {})
    payload = json.dumps({"passages": [passage]})
    right, wrong = grader.grade, grader.grade_labeled
    if labels:
        right, wrong = wrong, right
    assert right(payload, 1).scores == (1,)
    with pytest.raises(RuntimeError):
        wrong(payload, 1)


def test_pypdf_results_stay_apart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(company, "FOLDER", tmp_path)
    for arm in (company.ARM, company.PYPDF_ARM):
        (tmp_path / f"found-{arm}.jsonl").write_text(json.dumps({"arm": arm}))
        assert company.read_rows(False, arm=arm) == [{"arm": arm}]
    assert probe.ARMS[company.PYPDF_ARM] != probe.ARMS[company.ARM]


def test_a_search_run_gets_no_key_for_answers(tmp_path: Path) -> None:
    environment = paths.compose_environment("text", {}, tmp_path, rehearsal=False, answers=False)
    assert environment[paths.GENERATION_KEY] == str(tmp_path / "placeholder")
    assert environment["INVESTMENT_RESEARCH_PDF_IMAGE_TEXT"] == "false"
    # The switch of the owner must not change the variant without a company search.
    assert environment["INVESTMENT_RESEARCH_COMPANY_SEARCH"] == "false"
    assert environment["COMPOSE_PROFILES"] == "tools"
