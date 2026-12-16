"""D1.4 benchmark harness on its own synthetic fixtures; the frozen dataset is only validated."""

import ast
import asyncio
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from investment_research.modules.research.follow_up import (
    ClarificationReason,
    FollowUpDecision,
    ResearchScope,
)
from scripts import follow_up_benchmark as bench

# Changing the frozen cases requires changing this digest in the same reviewed diff.
FROZEN_DATASET_SHA256 = "d0d6eb9843395f52b7bc80a4f704d899cce8573dd69dddda7d962fe1bf0119eb"
UNIT_TEST_SOURCES = (Path(__file__).parent / "test_follow_up.py",)

PERIOD_CASE: dict[str, Any] = {
    "id": "period-01",
    "category": "period_change",
    "description": "Synthetic harness case",
    "history": [
        {
            "question": "What did Acme say about widget demand in 2026?",
            "outcome": "ANSWERED",
            "scope": {"company": "acme"},
        }
    ],
    "turns": [
        {
            "question": "And in 2027?",
            "expected": {
                "decision": "RESOLVED",
                "intent": "What did Acme say about widget demand in 2027?",
                "required_terms": ["acme", "widget demand", "2027"],
                "forbidden_terms": ["2026"],
                "scope": {"company": "acme"},
            },
        },
        {
            "question": "What was it in 2028?",
            "expected": {
                "decision": "RESOLVED",
                "intent": "What did Acme say about widget demand in 2028?",
                "required_terms": ["acme", "widget demand", "2028"],
                "scope": {"company": "acme"},
                "clarification_acceptable": True,
            },
        },
    ],
}
CONTROL_CASE: dict[str, Any] = {
    "id": "standalone_control-01",
    "category": "standalone_control",
    "description": "Synthetic control",
    "turns": [
        {
            "question": "What did Acme say about gadgets in 2026?",
            "expected": {
                "decision": "STANDALONE",
                "intent": "What did Acme say about gadgets in 2026?",
                "scope": {},
            },
        }
    ],
}
UNAVAILABLE_CASE: dict[str, Any] = {
    "id": "unavailable_sources-01",
    "category": "unavailable_sources",
    "description": "Synthetic deleted focus document",
    "history": [
        {
            "question": "What did Acme say about widgets in 2026?",
            "outcome": "ANSWERED",
            "scope": {"focus": ["doc:acme-report"]},
        }
    ],
    "unavailable_documents": ["doc:acme-report"],
    "turns": [
        {
            "question": "What did Acme say about gadgets in 2026?",
            "expected": {
                "decision": "CLARIFICATION_REQUIRED",
                "intent": None,
                "scope": None,
                "clarification_reasons": ["SCOPE_UNAVAILABLE"],
            },
        }
    ],
}


def write_dataset(path: Path, *cases: dict[str, Any]) -> Path:
    path.write_text("".join(json.dumps(case) + "\n" for case in cases))
    return path


def small_dataset(tmp_path: Path) -> bench.Dataset:
    path = write_dataset(tmp_path / "cases.jsonl", PERIOD_CASE, CONTROL_CASE, UNAVAILABLE_CASE)
    return bench.load_dataset(path, minimum_cases=1)


def run(dataset: bench.Dataset, *keys: str) -> list[bench.TurnRecord]:
    return asyncio.run(bench.run_benchmark(dataset, [bench.VARIANTS[key] for key in keys]))


# --- Frozen dataset -----------------------------------------------------------------------------


def test_frozen_dataset_is_valid_and_unchanged() -> None:
    dataset = bench.load_dataset()

    assert dataset.sha256 == FROZEN_DATASET_SHA256
    assert len(dataset.cases) >= bench.MINIMUM_CASES
    counts = Counter(case.category for case in dataset.cases)
    assert set(counts) == set(bench.CATEGORIES)
    assert min(counts.values()) >= 4
    assert sum(len(case.turns) > 1 for case in dataset.cases) >= 4


def test_frozen_dataset_covers_both_outcomes_and_controls() -> None:
    turns = [turn for case in bench.load_dataset().cases for turn in case.turns]
    decisions = Counter(turn.expected.decision for turn in turns)

    assert decisions[FollowUpDecision.STANDALONE] >= 8
    assert decisions[FollowUpDecision.RESOLVED] >= 20
    assert decisions[FollowUpDecision.CLARIFICATION_REQUIRED] >= 15
    reasons = {reason for turn in turns for reason in turn.expected.clarification_reasons}
    assert set(ClarificationReason) <= reasons


