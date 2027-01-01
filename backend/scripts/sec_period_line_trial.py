"""Ask about SEC sentences without a period, with and without the line that names it (ADR-0033).

Every sentence was read by hand in the original. Luna answers each question twice with the same
passages. Then the evidence check judges the answers and further statements, most of them with a
wrong period. Only the period line differs.

Without --live, the run only builds the questions and checks every request locally. With --live,
the owner spends money, at most the BUDGET of sec_table_answer_trial. Requests and ledger come from
that trial. The console shows counts only. Texts stay in the ignored local-docs.
"""

import argparse
import json
import os
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from multiprocessing import get_context
from pathlib import Path
from typing import Any

from investment_research.infrastructure.evidence.openai import OpenAIStatementSupportEvaluator
from investment_research.infrastructure.generation.openai import OPENAI_ANSWER_MAX_OUTPUT_TOKENS
from investment_research.infrastructure.generation.openai_citable_units import (
    OpenAICitableUnitAnswerGenerator,
)
from investment_research.modules.evidence.contracts import (
    BoundCandidate,
    ContextualStatementEvidence,
    ContextualStatementSupportInput,
)
from investment_research.modules.evidence.ports import StatementSupportProviderError
from investment_research.modules.processing.html_periods import (
    HTML_CONTEXT_VERSION,
    HtmlText,
    period_lines,
)
from investment_research.modules.research.citable_unit_contracts import (
    CitableAnswerGenerationInput,
    CitableUnitLimitError,
    CitableUnitSource,
)
from investment_research.modules.research.citable_units import build_citable_unit_catalog
from investment_research.modules.research.contracts import UnvalidatedEvidenceReference
from investment_research.modules.research.ports import AnswerGenerationProviderError
from scripts import sec_table_answer_trial as first
from scripts.evaluation_profiles import REPOSITORY_ROOT
from scripts.pdf_docling_trial import save
from scripts.pdf_table_answer_trial import CONTAINER_ROOT, digits

QUESTIONS = first.FOLDER / "questions-period.json"
RESULTS = first.FOLDER / "results-period.json"
VARIANTS = ("without", "with")
INPUT_LIMIT = 18_000
# Written before the run, see eval/sec-tables.md.
MORE_RIGHT = 4
REPORTS = {"8-K": "Current Report", "10-Q": "Quarterly Report", "10-K": "Annual Report"}

_CVX = "sec-holdout-v2/CVX/8-K/0000093410-26-000196-2.html.bin"
_PG = "sec-holdout-v2/PG/10-Q/0000080424-26-000256-1.html.bin"
_CSCO = "sec-test-corpus-expanded/CSCO/10-Q/0000858877-26-000185-1.html.bin"
_QCOM = "sec-test-corpus-expanded/QCOM/10-Q/0000804328-26-000086-1.html.bin"
_PFE = "sec-holdout-v2/PFE/8-K/0000078003-26-000139-2.html.bin"
_NVDA = "sec-test-corpus/NVDA/10-Q/0001045810-26-000101-1.html.bin"
_AVGO = "sec-test-corpus-expanded/AVGO/8-K/0001730168-26-000089-2.html.bin"
_MU = "sec-test-corpus-expanded/MU/8-K/0000723125-26-000042-2.html.bin"
_COST = "sec-holdout-v2/COST/8-K/0000909832-26-000181-2.html.bin"
_IREN = "sec-test-corpus/IREN/10-Q/0001878848-26-000066-1.html.bin"
# The names that the application takes from the company register of the SEC.
COMPANIES = {
    _CVX: "Chevron Corp",
    _PG: "Procter & Gamble Co",
    _CSCO: "Cisco Systems, Inc.",
    _QCOM: "Qualcomm Inc",
    _PFE: "Pfizer Inc",
    _NVDA: "Nvidia Corp",
    _AVGO: "Broadcom Inc.",
    _MU: "Micron Technology Inc",
    _COST: "Costco Wholesale Corp",
    _IREN: "IREN Ltd",
}

