"""Check statements about SEC values with a low and a medium reasoning effort.

Luna answers new questions once, with the labels of ADR-0032. Then the evidence check judges the
same answers and the same statements about single cells with both efforts. Nothing else differs.
The application always uses "low".

Without --live, the run only selects the questions and checks every request locally. With --live,
the owner spends money, at most the BUDGET of sec_table_answer_trial. Selection, requests and
ledger come from that trial. The console shows counts only. Texts stay in the ignored local-docs.
"""

import argparse
import json
import os
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from multiprocessing import get_context
from pathlib import Path
from statistics import median
from time import monotonic
from typing import Any

from investment_research.infrastructure.evidence.openai import (
    OPENAI_STATEMENT_SUPPORT_ACCOUNTING_INPUT_OVERHEAD_UNITS,
    OPENAI_STATEMENT_SUPPORT_MAX_OUTPUT_TOKENS,
    OpenAIStatementSupportEvaluator,
)
from investment_research.infrastructure.generation.openai import OPENAI_ANSWER_MAX_OUTPUT_TOKENS
from investment_research.infrastructure.generation.openai_citable_units import (
    OpenAICitableUnitAnswerGenerator,
)
from investment_research.modules.evidence.contracts import ContextualStatementSupportInput
from investment_research.modules.evidence.ports import StatementSupportProviderError
from investment_research.modules.processing.html_tables import HTML_TABLE_VERSION
from investment_research.modules.research.contracts import UnvalidatedEvidenceReference
from investment_research.modules.research.ports import AnswerGenerationProviderError
from scripts import sec_table_answer_trial as first
from scripts.evaluation_profiles import REPOSITORY_ROOT
from scripts.pdf_check_effort import EFFORTS, with_effort
from scripts.pdf_docling_trial import save
from scripts.pdf_table_answer_trial import CONTAINER_ROOT, digits

QUESTIONS = first.FOLDER / "questions-effort.json"
RESULTS = first.FOLDER / "results-effort.json"
# "cell" values are not asked. They only give further statements about one cell.
ANSWERED = ("tagged", "release", "text")
# Written before the run, see eval/sec-tables.md.
MORE_RIGHT = 4
MORE_SECONDS = 3.0