def test_frozen_dataset_does_not_reuse_unit_test_questions() -> None:
    known: set[str] = set()
    for source in UNIT_TEST_SOURCES:
        for node in ast.walk(ast.parse(source.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                known.add(bench._normalize(node.value))
    questions = {
        bench._normalize(text)
        for case in bench.load_dataset().cases
        for text in (
            *(turn.question for turn in case.turns),
            *(entry.question for entry in case.history if entry.question),
        )
    }
    # Bare period follow-ups such as "And in 2027?" are the subject of the benchmark itself.
    overlap = {text for text in questions & known if len(text.split()) > 3}

    assert not overlap


def test_cli_validates_without_running_variants(capsys: pytest.CaptureFixture[str]) -> None:
    assert bench.main(["--validate-only"]) == 0
    assert FROZEN_DATASET_SHA256 in capsys.readouterr().out


# --- Dataset validation -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"id": "Bad Id"},
        {"category": "unknown"},
        {"turns": []},
        {"unexpected": True},
    ],
)
def test_invalid_cases_are_rejected(tmp_path: Path, change: dict[str, object]) -> None:
    path = write_dataset(tmp_path / "cases.jsonl", {**CONTROL_CASE, **change})

    with pytest.raises(bench.BenchmarkError):
        bench.load_dataset(path, minimum_cases=1)


@pytest.mark.parametrize(
    "expected",
    [
        # Proceeding without an intent or scope.
        {"decision": "RESOLVED", "intent": None, "scope": {}, "required_terms": ["x"]},
        # A required term missing from the intent.
        {"decision": "RESOLVED", "intent": "a b", "scope": {}, "required_terms": ["c"]},
        # A forbidden term inside the intent.
        {"decision": "STANDALONE", "intent": "a 2026", "scope": {}, "forbidden_terms": ["2026"]},
        # A clarification without reasons, or with an intent.
        {"decision": "CLARIFICATION_REQUIRED", "intent": None, "scope": None},
        {
            "decision": "CLARIFICATION_REQUIRED",
            "intent": "a",
            "scope": None,
            "clarification_reasons": ["NO_REFERENT"],
        },
    ],
)
def test_inconsistent_expectations_are_rejected(
    tmp_path: Path, expected: dict[str, object]
) -> None:
    case = {**CONTROL_CASE, "turns": [{"question": "q", "expected": expected}]}
    path = write_dataset(tmp_path / "cases.jsonl", case)

    with pytest.raises(bench.BenchmarkError):
        bench.load_dataset(path, minimum_cases=1)


def test_duplicate_ids_and_small_datasets_are_rejected(tmp_path: Path) -> None:
    duplicate = write_dataset(tmp_path / "duplicate.jsonl", CONTROL_CASE, CONTROL_CASE)
    single = write_dataset(tmp_path / "single.jsonl", CONTROL_CASE)

    with pytest.raises(bench.BenchmarkError):
        bench.load_dataset(duplicate, minimum_cases=1)
    with pytest.raises(bench.BenchmarkError):
        bench.load_dataset(single)
    assert bench.main(["--dataset", str(single), "--validate-only"]) == 2


def test_dataset_edits_supply_exactly_the_named_groups() -> None:
    spec = bench.ScopeSpec.model_validate({"company": "acme", "published_from": "2026-01-01"})

    assert {group.value for group in spec.edited_groups()} == {"COMPANY", "PUBLICATION"}
    assert spec.to_scope().company_id == bench.symbol_id("acme")


# --- Variants and history -----------------------------------------------------------------------


def test_variants_build_their_own_history(tmp_path: Path) -> None:
    records = run(small_dataset(tmp_path), "A", "B")
    by_key = {(r.variant, r.case_id, r.turn_index): r for r in records}

    unchanged = by_key[("A", "period-01", 0)]
    assert unchanged.search_question == "And in 2027?"
    assert not unchanged.score.correct_intent
    # The unchanged baseline keeps the filter panel, so filters survive without resolution.
    assert unchanged.score.filter_preserved

    first = by_key[("B", "period-01", 0)]
    assert first.search_question == "What did Acme say about widget demand in 2027?"
    assert first.score.correct_intent and first.score.exact_intent
    # Since D1.5a the production resolver also resolves the pronoun follow-up; before, it
    # clarified, which the benchmark scored as acceptable (see the scoring tests below).
    second = by_key[("B", "period-01", 1)]
    assert second.decision is FollowUpDecision.RESOLVED
    assert second.search_question == "What did Acme say about widget demand in 2028?"
    assert second.score.correct_intent and second.score.exact_intent
    assert all(record.provider_calls == 0 and record.usage is None for record in records)
    assert all(record.latency_ns >= 0 for record in records)