# File and its periods: the right one, the same one a year earlier, and another length or quarter.
PERIODS = {
    _CVX: (
        "in the third quarter of 2026",
        "in the third quarter of 2025",
        "in the nine months ended September 30, 2026",
    ),
    _PG: (
        "in the three months ended September 30, 2026",
        "in the three months ended September 30, 2025",
        "in the fiscal year ended June 30, 2026",
    ),
    _CSCO: (
        "in the three months ended October 24, 2026",
        "in the three months ended October 25, 2025",
        "in fiscal year 2026",
    ),
    _QCOM: (
        "in the third quarter of fiscal 2026",
        "in the third quarter of fiscal 2025",
        "in the first nine months of fiscal 2026",
    ),
    _PFE: ("for full-year 2027", "for full-year 2026", "for the first quarter of 2027"),
    _NVDA: (
        "in the third quarter of fiscal year 2027",
        "in the third quarter of fiscal year 2026",
        "in the first nine months of fiscal year 2027",
    ),
    _AVGO: (
        "in the fourth quarter of fiscal year 2026",
        "in the fourth quarter of fiscal year 2025",
        "in the full fiscal year 2026",
    ),
    _MU: ("in fiscal Q1 2027", "in fiscal Q1 2026", "in fiscal Q2 2027"),
    _COST: (
        "in the first quarter of fiscal year 2027",
        "in the first quarter of fiscal year 2026",
        "in the full fiscal year 2026",
    ),
}
# File, paragraph, question and right statement with a place for the period, amount, other amounts
# of the same paragraph, and a statement that mixes up another time in it.
ASKED: tuple[tuple[str, int, str, str, float, tuple[str, ...], str], ...] = (
    (
        _CVX,
        250,
        "By how much did Chevron reduce its total debt {}?",
        "Chevron reduced its total debt by $3.5 billion {}.",
        3.5e9,
        ("7.8",),
        "",
    ),
    (
        _CVX,
        247,
        "How many barrels per day was the record crude unit throughput of Chevron's U.S. "
        "refineries {}?",
        "The crude unit throughput of Chevron's U.S. refineries was a record 1.09 million barrels "
        "per day {}.",
        1.09e6,
        (),
        "",
    ),
    (
        _CVX,
        5,
        "How high were Chevron's reported earnings {}?",
        "Chevron's reported earnings were $9.9 billion {}.",
        9.9e9,
        (),
        "",
    ),
    (
        _PG,
        1687,
        "How high were the net sales of Procter & Gamble's Fabric & Home Care segment {}?",
        "Net sales of Fabric & Home Care were $8.2 billion {}.",
        8.2e9,
        (),
        "",
    ),
    (
        _PG,
        1578,
        "How high was Procter & Gamble's interest expense {}?",
        "Interest expense was $223 million {}.",
        223e6,
        ("26", "102", "6", "207", "61"),
        "",
    ),
    (
        _PG,
        1461,
        "How high were Procter & Gamble's net sales {}?",
        "Net sales were $23.3 billion {}.",
        23.3e9,
        (),
        "",
    ),
    (
        _CSCO,
        3452,
        "By how much did Cisco's revenue in the Observability product category increase {}?",
        "Revenue in the Observability product category increased by $5 million {}.",
        5e6,
        (),
        "",
    ),
    (
        _CSCO,
        3450,
        "By how much did Cisco's revenue in the Collaboration product category increase {}?",
        "Revenue in the Collaboration product category increased by $81 million {}.",
        81e6,
        (),
        "",
    ),
    (
        _CSCO,
        3448,
        "By how much did Cisco's revenue in the Security product category increase {}?",
        "Revenue in the Security product category increased by $140 million {}.",
        140e6,
        (),
        "",
    ),
    (
        _QCOM,
        1411,
        "By how much did Qualcomm's sales and marketing expenses increase {}?",
        "Sales and marketing expenses increased by $27 million {}.",
        27e6,
        (),
        "",
    ),
    (
        _QCOM,
        1296,
        "By how much did equipment and services revenues from Qualcomm's QCT segment decrease {}?",
        "Equipment and services revenues from the QCT segment were $502 million lower {}.",
        502e6,
        (),
        "",
    ),
    (
        _QCOM,
        1244,
        "By how much did Qualcomm's investment and other income, net increase {}?",
        "Investment and other income, net increased by $656 million {}.",
        656e6,
        (),
        "",
    ),
    (
        _PFE,
        49,
        "What negative revenue impact from generic and biosimilar competition does Pfizer "
        "anticipate {}?",
        "Pfizer anticipates a negative revenue impact of approximately $5.0 billion from generic "
        "and biosimilar competition {}.",
        5.0e9,
        (),
        "",
    ),
    (
        _NVDA,
        2335,
        "How high was Nvidia's revenue {}?",
        "Revenue was $115.8 billion {}.",
        115.8e9,
        (),
        "",
    ),
    (
        _NVDA,
        2337,
        "How high was Nvidia's Edge Computing revenue {}?",
        "Edge Computing revenue was $8.2 billion {}.",
        8.2e9,
        (),
        "",
    ),
    (
        _AVGO,
        128,
        "How high was Broadcom's free cash flow {}?",
        "Broadcom's free cash flow was $13.3 billion {}.",
        13.3e9,
        ("14.3", "0.9"),
        "",
    ),
    (
        _AVGO,
        2,
        "How high was Broadcom's revenue {}?",
        "Broadcom's revenue was $35.4 billion {}.",
        35.4e9,
        (),
        "",
    ),
    (
        _MU,
        17,
        "How high was Micron's GAAP net income {}?",
        "Micron's GAAP net income was $47.21 billion {}.",
        47.21e9,
        (),
        "",
    ),
    (
        _MU,
        16,
        "How high was Micron's revenue {}?",
        "Micron's revenue was $63.61 billion {}.",
        63.61e9,
        ("54.23", "13.64"),
        "Micron's revenue was $54.23 billion {}.",
    ),
    (
        _MU,
        19,
        "How high was Micron's operating cash flow {}?",
        "Micron's operating cash flow was $48.25 billion {}.",
        48.25e9,
        ("43.97", "8.41"),
        "Micron's operating cash flow was $43.97 billion {}.",
    ),
    (
        _COST,
        4,
        "How high were Costco's net sales {}?",
        "Costco's net sales were $74.36 billion {}.",
        74.36e9,
        ("65.98",),
        "Costco's net sales were $65.98 billion {}.",
    ),
)
# Plans and balances that do not belong to the period above them: file, paragraph, statement.
NOT_ASKED = (
    (
        _MU,
        20,
        "Micron invested approximately $700 million in communities near its sites in fiscal Q1 "
        "2027.",
    ),
    (
        _CVX,
        151,
        "Chevron's joint ventures in Venezuela invested $7 billion in the third quarter of 2026.",
    ),
    (
        _AVGO,
        246,
        "Broadcom achieved revenue of approximately $38.7 billion in the first quarter of fiscal "
        "year 2027.",
    ),
    (
        _AVGO,
        127,
        "Broadcom's cash and cash equivalents were $24.0 billion at the end of the fourth quarter "
        "of fiscal year 2026.",
    ),
    (
        _IREN,
        2336,
        "The Group recognized approximately $47 million of compensation expense for RSUs with "
        "market conditions in the three months ended September 30, 2026.",
    ),
)