# Read by hand in the originals: group, file, block, question, amount, other amounts nearby.
MANUAL: tuple[tuple[str, str, int, str, float, tuple[str, ...]], ...] = (
    (
        "release",
        "sec-test-corpus/NBIS/6-K/0001104659-26-126238-2.html.bin",
        70,
        "what was the cost of revenues for the nine months ended September 30, 2025?",
        97.7e6,
        ("42.9", "219.7", "457.1"),
    ),
    (
        "release",
        "sec-test-corpus-expanded/MU/8-K/0000723125-26-000042-2.html.bin",
        94,
        "what was the GAAP net income in FQ1-26?",
        5240e6,
        ("47,211", "37,701", "45,895", "38,304", "5,478"),
    ),
    (
        "release",
        "sec-test-corpus-expanded/MU/8-K/0000723125-26-000042-2.html.bin",
        292,
        "what was the other non-operating income (expense), net, for the quarter ended "
        "December 3, 2026?",
        1422e6,
        ("42", "132"),
    ),
    (
        "release",
        "sec-test-corpus-expanded/AVGO/8-K/0001730168-26-000089-2.html.bin",
        459,
        "how much stock-based compensation expense was in selling, general and administrative for "
        "the fiscal quarter ended November 2, 2025?",
        502e6,
        ("459", "451", "1,877", "1,704"),
    ),
    (
        "release",
        "sec-holdout-v2/CAT/8-K/0000018230-26-000052-2.html.bin",
        1767,
        "what were the consolidated revenues of Financial Products for the nine months ended "
        "September 30, 2026?",
        2932e6,
        ("3,592", "660"),
    ),
    (
        "release",
        "sec-holdout-v2/CAT/8-K/0000018230-26-000052-2.html.bin",
        386,
        "what were the external sales and revenues of the Financial Products Segment for the third "
        "quarter of 2025?",
        1076e6,
        ("1,177", "1,028", "912", "722", "118", "130", "106"),
    ),
    (
        "text",
        "sec-holdout-v2/PG/10-Q/0000080424-26-000256-1.html.bin",
        1373,
        "what was the free cash flow for the three months ended September 30, 2026?",
        4.4e9,
        ("5.8",),
    ),
    (
        "text",
        "sec-test-corpus/NVDA/10-Q/0001045810-26-000101-1.html.bin",
        2336,
        "how high was Data Center revenue in the third quarter of fiscal year 2027?",
        107.6e9,
        ("2.4",),
    ),
    (
        "text",
        "sec-test-corpus-expanded/META/10-K/0001628280-26-003942-1.html.bin",
        1381,
        "by how much did the provision for income taxes increase in 2025 compared to 2024?",
        17.17e9,
        (),
    ),
    (
        "text",
        "sec-holdout-v2/PFE/8-K/0000078003-26-000139-2.html.bin",
        50,
        "what unfavorable impact of foreign exchange on revenues does the financial guidance for "
        "full-year 2027 reflect?",
        0.7e9,
        ("5.0",),
    ),
    (
        "text",
        "sec-test-corpus/AAPL/10-K/0000320193-26-000026-1.html.bin",
        2232,
        "how high were the lease costs associated with variable payments in 2026?",
        17.7e9,
        ("16.1", "13.8", "2.1", "2.0"),
    ),
    (
        "text",
        "sec-test-corpus-expanded/CRM/10-Q/0001108524-26-000260-1.html.bin",
        1640,
        "what was the interest income from marketable securities for the three months ended "
        "October 31, 2026?",
        81e6,
        ("139", "287", "457"),
    ),
)


def rank(*parts: object) -> str:
    """Order by another hash than the first trial, so that nobody chooses the questions."""
    return sha256("|".join(map(str, ("sec-check-effort-1", *parts))).encode()).hexdigest()


def provable(value: Mapping[str, Any]) -> bool:
    """Tell whether the labels state scale and year. Otherwise rejecting may be right."""
    right = first.claim_inputs(value).get("right")
    cell = right.evidence[0].table_cell if right else None
    return bool(cell and cell.unit and value["period"][-4:] in " ".join(cell.columns))


def document_questions(
    job: tuple[tuple[str, str, Path], frozenset[tuple[str, str]]],
) -> list[dict[str, Any]]:
    """Take two tagged rows that the first trial did not use, and the values read by hand."""
    (name, title, path), known = job
    content = path.read_bytes()
    blocks = first.published(content)
    passages = first.passages_of(name, blocks)

    def complete(question: dict[str, Any]) -> dict[str, Any]:
        chosen = first.chosen_passages(question["question"], question["ordinal"], passages)
        return {
            **question,
            "opening": {"ordinal": blocks[0].ordinal, "text": blocks[0].text},
            "passages": [
                {"blocks": each, "table": first.table_of(blocks, each[0]["ordinal"])}
                for each in chosen
            ],
        }

    used = {label for file, label in known if file == name}
    groups = ["tagged", "cell"]
    found = []
    values = first.tagged_values(name, title, content)
    for value in sorted(values, key=lambda each: rank(name, each["ordinal"])):
        if not groups:
            break
        if value["label"].lower() in used:
            continue
        question = complete(value)
        if provable(question):
            used.add(value["label"].lower())
            # Only the first value is asked.
            found.append({**question, "group": groups.pop(0)})
    return found + [
        complete(
            {
                "group": group,
                "file": name,
                "title": title,
                "ordinal": ordinal,
                "question": f"According to the {title}, {question}",
                "amount": amount,
                "others": [digits(each) for each in others],
                "claims": {},
            }
        )
        for group, file, ordinal, question, amount, others in MANUAL
        if file == name
    ]