def test_clarified_turns_are_not_recorded_as_referents(tmp_path: Path) -> None:
    case = {
        **PERIOD_CASE,
        "turns": [
            {
                "question": "What about their margins?",
                "expected": {
                    "decision": "CLARIFICATION_REQUIRED",
                    "intent": None,
                    "scope": None,
                    "clarification_reasons": ["AMBIGUOUS_REFERENCE"],
                },
            },
            PERIOD_CASE["turns"][0],
        ],
    }
    dataset = bench.load_dataset(write_dataset(tmp_path / "c.jsonl", case), minimum_cases=1)

    first, second = run(dataset, "B")

    assert first.score.correct_clarification and first.score.clarification_reason_match
    assert second.search_question == "What did Acme say about widget demand in 2027?"


def test_unavailable_documents_follow_the_preview_rule(tmp_path: Path) -> None:
    records = run(small_dataset(tmp_path), "A", "B")
    outcome = {r.variant: r for r in records if r.case_id == "unavailable_sources-01"}

    assert outcome["A"].score.missed_clarification
    assert outcome["B"].clarification is ClarificationReason.SCOPE_UNAVAILABLE
    assert outcome["B"].score.correct_clarification


def test_unchanged_baseline_resends_the_panel_with_edits(tmp_path: Path) -> None:
    case = {
        **PERIOD_CASE,
        "turns": [
            {
                "question": "What did Acme say about gadgets in 2026?",
                "clear": ["COMPANY"],
                "set": {"published_from": "2026-01-01"},
                "expected": {
                    "decision": "STANDALONE",
                    "intent": "What did Acme say about gadgets in 2026?",
                    "scope": {"published_from": "2026-01-01"},
                },
            }
        ],
    }
    dataset = bench.load_dataset(write_dataset(tmp_path / "c.jsonl", case), minimum_cases=1)

    (record,) = run(dataset, "A")

    assert record.scope == {"published_from": "2026-01-01", "temporal_mode": "CURRENT"}
    assert record.score.filter_preserved and not record.score.standalone_regression


# --- Scoring ------------------------------------------------------------------------------------


def expectation(**values: object) -> bench.Expectation:
    data: dict[str, object] = {
        "decision": "RESOLVED",
        "intent": "What did Acme say about widget demand in 2027?",
        "required_terms": ["acme", "2027"],
        "forbidden_terms": ["2026"],
        "scope": {"company": "acme"},
    }
    return bench.Expectation.model_validate(data | values)


def result(question: str | None, scope: ResearchScope | None = None) -> bench.VariantResult:
    if question is None:
        return bench.VariantResult(
            FollowUpDecision.CLARIFICATION_REQUIRED,
            None,
            None,
            ClarificationReason.AMBIGUOUS_REFERENCE,
        )
    company = bench.ScopeSpec(company="acme").to_scope()
    return bench.VariantResult(FollowUpDecision.RESOLVED, question, scope or company)


def score(
    expected: bench.Expectation,
    outcome: bench.VariantResult,
    previous: ResearchScope | None = None,
) -> bench.TurnScore:
    return bench.score_turn(
        expected,
        outcome,
        question="And in 2027?",
        referent_text="What did Acme say about widget demand in 2026?",
        previous_scope=previous,
    )


def test_correct_intent_needs_terms_and_no_forbidden_or_unsupported_words() -> None:
    good = score(expectation(), result("What did Acme say about widget demand in 2027?"))
    reworded = score(expectation(), result("How did Acme describe widget demand in 2027?"))
    stale = score(expectation(), result("What did Acme say about widget demand in 2026 and 2027?"))

    assert good.correct_intent and good.exact_intent and not good.unsupported
    assert not reworded.correct_intent and reworded.unsupported == ("describe",)
    assert not stale.correct_intent and stale.incorrect_inheritance


def test_inherited_scope_leak_counts_as_incorrect_inheritance() -> None:
    previous = bench.ScopeSpec(company="acme", focus=("doc:x",)).to_scope()
    leaked = bench.ScopeSpec(company="acme", focus=("doc:x",)).to_scope()

    outcome = score(
        expectation(), result("What did Acme say about widget demand in 2027?", leaked), previous
    )

    assert outcome.filter_evaluated and not outcome.filter_preserved
    assert outcome.incorrect_inheritance