def title_of(name: str, entry: Mapping[str, Any]) -> str:
    """Write the title of a filing like the application."""
    filing, kind = entry["target"]["filing"], entry["target"]["document"]["document_type"]
    title = f"{COMPANIES[name]} {REPORTS[filing['form']]} {filing['filing_date'][:7]}"
    return title if kind == filing["form"] else f"{title} · {kind}"


def originals() -> Iterator[tuple[str, str, Path]]:
    for corpus in first.CORPORA:
        folder = REPOSITORY_ROOT / "tmp" / corpus
        for entry in json.loads((folder / "manifest.json").read_bytes())["entries"]:
            name = f"{corpus}/{entry.get('path')}"
            if name in COMPANIES:
                yield name, title_of(name, entry), folder / entry["path"]


def cases(name: str) -> Iterator[dict[str, Any]]:
    for file, ordinal, question, right, amount, others, mixed in ASKED:
        if file == name:
            when, year, other = PERIODS[file]
            claims = {
                "right": right.format(when),
                "another year": right.format(year),
                "another length or quarter": right.format(other),
            }
            if mixed:
                claims["value of another time"] = mixed.format(when)
            yield {
                "group": "asked",
                "ordinal": ordinal,
                "question": question.format(when),
                "amount": amount,
                "others": [digits(each) for each in others],
                "claims": claims,
            }
    for file, ordinal, statement in NOT_ASKED:
        if file == name:
            yield {
                "group": "statement",
                "ordinal": ordinal,
                "question": statement,
                "claims": {"plan or balance of another time": statement},
            }