def prepare() -> list[dict[str, Any]]:
    """Select the questions once. Later runs use the stored questions and passages."""
    if QUESTIONS.exists():
        return list(json.loads(QUESTIONS.read_bytes()))
    earlier = json.loads(first.QUESTIONS.read_bytes())
    known = frozenset((each["file"], each["label"].lower()) for each in earlier)
    with get_context("fork").Pool(6) as pool:
        jobs = [(original, known) for original in first.originals()]
        found = [
            each
            for document in pool.map(document_questions, jobs, chunksize=1)
            for each in document
        ]
    if sum(not each["claims"] for each in found) != len(MANUAL):
        raise ValueError("questions are missing")
    counts: Counter[str] = Counter()
    questions = []
    for each in sorted(found, key=lambda each: rank(each["file"], each["ordinal"])):
        counts[each["group"]] += 1
        questions.append({"id": f"{each['group']}-{counts[each['group']]}", **each})
    generator, evaluator = first.providers("not-a-key")
    try:
        for question in questions:
            first.fit(question, generator)
    finally:
        generator.close()
        evaluator.close()
    save(QUESTIONS, questions)
    return questions


def reserve_for(checks: Mapping[int, ContextualStatementSupportInput], effort: str) -> int:
    """Return the most that one check can cost. A token holds at least one byte."""
    size = sum(len(each.model_dump_json().encode()) for each in checks.values())
    return first.cost(
        OPENAI_STATEMENT_SUPPORT_ACCOUNTING_INPUT_OVERHEAD_UNITS + size,
        OPENAI_STATEMENT_SUPPORT_MAX_OUTPUT_TOKENS * len(checks) * EFFORTS[effort],
    )


def run(
    questions: Sequence[Mapping[str, Any]],
    generator: OpenAICitableUnitAnswerGenerator,
    evaluator: OpenAIStatementSupportEvaluator,
    store: Path,
) -> str:
    """Ask for every missing answer and check once. Return why the run ended."""
    ledger = first.Ledger(store)
    fixed = sha256(json.dumps(questions, sort_keys=True).encode()).hexdigest()
    settings = {"questions": fixed, "rules": HTML_TABLE_VERSION}
    if ledger.data.setdefault("settings", settings) != settings:
        raise ValueError("stored results belong to other questions or rules")
    lost = ledger.data.setdefault("lost", dict.fromkeys(EFFORTS, 0))
    evaluators = {effort: with_effort(evaluator, effort) for effort in EFFORTS}

    def check(name: str, effort: str, checks: dict[int, ContextualStatementSupportInput]) -> None:
        name = f"{name}:{effort}"
        reserved = reserve_for(checks, effort)
        if name in ledger.data["results"] or not ledger.reserve(reserved):
            return
        start = monotonic()
        try:
            result = evaluators[effort].evaluate_contextual_batch(checks)
        except StatementSupportProviderError as error:
            with ledger.lock:
                lost[effort] += 1
                save(store, ledger.data)
            ledger.fail(name, error)
            return
        used = first.cost(result.usage.input_units, result.usage.output_units)
        ledger.finish(
            name,
            reserved,
            used,
            {
                "supported": [result.judgments[each].decision.supported for each in sorted(checks)],
                "reasons": [result.judgments[each].diagnostic_reason for each in sorted(checks)],
                "tokens": [result.usage.input_units, result.usage.output_units],
                "micro_usd": used,
                "seconds": round(monotonic() - start, 2),
            },
        )

    def compare(name: str, checks: dict[int, ContextualStatementSupportInput]) -> None:
        # The second call may profit from a cache, so the order changes from check to check.
        for effort in sorted(EFFORTS, reverse=rank(name) < "8"):
            check(name, effort, checks)

    def answer(question: Mapping[str, Any]) -> None:
        name = f"{question['id']}:answer"
        request = first.request_for(question, "table")
        if name not in ledger.data["results"]:
            size = len(first.body_of(generator, request)) + 512
            reserved = first.cost(size, OPENAI_ANSWER_MAX_OUTPUT_TOKENS)
            if not ledger.reserve(reserved):
                return
            try:
                result = generator.generate(request)
            except AnswerGenerationProviderError as error:
                ledger.fail(name, error)
                return
            ledger.finish(
                name,
                reserved,
                first.cost(result.usage.input_units, result.usage.output_units),
                {
                    "coverage": result.answer.coverage_status.value,
                    "text": result.answer.rendered_text,
                    "statements": [
                        {
                            "text": each.text,
                            "evidence": [item.model_dump(mode="json") for item in each.evidence],
                        }
                        for each in result.answer.statements
                    ],
                    "missing": result.answer.missing_information,
                },
            )
        statements = ledger.data["results"][name]["statements"]
        if statements:
            compare(
                name,
                {
                    number: first.support_input(
                        question,
                        "table",
                        each["text"],
                        [
                            UnvalidatedEvidenceReference.model_validate_json(json.dumps(item))
                            for item in each["evidence"]
                        ],
                    )
                    for number, each in enumerate(statements)
                },
            )

    def task(job: tuple[Mapping[str, Any], str]) -> None:
        question, kind = job
        if kind:
            compare(f"{question['id']}:claim:{kind}", {0: first.claim_inputs(question)[kind]})
        else:
            answer(question)

    jobs = [(question, "") for question in questions if question["group"] in ANSWERED]
    jobs += [(question, kind) for question in questions for kind in first.claim_inputs(question)]
    with ThreadPoolExecutor(first.PARALLEL) as pool:
        list(pool.map(task, jobs))
    return ledger.stopped or "complete"