def test_clarification_classes() -> None:
    unnecessary = score(expectation(), result(None))
    acceptable = score(expectation(clarification_acceptable=True), result(None))
    clarify = bench.Expectation.model_validate(
        {
            "decision": "CLARIFICATION_REQUIRED",
            "intent": None,
            "scope": None,
            "clarification_reasons": ["SCOPE_CONFLICT"],
        }
    )
    correct = score(clarify, result(None))
    missed = score(clarify, result("What did Acme say about widget demand in 2027?"))

    assert unnecessary.unnecessary_clarification and not unnecessary.acceptable_clarification
    assert acceptable.acceptable_clarification and not acceptable.unnecessary_clarification
    assert correct.correct_clarification and not correct.clarification_reason_match
    assert missed.missed_clarification


def test_standalone_regression_requires_unchanged_question_and_filters() -> None:
    control = bench.Expectation.model_validate(
        {"decision": "STANDALONE", "intent": "And in 2027?", "scope": {}}
    )
    unchanged = bench.VariantResult(FollowUpDecision.STANDALONE, "And in 2027?", ResearchScope())
    rewritten = bench.VariantResult(FollowUpDecision.RESOLVED, "Acme in 2027?", ResearchScope())

    assert not score(control, unchanged).standalone_regression
    assert score(control, rewritten).standalone_regression
    assert score(control, result(None)).standalone_regression


def test_summary_counts_and_percentages(tmp_path: Path) -> None:
    records = run(small_dataset(tmp_path), "B")

    summary = bench.summarize(records)

    assert summary.turns == 4
    assert str(summary.correct_intent) == "3/3 (100.0%)"
    assert str(summary.correct_clarification) == "1/1 (100.0%)"
    assert summary.standalone_regression.total == 1
    assert summary.retrieval_evidence_coverage == "not measured"
    assert set(summary.by_category) == {
        "period_change",
        "standalone_control",
        "unavailable_sources",
    }
    assert bench.Ratio(0, 0).percent is None
    assert bench._percentile([5, 1, 3, 2, 4], 0.95) == 5


# --- Output -------------------------------------------------------------------------------------


def test_results_are_written_as_jsonl_and_markdown(tmp_path: Path) -> None:
    dataset = small_dataset(tmp_path)
    variants = [bench.VARIANTS["A"], bench.VARIANTS["B"]]
    records = asyncio.run(bench.run_benchmark(dataset, variants))
    created = datetime(2026, 12, 16, tzinfo=UTC)

    results, report = bench.write_results(tmp_path / "run", dataset, variants, records, created)

    lines = [json.loads(line) for line in results.read_text().splitlines()]
    assert [line["type"] for line in lines].count("turn") == len(records)
    assert lines[0]["type"] == "run" and lines[0]["dataset_sha256"] == dataset.sha256
    assert {line["variant"] for line in lines if line["type"] == "summary"} == {"A", "B"}
    text = report.read_text()
    assert "Retrieval evidence coverage | not measured | not measured" in text
    assert "## By category" in text
    with pytest.raises(FileExistsError):
        bench.write_results(tmp_path / "run", dataset, variants, records, created)


def test_simulated_usage_is_labelled(tmp_path: Path) -> None:
    async def mocked(context: bench.TurnContext) -> bench.VariantResult:
        usage = bench.Usage(10, 5, 7, simulated=True)
        return bench.VariantResult(
            FollowUpDecision.STANDALONE,
            context.request.question,
            context.panel_scope,
            provider_calls=1,
            usage=usage,
        )

    dataset = small_dataset(tmp_path)
    variant = bench.Variant("M", "Mock", mocked)
    records = asyncio.run(bench.run_benchmark(dataset, [variant]))
    summary = bench.summarize(records)

    assert summary.provider_calls == 4 and summary.usage_simulated
    report = bench.render_report(dataset, [variant], {"M": summary}, records, datetime.now(UTC))
    assert "(simulated)" in report


def test_default_output_is_inside_the_ignored_output_folder() -> None:
    root = bench.REPOSITORY_ROOT
    ignored = (root / ".gitignore").read_text().splitlines()

    assert bench.DEFAULT_OUTPUT_ROOT.relative_to(root).parts[0] == "output"
    assert "/output/" in ignored