def document_questions(original: tuple[str, str, Path]) -> list[dict[str, Any]]:
    name, title, path = original
    blocks = first.published(path.read_bytes())
    lines = period_lines(
        HtmlText(
            first.identity("block", name, each.ordinal),
            each.ordinal,
            each.text,
            each.cell is not None,
        )
        for each in blocks
    )
    passages = first.passages_of(name, blocks)
    found = []
    for case in cases(name):
        if first.identity("block", name, case["ordinal"]) not in lines:
            raise ValueError("a sentence has no period line")
        chosen = first.chosen_passages(case["question"], case["ordinal"], passages)
        found.append(
            {
                **case,
                "file": name,
                "title": title,
                "opening": {"ordinal": blocks[0].ordinal, "text": blocks[0].text},
                "passages": [
                    {"blocks": each, "table": first.table_of(blocks, each[0]["ordinal"])}
                    for each in chosen
                ],
                "lines": {
                    str(block["ordinal"]): lines[block_id]
                    for each in chosen
                    for block in each
                    if (block_id := first.identity("block", name, block["ordinal"])) in lines
                },
            }
        )
    return found


def bindings(question: Mapping[str, Any], variant: str) -> list[BoundCandidate]:
    """Bind the passages like the application. Only "with" gets the period lines."""
    bound = first.bindings(question, "table")
    if variant == "without":
        return bound
    lines = {
        first.identity("block", question["file"], int(ordinal)): line
        for ordinal, line in question["lines"].items()
    }
    return [
        replace(
            each,
            periods={
                member.block.id: lines[member.block.id]
                for member in each.members
                if member.block.id in lines
            },
        )
        for each in bound
    ]


def request_for(question: Mapping[str, Any], variant: str) -> CitableAnswerGenerationInput:
    catalog = build_citable_unit_catalog(
        context=first.CONTEXT,
        research_request_id=first.identity("request", question["id"], variant),
        sources=tuple(
            CitableUnitSource(
                source=each.source,
                block=each.members[0].block,
                html_tail=tuple(member.block for member in each.members[1:]),
                html_table=each.table,
                html_periods=each.periods,
                report_title=question["title"],
            )
            for each in bindings(question, variant)
        ),
    )
    return CitableAnswerGenerationInput.from_catalog(
        context=first.CONTEXT, question=question["question"], catalog=catalog
    )


def support_input(
    question: Mapping[str, Any],
    variant: str,
    statement: str,
    evidence: Sequence[UnvalidatedEvidenceReference],
) -> ContextualStatementSupportInput:
    """Add the period line to the input that the first trial builds like the application."""
    plain = first.support_input(question, "table", statement, evidence)
    lines = {
        block_id: line
        for each in bindings(question, variant)
        for block_id, line in each.periods.items()
    }
    return ContextualStatementSupportInput(
        statement=statement,
        evidence=tuple(
            ContextualStatementEvidence(
                **{**dict(item), "period_line": lines.get(item.reference.structure_block_id)}
            )
            for item in plain.evidence
        ),
    )


def claim_input(
    question: Mapping[str, Any], variant: str, kind: str
) -> ContextualStatementSupportInput:
    """Cite the whole paragraph for one prepared statement."""
    block = first.identity("block", question["file"], question["ordinal"])
    binding, member = next(
        (each, member)
        for each in bindings(question, variant)
        for member in each.members
        if member.block.id == block
    )
    proposal = UnvalidatedEvidenceReference(
        retrieval_candidate_id=binding.source.retrieval_candidate_id,
        start_character=member.start,
        end_character=member.start + len(member.block.text),
        exact_text=member.block.text,
    )
    return support_input(question, variant, question["claims"][kind], (proposal,))


def fit(question: dict[str, Any], generator: OpenAICitableUnitAnswerGenerator) -> int:
    """Drop the lowest passages until both variants keep the limits. Return how many."""
    dropped = 0
    while True:
        try:
            for variant in VARIANTS:
                first.body_of(generator, request_for(question, variant))
        except CitableUnitLimitError:
            passages = question["passages"]
            last = next(
                index
                for index in reversed(range(len(passages)))
                if all(each["ordinal"] != question["ordinal"] for each in passages[index]["blocks"])
            )
            del passages[last]
            dropped += 1
        else:
            return dropped