def shown_after(
    question: Mapping[str, Any], answer: Mapping[str, Any], supported: Sequence[bool]
) -> str:
    """Judge what the application would show, which is only what passed the check."""
    pairs = zip(answer["statements"], supported, strict=True)
    kept = [each for each, passed in pairs if passed]
    if not kept:
        return "rejected"
    return first.outcome(question, {**answer, "text": "", "statements": kept})


def summary(questions: Sequence[Mapping[str, Any]], ledger: Mapping[str, Any]) -> dict[str, Any]:
    """Count only what both efforts judged, without repeating document content."""
    results = ledger["results"]
    written: dict[str, Counter[str]] = defaultdict(Counter)
    shown: dict[str, Counter[str]] = defaultdict(Counter)
    accepted: dict[str, Counter[str]] = defaultdict(Counter)
    calls: dict[str, list[Mapping[str, Any]]] = {effort: [] for effort in EFFORTS}
    right, wrong = Counter[str](), Counter[str]()
    to_read, different = [], []
    incomplete = 0

    def both(name: str) -> dict[str, Any] | None:
        nonlocal incomplete
        pair = {effort: results.get(f"{name}:{effort}") for effort in EFFORTS}
        if None in pair.values():
            incomplete += 1
            return None
        for effort, each in pair.items():
            calls[effort].append(each)
        if len({tuple(each["supported"]) for each in pair.values()}) > 1:
            different.append(name)
        return pair

    for question in questions:
        for kind in first.claim_inputs(question):
            if pair := both(f"{question['id']}:claim:{kind}"):
                accepted[kind]["statements"] += 1
                for effort, each in pair.items():
                    accepted[kind][effort] += each["supported"][0]
                    (right if kind == "right" else wrong)[effort] += each["supported"][0]
        if question["group"] not in ANSWERED:
            continue
        name = f"{question['id']}:answer"
        answer = results.get(name)
        if answer is None:
            incomplete += 1
            continue
        found = first.outcome(question, answer)
        written[question["group"]][found] += 1
        if found not in ("right", "withheld"):
            to_read.append(name)
        if answer["statements"] and (pair := both(name)):
            for effort, each in pair.items():
                after = shown_after(question, answer, each["supported"])
                shown[f"{question['group']}, {effort}"][after] += 1
                right[effort] += after == "right"
                wrong[effort] += after not in ("right", "rejected", "withheld")
    report: dict[str, Any] = {
        "answers written by the model": {name: dict(each) for name, each in written.items()},
        "answers after the check": {name: dict(each) for name, each in shown.items()},
        "statements about one cell, accepted": {
            name: dict(each) for name, each in accepted.items()
        },
        "right accepted": {effort: right[effort] for effort in EFFORTS},
        "wrong accepted": {effort: wrong[effort] for effort in EFFORTS},
        "median seconds": {
            effort: median(each["seconds"] for each in found) if found else None
            for effort, found in calls.items()
        },
        "micro-USD for each check": {
            effort: round(sum(each["micro_usd"] for each in found) / len(found)) if found else None
            for effort, found in calls.items()
        },
        "checks above the output limit of the application": {
            effort: sum(
                each["tokens"][1]
                > OPENAI_STATEMENT_SUPPORT_MAX_OUTPUT_TOKENS * len(each["supported"])
                for each in found
            )
            for effort, found in calls.items()
        },
        "lost checks": ledger["lost"],
        "incomplete": incomplete,
        "to read": to_read,
        "judged differently": different,
        "calls": ledger["calls"],
        "cost_usd": ledger["spent"] / 1_000_000,
    }
    if not incomplete:
        seconds = report["median seconds"]
        rules = {
            "accepts no more wrong": wrong["medium"] <= wrong["low"],
            f"accepts at least {MORE_RIGHT} more right": right["medium"]
            >= right["low"] + MORE_RIGHT,
            f"takes at most {MORE_SECONDS:g} seconds longer": seconds["medium"]
            <= seconds["low"] + MORE_SECONDS,
            "loses no more checks": ledger["lost"]["medium"] <= ledger["lost"]["low"],
        }
        report["medium"] = {**rules, "is better": all(rules.values())}
    return report