def test_frozen_gold_scores_itself_and_rejects_empty_intent() -> None:
    dataset = bench.load_dataset()
    assert dataset.busy_controls == ("failed-02",)
    assert dataset.turn_count == 83
    for case in dataset.cases:
        if case.busy:
            continue
        latest = case.history[-1] if case.history else None
        previous = (latest.search_question or latest.question) if latest else None
        for turn in case.turns:
            expected = turn.expected
            if not expected.proceeds:
                continue
            assert expected.scope is not None
            gold = bench.VariantResult(
                expected.decision, expected.intent, expected.scope.to_scope()
            )
            outcome = bench.score_turn(
                expected,
                gold,
                question=turn.question,
                referent_text=None if turn.reset else previous,
                previous_scope=None,
            )
            assert outcome.correct_intent and outcome.exact_intent, (case.id, outcome)
            assert not bench.score_turn(
                expected,
                result("What?"),
                question=turn.question,
                referent_text=previous,
                previous_scope=None,
            ).correct_intent, case.id
            previous = expected.intent


def test_busy_control_never_calls_resolver() -> None:
    case = bench.Case.model_validate(
        {**CONTROL_CASE, "history": [{"question": "Earlier?", "outcome": "RUNNING", "scope": {}}]}
    )

    async def forbidden(_: bench.TurnContext) -> bench.VariantResult:
        raise AssertionError("running chat must stop at admission")

    assert asyncio.run(bench.run_case(case, bench.Variant("test", "test", forbidden), {})) == []


@pytest.mark.parametrize("clarify", [False, True])
def test_chain_uses_the_last_recorded_subject(clarify: bool) -> None:
    initial = PERIOD_CASE["turns"][0]
    follow = PERIOD_CASE["turns"][1]
    narrower = {
        **follow["expected"],
        "intent": "What did Acme say about local widget demand in 2028?",
        "required_terms": ["local", "widget demand", "2028"],
    }
    case = bench.Case.model_validate(
        {
            **PERIOD_CASE,
            "turns": [
                initial,
                {"question": "And local widget demand in 2028?", "expected": narrower},
                {
                    "question": "And in 2029?",
                    "expected": {
                        **narrower,
                        "intent": "What did Acme say about local widget demand in 2029?",
                        "required_terms": ["local", "widget demand", "2029"],
                    },
                    "expected_after_clarification": {
                        **follow["expected"],
                        "intent": "What did Acme say about widget demand in 2029?",
                        "required_terms": ["widget demand", "2029"],
                        "forbidden_terms": ["local"],
                    },
                },
            ],
        }
    )

    async def scripted(context: bench.TurnContext) -> bench.VariantResult:
        if "local" in context.request.question:
            return result(None if clarify else narrower["intent"])
        return await bench.deterministic(context)

    records = asyncio.run(bench.run_case(case, bench.Variant("test", "test", scripted), {}))
    assert records[-1].score.exact_intent and records[-1].score.correct_intent
    assert ("local" in (records[-1].search_question or "")) is not clarify


def test_licensed_quarter_is_not_a_blanket_exception() -> None:
    gold = expectation(
        intent="What did Acme say about widget demand in Q2 2027?", licensed_terms=["q2"]
    )
    assert score(gold, result(gold.intent)).correct_intent
    assert not score(
        gold, result("What did Acme say about widget demand in Q1 2027?")
    ).correct_intent


@pytest.mark.parametrize(
    ("dataset", "minimum_intent", "turns", "clarifications"),
    [("benchmark", 53, 60, 23), ("holdout", 36, 38, 12)],
)
def test_production_resolver_keeps_the_frozen_regression_floor(
    dataset: str, minimum_intent: int, turns: int, clarifications: int
) -> None:
    """Both frozen synthetic datasets guard the production rules; no generalization claim."""

    from scripts import follow_up_holdout as holdout

    data = bench.load_dataset() if dataset == "benchmark" else holdout.dataset()
    records = asyncio.run(bench.run_benchmark(data, [bench.VARIANTS["P"]]))
    summary = bench.summarize(records, nested=False)

    assert summary.correct_intent.total == turns
    assert summary.correct_intent.count >= minimum_intent
    assert summary.correct_clarification == bench.Ratio(clarifications, clarifications)
    assert summary.missed_clarification.count == 0
    assert summary.unnecessary_clarification.count == 0
    assert summary.incorrect_inheritance.count == 0
    assert summary.filter_preservation.count == summary.filter_preservation.total
    assert summary.provider_calls == summary.mock_calls == 0


def test_synthetic_company_directory_only_reports_named_companies() -> None:
    named = bench.mentioned_companies("What about Halden?", None, "What did Osric say?")

    assert {company.name for company in named} == {"Halden", "Osric"}
    assert bench.mentioned_companies("What was revenue?") == ()