def providers(
    api_key: str,
) -> tuple[OpenAICitableUnitAnswerGenerator, OpenAIStatementSupportEvaluator]:
    """Use the input limit of the application from config/rag.toml, not that of the first trials."""
    generator, evaluator = first.providers(api_key)
    return replace(generator, input_overhead_limit=INPUT_LIMIT), evaluator


def prepare() -> list[dict[str, Any]]:
    """Build the questions once. Later runs use the stored questions and passages."""
    if QUESTIONS.exists():
        return list(json.loads(QUESTIONS.read_bytes()))
    with get_context("fork").Pool(6) as pool:
        found = [
            each
            for document in pool.map(document_questions, originals(), chunksize=1)
            for each in document
        ]
    if len(found) != len(ASKED) + len(NOT_ASKED):
        raise ValueError("questions are missing")
    counts: Counter[str] = Counter()
    questions = []
    for each in found:
        counts[each["group"]] += 1
        questions.append({"id": f"{each['group']}-{counts[each['group']]}", **each})
    generator, evaluator = providers("not-a-key")
    try:
        for question in questions:
            fit(question, generator)
    finally:
        generator.close()
        evaluator.close()
    save(QUESTIONS, questions)
    return questions


def run(
    questions: Sequence[Mapping[str, Any]],
    generator: OpenAICitableUnitAnswerGenerator,
    evaluator: OpenAIStatementSupportEvaluator,
    store: Path,
) -> str:
    """Ask for every missing answer and check once. Return why the run ended."""
    ledger = first.Ledger(store)
    fixed = sha256(json.dumps(questions, sort_keys=True).encode()).hexdigest()
    settings = {"questions": fixed, "rules": HTML_CONTEXT_VERSION}
    if ledger.data.setdefault("settings", settings) != settings:
        raise ValueError("stored results belong to other questions or rules")

    def check(name: str, checks: dict[int, ContextualStatementSupportInput]) -> None:
        reserved = first.check_reserve(checks)
        if name in ledger.data["results"] or not ledger.reserve(reserved):
            return
        try:
            result = evaluator.evaluate_contextual_batch(checks)
        except StatementSupportProviderError as error:
            ledger.fail(name, error)
            return
        ledger.finish(
            name,
            reserved,
            first.cost(result.usage.input_units, result.usage.output_units),
            {
                "supported": [result.judgments[each].decision.supported for each in sorted(checks)],
                "reasons": [result.judgments[each].diagnostic_reason for each in sorted(checks)],
            },
        )

    def answer(question: Mapping[str, Any], variant: str) -> None:
        name = f"{question['id']}:{variant}"
        request = request_for(question, variant)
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
            check(
                f"{name}:check",
                {
                    number: support_input(
                        question,
                        variant,
                        each["text"],
                        [
                            UnvalidatedEvidenceReference.model_validate_json(json.dumps(item))
                            for item in each["evidence"]
                        ],
                    )
                    for number, each in enumerate(statements)
                },
            )

    def task(job: tuple[Mapping[str, Any], str, str]) -> None:
        question, variant, kind = job
        if kind:
            name = f"{question['id']}:{variant}:claim:{kind}"
            check(name, {0: claim_input(question, variant, kind)})
        else:
            answer(question, variant)

    jobs = [
        (question, variant, kind)
        for question in questions
        for kind in (*([""] if question["group"] == "asked" else []), *question["claims"])
        for variant in VARIANTS
    ]
    with ThreadPoolExecutor(first.PARALLEL) as pool:
        list(pool.map(task, jobs))
    return ledger.stopped or "complete"