def preview(questions: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Build every request without a call. The placeholder key is never sent."""
    generator, evaluator = first.providers("not-a-key")
    answers = [each for each in questions if each["group"] in ANSWERED]
    try:
        for question in answers:
            first.body_of(generator, first.request_for(question, "table"))
    finally:
        generator.close()
        evaluator.close()
    claimed = Counter(kind for question in questions for kind in first.claim_inputs(question))
    return {
        "questions": dict(Counter(each["group"] for each in questions)),
        "answers": len(answers),
        "statements about one cell": dict(claimed),
        "calls, at most": len(answers) + len(EFFORTS) * (len(answers) + claimed.total()),
        "rules": HTML_TABLE_VERSION,
        "model": first.MODEL.value,
        "limit_usd": first.BUDGET / 1_000_000,
        "questions_sha256": sha256(QUESTIONS.read_bytes()).hexdigest(),
    }


def container_command() -> list[str]:
    *command, _, live = first.container_command()
    return [*command, "scripts.sec_check_effort_trial", live]


def ask_luna() -> str:
    """Only inside the container. The key comes from the settings of the application."""
    from investment_research.settings import load_api_settings

    settings = load_api_settings(env_file=None)
    if settings.environment != "development":
        raise ValueError("local development only")
    os.umask(0o077)
    generator, evaluator = first.providers(
        settings.require_generation_provider().api_key.get_secret_value()
    )
    try:
        return run(json.loads(QUESTIONS.read_bytes()), generator, evaluator, RESULTS)
    finally:
        generator.close()
        evaluator.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="call Luna, which costs money")
    options = parser.parse_args()
    if options.live and REPOSITORY_ROOT == CONTAINER_ROOT:
        print(f"Run ended: {ask_luna()}")
        return
    questions = prepare()
    print(json.dumps(preview(questions), indent=1))
    if options.live:
        subprocess.run(
            container_command(), cwd=REPOSITORY_ROOT, stdin=subprocess.DEVNULL, check=True
        )
    if RESULTS.exists():
        print(json.dumps(summary(questions, json.loads(RESULTS.read_bytes())), indent=1))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f"SEC check trial stopped ({type(error).__name__}). No retry.")