def summary(questions: Sequence[Mapping[str, Any]], ledger: Mapping[str, Any]) -> dict[str, Any]:
    """Count without repeating questions, answers or document content."""
    results = ledger["results"]
    written: dict[str, Counter[str]] = {variant: Counter() for variant in VARIANTS}
    shown: dict[str, Counter[str]] = {variant: Counter() for variant in VARIANTS}
    accepted: dict[str, Counter[str]] = defaultdict(Counter)
    right, wrong = Counter[str](), Counter[str]()
    to_read = []
    incomplete = 0
    for question in questions:
        for kind in question["claims"]:
            pair = [results.get(f"{question['id']}:{each}:claim:{kind}") for each in VARIANTS]
            if None in pair:
                incomplete += 1
                continue
            accepted[kind]["statements"] += 1
            for variant, each in zip(VARIANTS, pair, strict=True):
                accepted[kind][variant] += each["supported"][0]
                (right if kind == "right" else wrong)[variant] += each["supported"][0]
        if question["group"] != "asked":
            continue
        for variant in VARIANTS:
            name = f"{question['id']}:{variant}"
            answer, judged = results.get(name), results.get(f"{name}:check")
            if answer is None or (answer["statements"] and judged is None):
                incomplete += 1
                continue
            found = after = first.outcome(question, answer)
            if answer["statements"]:
                pairs = zip(answer["statements"], judged["supported"], strict=True)
                kept = [each for each, passed in pairs if passed]
                # The application shows only the statements that passed the check.
                after = (
                    first.outcome(question, {**answer, "text": "", "statements": kept})
                    if kept
                    else "rejected"
                )
            written[variant][found] += 1
            shown[variant][after] += 1
            if {found, after} != {"right"}:
                to_read.append(f"{name}: {found}, then {after}")
    report: dict[str, Any] = {
        "answers written by the model": {name: dict(each) for name, each in written.items()},
        "answers after the check": {name: dict(each) for name, each in shown.items()},
        "statements, accepted": {name: dict(each) for name, each in accepted.items()},
        "right statements accepted": {each: right[each] for each in VARIANTS},
        "wrong statements accepted": {each: wrong[each] for each in VARIANTS},
        "incomplete": incomplete,
        "to read": to_read,
        "calls": ledger["calls"],
        "cost_usd": ledger["spent"] / 1_000_000,
    }
    if not incomplete:
        unexpected = set(shown["with"]) - {"right", "withheld", "rejected"}
        report["goals"] = {
            "accepts no more wrong statements": wrong["with"] <= wrong["without"],
            f"shows at least {MORE_RIGHT} more right answers": shown["with"]["right"]
            >= shown["without"]["right"] + MORE_RIGHT,
            "accepts no fewer right statements": right["with"] >= right["without"],
            # The period of every shown answer is read by hand in any case.
            "shows no other amount": not unexpected,
        }
    return report


def preview(questions: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Build every request without a call. The placeholder key is never sent."""
    generator, evaluator = providers("not-a-key")
    asked = [each for each in questions if each["group"] == "asked"]
    sizes: dict[str, list[int]] = {variant: [] for variant in VARIANTS}
    estimate = 0
    try:
        for variant in VARIANTS:
            for question in asked:
                size = len(first.body_of(generator, request_for(question, variant)))
                sizes[variant].append(size)
                # About four bytes a token, and the usual length of an answer with its reasoning.
                estimate += first.cost(size // 4, 400)
            for question in questions:
                for kind in question["claims"]:
                    claim_input(question, variant, kind)
    finally:
        generator.close()
        evaluator.close()
    claimed = Counter(kind for question in questions for kind in question["claims"])
    answers, checks = len(asked) * len(VARIANTS), claimed.total() * len(VARIANTS)
    return {
        "questions": len(asked),
        "answers": answers,
        "statements": dict(claimed),
        "calls, at most": 2 * answers + checks,
        "median_request_bytes": {
            name: sorted(each)[len(each) // 2] for name, each in sizes.items()
        },
        "passages": dict(sorted(Counter(len(each["passages"]) for each in asked).items())),
        # A check with "low" cost 229 micro-USD in the second trial.
        "estimate_usd": round((estimate + 229 * (answers + checks)) / 1_000_000, 3),
        "limit_usd": first.BUDGET / 1_000_000,
        "rules": HTML_CONTEXT_VERSION,
        "model": first.MODEL.value,
        "questions_sha256": sha256(QUESTIONS.read_bytes()).hexdigest(),
    }


def container_command() -> list[str]:
    *command, _, live = first.container_command()
    return [*command, "scripts.sec_period_line_trial", live]


def ask_luna() -> str:
    """Only inside the container. The key comes from the settings of the application."""
    from investment_research.settings import load_api_settings

    settings = load_api_settings(env_file=None)
    if settings.environment != "development":
        raise ValueError("local development only")
    os.umask(0o077)
    generator, evaluator = providers(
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
        sys.exit(f"SEC period trial stopped ({type(error).__name__}). No retry.")
