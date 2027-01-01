"""Ask Luna for values of SEC tables, with and without the row, column and unit of each value.

Without --live, the run only selects the questions and checks every request locally. It needs
no network and no credentials. With --live, the owner spends money, at most BUDGET. Prompts,
source units, evidence check and model are those of the application. Both variants get the same
passages of public filings, so the search is not part of this trial. The console shows counts only.
Texts stay in the ignored local-docs.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from hashlib import sha256
from html.parser import HTMLParser
from multiprocessing import get_context
from pathlib import Path
from threading import Lock
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from investment_research.infrastructure.evidence.openai import (
    OPENAI_STATEMENT_SUPPORT_ACCOUNTING_INPUT_OVERHEAD_UNITS,
    OPENAI_STATEMENT_SUPPORT_MAX_OUTPUT_TOKENS,
    OpenAIStatementSupportEvaluator,
    create_openai_statement_support_evaluator,
)
from investment_research.infrastructure.evidence.sec_tables import TABLE_CELL_LIMIT
from investment_research.infrastructure.generation.openai import OPENAI_ANSWER_MAX_OUTPUT_TOKENS
from investment_research.infrastructure.generation.openai_citable_units import (
    OpenAICitableUnitAnswerGenerator,
    create_openai_citable_unit_answer_generator,
)
from investment_research.infrastructure.openai_models import RESEARCH_MODEL_PRICES
from investment_research.infrastructure.parsing.sec_html import TextBlock, extract_html
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.evidence.contracts import (
    M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION,
    BoundCandidate,
    BoundMember,
    ContextualStatementEvidence,
    ContextualStatementSupportInput,
    OriginalSupportContext,
    TableCellContext,
)
from investment_research.modules.evidence.ports import StatementSupportProviderError
from investment_research.modules.evidence.support_context import original_attribution_prefix_range
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.chunk_layout import LayoutBlock, pack_segments
from investment_research.modules.processing.domain import StructureBlock, StructureBlockType
from investment_research.modules.processing.html_tables import (
    HTML_TABLE_TITLE_BLOCKS,
    HtmlCell,
    HtmlTable,
    read_html_table,
    text_above,
)
from investment_research.modules.research.citable_unit_contracts import (
    CitableAnswerGenerationInput,
    CitableUnitLimitError,
    CitableUnitSource,
)
from investment_research.modules.research.citable_units import build_citable_unit_catalog
from investment_research.modules.research.contracts import (
    CanonicalCandidateSource,
    ResearchModel,
    UnvalidatedEvidenceReference,
)
from investment_research.modules.research.domain import CoverageStatus
from investment_research.modules.research.ports import (
    AnswerGenerationProviderConfigurationError,
    AnswerGenerationProviderError,
)
from scripts.evaluation_profiles import DEFAULT_PROFILE, REPOSITORY_ROOT
from scripts.evaluation_workflow import docker_command
from scripts.pdf_docling_trial import save
from scripts.pdf_ocr_trial import LOCAL
from scripts.pdf_table_answer_trial import CONTAINER_ROOT, amounts, digits

FOLDER = LOCAL / "sec-table-answers"
QUESTIONS = FOLDER / "questions.json"
ANSWERS = FOLDER / "answers.json"
CORPORA = ("sec-test-corpus", "sec-test-corpus-expanded", "sec-holdout-v2")
MODEL = ResearchModel.LUNA_6
PRICE = RESEARCH_MODEL_PRICES[MODEL]
# Micro-USD for all runs together, by the prices in the application. A bill was once about 1.5
# times as high, so this keeps it below the 0.75 USD that the owner may approve.
BUDGET = 500_000
MAX_FAILURES = 5
PARALLEL = 3
# "text" is the input before ADR-0032, "table" the one with row, column and unit.
VARIANTS = ("text", "table")
TAGGED = 24
# The application gives at most eight passages to the model.
PASSAGES = 8
CONTEXT = WorkspaceContext(
    user_id=uuid5(NAMESPACE_URL, "sec-table-answers:user"),
    workspace_id=uuid5(NAMESPACE_URL, "sec-table-answers:workspace"),
)
_WORD = re.compile(r"[a-z]{3,}|\d{4}")
_COMMON = frozenset({"the", "and", "for", "was", "what", "with", "its", "from", "were", "how"})
_MONTHS = {3: "three months", 6: "six months", 9: "nine months", 12: "twelve months"}
_SCALES = {"thousand": 3, "million": 6, "billion": 9, "trillion": 12}
_SAID = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(thousand|million|billion|trillion)?", re.IGNORECASE)


def rank(*parts: object) -> str:
    """Order by a hash, so that nobody chooses the questions."""
    return sha256("|".join(map(str, ("sec-table-answers-1", *parts))).encode()).hexdigest()


def identity(*parts: object) -> UUID:
    return uuid5(NAMESPACE_URL, "|".join(map(str, ("sec-table-answers", *parts))))


class TaggedNumbers(HTMLParser):
    """Read the period and scale that the issuer attached to the numbers in table cells."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.place = [0, 0, 0]
        self.in_cell = False
        self.facts: dict[tuple[int, ...], list[dict[str, str | None]]] = defaultdict(list)
        self.contexts: dict[str, dict[str, str]] = {}
        self.current = ""
        self.field = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "table":
            self.place = [self.place[0] + 1, 0, 0]
        elif tag == "tr":
            self.place = [self.place[0], self.place[1] + 1, 0]
        elif tag in ("td", "th"):
            self.place[2] += 1
            self.in_cell = True
        elif tag == "ix:nonfraction" and self.in_cell:
            self.facts[tuple(self.place)].append(values)
        elif tag == "xbrli:context":
            self.current = values.get("id") or ""
            self.contexts[self.current] = {}
        elif tag == "xbrldi:explicitmember" and self.current:
            self.contexts[self.current]["member"] = "yes"
        elif tag in ("xbrli:startdate", "xbrli:enddate", "xbrli:instant"):
            self.field = tag[6:]

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th"):
            self.in_cell = False
        if tag.startswith("xbrli:"):
            self.field = ""

    def handle_data(self, data: str) -> None:
        if self.field and self.current:
            self.contexts[self.current][self.field] = data.strip()


def written(day: str) -> str:
    value = date.fromisoformat(day)
    return f"{value:%B} {value.day}, {value.year}"


def period_of(context: Mapping[str, str]) -> str | None:
    """Put the period of the issuer into words."""
    if "instant" in context:
        return f"as of {written(context['instant'])}"
    if not {"startdate", "enddate"} <= context.keys():
        return None
    end = date.fromisoformat(context["enddate"])
    days = (end - date.fromisoformat(context["startdate"])).days + 1
    months = round(days / 30.4)
    length = _MONTHS.get(months) if abs(days / 30.4 - months) < 0.2 else None
    return f"for the {length or f'{round(days / 7)} weeks'} ended {written(context['enddate'])}"


def published(content: bytes) -> list[TextBlock]:
    found = extract_html(content)
    withheld = set(found.withheld_ordinals)
    return [block for block in found.blocks if block.ordinal not in withheld]


def label_of(row: Sequence[TextBlock]) -> str:
    first = row[0].text if row else ""
    return re.sub(r"[\u2070\u00b9\u00b2\u00b3\u2074-\u2079]+|\s*\(\d\)", "", first).strip(" :")


def tagged_values(name: str, title: str, content: bytes) -> list[dict[str, Any]]:
    """Return values of one filing with exactly one right answer according to its own tags."""
    reader = TaggedNumbers()
    reader.feed(content.decode("utf-8", "replace"))
    rows: dict[tuple[int, int], list[TextBlock]] = defaultdict(list)
    for block in published(content):
        if block.cell:
            rows[block.cell[0], block.cell[1]].append(block)
    meanings: dict[tuple[str, str], set[str]] = defaultdict(set)
    amounts_of: dict[str, set[str]] = defaultdict(set)
    found = []
    for place, row in rows.items():
        label = label_of(row)
        for block in row[1:]:
            facts = reader.facts.get(block.cell or (), [])
            if len(facts) != 1:
                continue
            context = reader.contexts.get(facts[0].get("contextref") or "", {})
            period, value = period_of(context), digits(block.text)
            if period is None or not value:
                continue
            meanings[label.lower(), period].add(value)
            amounts_of[label.lower()].add(value)
            found.append((place, label, block, facts[0], context, period, value))
    result = []
    for place, label, block, fact, context, period, value in found:
        unit = (fact.get("unitref") or "").lower()
        scale = int(fact.get("scale") or 0)
        others = (
            amounts_of[label.lower()] | amounts(" ".join(b.text for b in rows[place][1:]))
        ) - {value}
        question = (
            f'According to the {title}, what was "{label}" {period}? '
            "State the amount with its scale."
        )
        if (
            len(label.split()) < 2
            or len(label) > 90
            or "member" in context
            or fact.get("sign")
            or "(" in block.text
            or "usd" not in unit
            or "share" in unit
            or scale not in (3, 6)
            or len(value) < 3
            or len(meanings[label.lower(), period]) > 1
            or not others
            or value in amounts(question)
        ):
            continue
        result.append(
            {
                "group": "tagged",
                "file": name,
                "title": title,
                "ordinal": block.ordinal,
                "label": label,
                "period": period,
                "question": question,
                "value": value,
                "amount": float(block.text.replace(",", "").strip("$ ")) * 10**scale,
                "scale": scale,
                "others": sorted(each for each in others if len(each) > 1),
                "claims": claims(title, label, block.text, scale, period, place, found),
                "rank": rank(name, block.ordinal),
            }
        )
    return result


def claims(
    title: str,
    label: str,
    shown: str,
    scale: int,
    period: str,
    place: tuple[int, int],
    found: Sequence[tuple[Any, ...]],
) -> dict[str, str]:
    """Write one right and up to three wrong statements about the same cell."""

    def statement(name: str, when: str, power: int) -> str:
        unit = next(word for word, each in _SCALES.items() if each == power)
        return f"{title}: {name} was ${shown.strip('$ ')} {unit} {when}."

    result = {
        "right": statement(label, period, scale),
        "wrong scale": statement(label, period, scale + 3),
    }
    value = digits(shown)
    for other_place, other_label, _, _, _, other_period, other_value in found:
        if other_value == value:
            continue
        if other_place == place and other_period != period:
            result.setdefault("wrong period", statement(label, other_period, scale))
        near = other_place[0] == place[0] and 0 < abs(other_place[1] - place[1]) <= 4
        if near and other_period == period and other_label.lower() != label.lower() and other_label:
            result.setdefault("wrong row", statement(other_label, period, scale))
    return result


def originals() -> Iterator[tuple[str, str, Path]]:
    for corpus in CORPORA:
        folder = REPOSITORY_ROOT / "tmp" / corpus
        for entry in json.loads((folder / "manifest.json").read_bytes())["entries"]:
            if "path" in entry and entry["status"].startswith("SUCCESS"):
                filing = entry["target"]["filing"]
                kind = entry["target"]["document"]["document_type"]
                title = f"{entry['ticker']} {filing['form']} {filing['report_date']}"
                if kind != filing["form"]:
                    title += f" {kind}"
                yield f"{corpus}/{entry['path']}", title, folder / entry["path"]


# Read by hand in the originals, because these documents carry no tags or the value stands in a
# sentence: group, file, label of the row, text of the cell or number of the paragraph, question,
# amount and other amounts of the same row or sentence.
_CAT = "sec-holdout-v2/CAT/8-K/0000018230-26-000052-2.html.bin"
_CVX = "sec-holdout-v2/CVX/8-K/0000093410-26-000196-2.html.bin"
_NBIS = "sec-test-corpus/NBIS/6-K/0001104659-26-126238-"
_MU = "sec-test-corpus-expanded/MU/"
_MU_RELEASE = f"{_MU}8-K/0000723125-26-000042-2.html.bin"
MANUAL: tuple[tuple[str, str, str, str | int, str, float, tuple[str, ...]], ...] = (
    (
        "release",
        _CAT,
        "Other income (expense)",
        "208",
        "what was the consolidated other income (expense) for the three months ended "
        "September 30, 2025?",
        208e6,
        ("25", "33", "150"),
    ),
    (
        "release",
        f"{_NBIS}2.html.bin",
        "Other income, net",
        "26.3",
        "what was other income, net for the three months ended September 30, 2025?",
        26.3e6,
        ("21.5", "59.2", "122.9"),
    ),
    (
        "release",
        _CVX,
        "U.S. Upstream",
        "3,293",
        "what were the reported after-tax earnings of U.S. Upstream for the three months ended "
        "September 30, 2026?",
        3293e6,
        ("1,282", "8,946", "4,558"),
    ),
    (
        "release",
        _CVX,
        "U.S. Downstream",
        "1,145",
        "what were the reported after-tax earnings of U.S. Downstream for the nine months ended "
        "September 30, 2025?",
        1145e6,
        ("3,585", "638", "6,192"),
    ),
    (
        "release",
        f"{_NBIS}3.html.bin",
        "Net income / (loss) from continuing operations, allocated",
        "41.4",
        "what was the net income from continuing operations allocated to Class B for basic "
        "earnings per share for the nine months ended September 30, 2025?",
        41.4e6,
        ("102.1", "17.5", "33.3", "237.2", "346.1", "47.2"),
    ),
    (
        "release",
        _MU_RELEASE,
        "Percent of revenue",
        "86.7",
        "what was the GAAP gross margin as a percent of revenue in FQ1-27?",
        86.7,
        ("86.8", "56.0", "87.0", "56.8"),
    ),
    (
        "release",
        _MU_RELEASE,
        "Gross margin",
        "47,204",
        "what was the non-GAAP gross margin amount in FQ4-26?",
        47204e6,
        ("55,165", "47,047", "7,646", "55,332", "7,753"),
    ),
    (
        "release",
        "sec-test-corpus-expanded/AVGO/8-K/0001730168-26-000089-2.html.bin",
        "Restructuring and other charges",
        "326",
        "what were the restructuring and other charges within operating expenses for the fiscal "
        "year ended November 1, 2026?",
        326e6,
        ("49", "103", "146", "591"),
    ),
    (
        "text",
        f"{_MU}10-Q/0000723125-26-000044-1.html.bin",
        "",
        999,
        "how much was available under the Revolving Credit Facility as of December 3, 2026?",
        2e9,
        (),
    ),
    (
        "text",
        "sec-holdout-v2/PFE/8-K/0000078003-26-000139-2.html.bin",
        "",
        52,
        "how much external contra R&D funding relates to the recently announced agreement with "
        "Blackstone Life Sciences?",
        600e6,
        (),
    ),
    (
        "text",
        "sec-test-corpus/AMZN/10-Q/0001018724-26-000040-1.html.bin",
        "",
        1410,
        "how much remained under the stock repurchase program as of September 30, 2026?",
        6.1e9,
        (),
    ),
    (
        "text",
        "sec-test-corpus/IREN/10-Q/0001878848-26-000066-1.html.bin",
        "",
        860,
        "how high were the capital commitments of the Group as of September 30, 2026?",
        18947e6,
        (),
    ),
    (
        "text",
        "sec-test-corpus/GOOGL/10-Q/0001652044-26-000084-1.html.bin",
        "",
        4049,
        "by how much did Google Cloud revenues increase from the nine months ended September 30, "
        "2025 to the nine months ended September 30, 2026?",
        34.5e9,
        (),
    ),
    (
        "text",
        "sec-test-corpus/BA/10-Q/0001628280-26-067508-1.html.bin",
        "",
        3185,
        "what was the BGS total backlog at September 30, 2026?",
        32725e6,
        ("29,720",),
    ),
    (
        "text",
        "sec-test-corpus/TSM/6-K/0001046179-26-000878-1.html.bin",
        "",
        36,
        "what is the estimated total capital expenditure on the Brazos County project?",
        22.6e9,
        (),
    ),
    (
        "text",
        f"{_MU}10-K/0000723125-26-000023-1.html.bin",
        "",
        2688,
        "what was the fair value of the hedged cash and investments in debt securities as of "
        "September 3, 2026?",
        11.51e9,
        ("3.05",),
    ),
)


def structure_block(name: str, block: Mapping[str, Any]) -> StructureBlock:
    return StructureBlock(
        id=identity("block", name, block["ordinal"]),
        workspace_id=CONTEXT.workspace_id,
        processing_run_id=identity("run", name),
        document_version_id=identity("version", name),
        source_locator_kind=SourceLocatorKind.HTML_BLOCK,
        page_number=None,
        block_type=StructureBlockType(block["kind"]),
        ordinal=block["ordinal"],
        text=block["text"],
        start_character=block["start"],
        end_character=block["start"] + len(block["text"]),
        created_at=datetime(2027, 1, 1, tzinfo=UTC),
    )


def passages_of(name: str, blocks: Sequence[TextBlock]) -> list[list[dict[str, Any]]]:
    """Cut the document into the passages that the application would store."""
    stored = [
        {"ordinal": b.ordinal, "kind": b.kind, "text": b.text, "start": b.start_character}
        for b in blocks
    ]
    places = {identity("block", name, each["ordinal"]): each for each in stored}
    segments: list[list[LayoutBlock]] = [[]]
    for number, (block, each) in enumerate(zip(blocks, stored, strict=True)):
        if number and block.ordinal != blocks[number - 1].ordinal + 1:
            segments.append([])
        segments[-1].append(
            LayoutBlock(structure_block(name, each), block.cell, block.continues_paragraph)
        )
    packed = pack_segments(tuple(map(tuple, segments)), locator=SourceLocatorKind.HTML_BLOCK)
    return [
        [
            {**places[member.block_id], "offset": member.start, "chunk": chunk.text}
            for member in chunk.members
        ]
        for chunk in packed
    ]


def table_of(blocks: Sequence[TextBlock], ordinal: int) -> dict[str, Any] | None:
    """Store the cells and the text above, as the application loads them."""
    number = next((b.cell[0] for b in blocks if b.ordinal == ordinal and b.cell), None)
    places = [index for index, b in enumerate(blocks) if b.cell and b.cell[0] == number]
    if number is None or len(places) > TABLE_CELL_LIMIT:
        return None
    above = blocks[max(0, places[0] - HTML_TABLE_TITLE_BLOCKS) : places[0]]
    cells = []
    for index in places:
        block = blocks[index]
        if block.cell is None or block.grid is None:
            return None
        gap = index > 0 and blocks[index - 1].ordinal != block.ordinal - 1
        start, end, rows = block.grid
        cells.append(
            [block.ordinal, block.cell[1], block.cell[1] + rows, start, end, block.text, gap]
        )
    return {"cells": cells, "above": text_above([(b.cell and b.cell[0], b.text) for b in above])}


def chosen_passages(
    question: str, ordinal: int, passages: Sequence[list[dict[str, Any]]]
) -> list[list[dict[str, Any]]]:
    """Take the passage with the value and the seven others that share most rare words."""
    texts = [set(_WORD.findall(each[0]["chunk"].lower())) - _COMMON for each in passages]
    frequency = Counter(word for text in texts for word in text)
    wanted = set(_WORD.findall(question.lower())) - _COMMON
    scores = [sum(1 / frequency[word] for word in wanted & text) for text in texts]
    target = next(
        index for index, each in enumerate(passages) if any(b["ordinal"] == ordinal for b in each)
    )
    order = sorted(range(len(passages)), key=lambda index: (-scores[index], index))
    first = order[:PASSAGES]
    if target not in first:
        first[-1] = target
    return [passages[index] for index in first]


def manual_questions(name: str, title: str, blocks: Sequence[TextBlock]) -> Iterator[Any]:
    rows: dict[tuple[int, int], list[TextBlock]] = defaultdict(list)
    for block in blocks:
        if block.cell:
            rows[block.cell[0], block.cell[1]].append(block)
    for group, file, label, place, question, amount, others in MANUAL:
        if file != name:
            continue
        ordinal = (
            place
            if isinstance(place, int)
            else next(
                block.ordinal
                for row in rows.values()
                if row[0].text.startswith(label)
                for block in row[1:]
                if block.text == place
            )
        )
        yield {
            "group": group,
            "file": name,
            "title": title,
            "ordinal": ordinal,
            "label": label,
            "question": f"According to the {title}, {question}",
            "amount": amount,
            "others": [digits(each) for each in others],
            "claims": {},
            "rank": rank(name, ordinal),
        }


def document_questions(original: tuple[str, str, Path]) -> list[dict[str, Any]]:
    name, title, path = original
    content = path.read_bytes()
    blocks = published(content)
    tagged = sorted(tagged_values(name, title, content), key=lambda each: str(each["rank"]))[:1]
    chosen = [*tagged, *manual_questions(name, title, blocks)]
    if not chosen:
        return []
    passages = passages_of(name, blocks)
    for question in chosen:
        question["opening"] = {"ordinal": blocks[0].ordinal, "text": blocks[0].text}
        question["passages"] = [
            {"blocks": each, "table": table_of(blocks, each[0]["ordinal"])}
            for each in chosen_passages(question["question"], question["ordinal"], passages)
        ]
    return chosen


def prepare() -> list[dict[str, Any]]:
    """Select the questions once. Later runs use the stored questions and passages."""
    if QUESTIONS.exists():
        return list(json.loads(QUESTIONS.read_bytes()))
    with get_context("fork").Pool(6) as pool:
        found = [
            each
            for document in pool.map(document_questions, list(originals()), chunksize=1)
            for each in document
        ]
    groups = {
        group: sorted((e for e in found if e["group"] == group), key=lambda e: str(e["rank"]))
        for group in ("tagged", "release", "text")
    }
    groups["tagged"] = groups["tagged"][:TAGGED]
    if len(groups["tagged"]) < TAGGED or sum(map(len, groups.values())) != TAGGED + len(MANUAL):
        raise ValueError("questions are missing")
    questions = [
        {"id": f"{group}-{number}", **each}
        for group, entries in groups.items()
        for number, each in enumerate(entries, start=1)
    ]
    generator, evaluator = providers("not-a-key")
    try:
        for question in questions:
            fit(question, generator)
    finally:
        generator.close()
        evaluator.close()
    FOLDER.mkdir(mode=0o700, exist_ok=True)
    save(QUESTIONS, questions)
    return questions


def bindings(question: Mapping[str, Any], variant: str) -> list[BoundCandidate]:
    """Bind the stored passages like the application. Only "table" gets the labels."""
    name = question["file"]
    result = []
    for passage in question["passages"]:
        blocks = [structure_block(name, each) for each in passage["blocks"]]
        table: HtmlTable | None = None
        if variant == "table" and passage["table"] is not None:
            table = read_html_table(
                [
                    HtmlCell(identity("block", name, ordinal), *rest)
                    for ordinal, *rest in passage["table"]["cells"]
                ],
                passage["table"]["above"],
            )
            if table.not_citable.issuperset(block.id for block in blocks):
                continue
        source = CanonicalCandidateSource(
            retrieval_candidate_id=identity("candidate", blocks[0].id),
            chunk_id=identity("chunk", blocks[0].id),
            document_id=identity("document", name),
            document_version_id=identity("version", name),
            structure_block_id=blocks[0].id,
            source_locator_kind=SourceLocatorKind.HTML_BLOCK,
            page_number=None,
            text=passage["blocks"][0]["chunk"],
        )
        members = tuple(
            BoundMember(number, each["offset"], block)
            for number, (each, block) in enumerate(zip(passage["blocks"], blocks, strict=True))
        )
        result.append(BoundCandidate(source, members, table=table))
    return result


def request_for(question: Mapping[str, Any], variant: str) -> CitableAnswerGenerationInput:
    """Build the input that the application would give to the model for these passages."""
    catalog = build_citable_unit_catalog(
        context=CONTEXT,
        research_request_id=identity("request", question["id"], variant),
        sources=tuple(
            CitableUnitSource(
                source=each.source,
                block=each.members[0].block,
                html_tail=tuple(member.block for member in each.members[1:]),
                html_table=each.table,
                report_title=question["title"],
            )
            for each in bindings(question, variant)
        ),
    )
    return CitableAnswerGenerationInput.from_catalog(
        context=CONTEXT, question=question["question"], catalog=catalog
    )


def fit(question: dict[str, Any], generator: OpenAICitableUnitAnswerGenerator) -> None:
    """Drop the lowest passages until both variants keep the limits, as the application does.

    The passage with the value always stays, and both variants keep the same passages.
    """
    while True:
        try:
            for variant in VARIANTS:
                body_of(generator, request_for(question, variant))
        except CitableUnitLimitError:
            passages = question["passages"]
            last = next(
                index
                for index in reversed(range(len(passages)))
                if all(each["ordinal"] != question["ordinal"] for each in passages[index]["blocks"])
            )
            del passages[last]
        else:
            return


def support_input(
    question: Mapping[str, Any],
    variant: str,
    statement: str,
    evidence: Sequence[UnvalidatedEvidenceReference],
) -> ContextualStatementSupportInput:
    """Give the evidence check the same fields as the application."""
    name, opening = question["file"], question["opening"]
    start, end = original_attribution_prefix_range(opening["text"])
    attribution = OriginalSupportContext(
        policy_version=M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION,
        workspace_id=CONTEXT.workspace_id,
        processing_run_id=identity("run", name),
        document_id=identity("document", name),
        document_version_id=identity("version", name),
        structure_block_id=identity("block", name, opening["ordinal"]),
        start_character=start,
        end_character=end,
        text=opening["text"][start:end],
    )
    known = {each.source.retrieval_candidate_id: each for each in bindings(question, variant)}
    items = []
    for proposal in evidence:
        binding = known[proposal.retrieval_candidate_id]
        reference = binding.replay(proposal)
        table = binding.table
        value = table.values.get(reference.structure_block_id) if table else None
        items.append(
            ContextualStatementEvidence(
                reference=reference,
                attribution_context=attribution,
                document_title=question["title"],
                table_cell=TableCellContext(
                    table_title=table.title,
                    unit=table.unit,
                    section=value.section,
                    row=value.row,
                    columns=value.columns,
                    value=value.shown,
                )
                if table and value
                else None,
            )
        )
    return ContextualStatementSupportInput(
        statement=statement,
        evidence=tuple(items),
    )


def claim_inputs(question: Mapping[str, Any]) -> dict[str, ContextualStatementSupportInput]:
    """Cite the cell with the value for one right statement and the wrong ones."""
    block = identity("block", question["file"], question["ordinal"])
    for binding in bindings(question, "table"):
        for member in binding.members:
            if member.block.id != block or not (binding.table and block in binding.table.values):
                continue
            proposal = UnvalidatedEvidenceReference(
                retrieval_candidate_id=binding.source.retrieval_candidate_id,
                start_character=member.start,
                end_character=member.start + len(member.block.text),
                exact_text=member.block.text,
            )
            return {
                kind: support_input(question, "table", text, (proposal,))
                for kind, text in question["claims"].items()
            }
    return {}


def cost(inputs: int, outputs: int) -> int:
    """Return micro-USD, rounded up."""
    total = (
        inputs * PRICE.input_micro_usd_per_million_tokens
        + outputs * PRICE.output_micro_usd_per_million_tokens
    )
    return -(-total // 1_000_000)


def body_of(
    generator: OpenAICitableUnitAnswerGenerator, request: CitableAnswerGenerationInput
) -> bytes:
    """Return the exact request body. Building it also checks the limits of the application."""
    body = generator.render_request(request).model_dump(mode="json")
    return json.dumps(body, ensure_ascii=False, sort_keys=True).encode()


def check_reserve(checks: dict[int, ContextualStatementSupportInput]) -> int:
    """Return the most that one check can cost. A token holds at least one byte."""
    size = sum(len(each.model_dump_json().encode()) for each in checks.values())
    return cost(
        OPENAI_STATEMENT_SUPPORT_ACCOUNTING_INPUT_OVERHEAD_UNITS + size,
        OPENAI_STATEMENT_SUPPORT_MAX_OUTPUT_TOKENS * len(checks),
    )


class Ledger:
    """Store every result and its cost. A lost call stays counted at its highest cost."""

    def __init__(self, store: Path) -> None:
        self.store, self.lock = store, Lock()
        self.failures, self.stopped = 0, ""
        self.data: dict[str, Any] = {"spent": 0, "calls": 0, "results": {}}
        if store.exists():
            self.data = json.loads(store.read_bytes())

    def reserve(self, amount: int) -> bool:
        with self.lock:
            if not self.stopped and self.data["spent"] + amount > BUDGET:
                self.stopped = "budget"
            if self.stopped:
                return False
            self.data["spent"] += amount
            self.data["calls"] += 1
            save(self.store, self.data)
            return True

    def finish(self, name: str, reserved: int, used: int, result: dict[str, Any]) -> None:
        with self.lock:
            self.data["spent"] += used - reserved
            self.data["results"][name] = result
            self.failures = 0
            save(self.store, self.data)

    def fail(self, name: str, error: Exception) -> None:
        with self.lock:
            print(f"{name} failed ({type(error).__name__})", flush=True)
            self.failures += 1
            if isinstance(error, AnswerGenerationProviderConfigurationError):
                self.stopped = "configuration"
            elif self.failures >= MAX_FAILURES:
                self.stopped = "failures"


def run(
    questions: Sequence[Mapping[str, Any]],
    generator: OpenAICitableUnitAnswerGenerator,
    evaluator: OpenAIStatementSupportEvaluator,
    store: Path,
) -> str:
    """Ask for every missing answer and check once. Return why the run ended."""
    ledger = Ledger(store)
    fixed = sha256(json.dumps(questions, sort_keys=True).encode()).hexdigest()
    if ledger.data.setdefault("questions", fixed) != fixed:
        raise ValueError("stored results belong to other questions")

    def check(name: str, checks: dict[int, ContextualStatementSupportInput]) -> None:
        reserved = check_reserve(checks)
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
            cost(result.usage.input_units, result.usage.output_units),
            {
                "supported": [result.judgments[each].decision.supported for each in sorted(checks)],
                "reasons": [result.judgments[each].diagnostic_reason for each in sorted(checks)],
            },
        )

    def answer(question: Mapping[str, Any], variant: str) -> None:
        name = f"{question['id']}:{variant}"
        request = request_for(question, variant)
        if name not in ledger.data["results"]:
            reserved = cost(len(body_of(generator, request)) + 512, OPENAI_ANSWER_MAX_OUTPUT_TOKENS)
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
                cost(result.usage.input_units, result.usage.output_units),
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
                    "tokens": [result.usage.input_units, result.usage.output_units],
                },
            )
        stored = ledger.data["results"][name]
        if stored["statements"]:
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
                    for number, each in enumerate(stored["statements"])
                },
            )

    def task(job: tuple[Mapping[str, Any], str]) -> None:
        question, kind = job
        if kind in VARIANTS:
            answer(question, kind)
        else:
            check(f"{question['id']}:claim:{kind}", {0: claim_inputs(question)[kind]})

    jobs = [(question, variant) for question in questions for variant in VARIANTS]
    jobs += [(question, kind) for question in questions for kind in claim_inputs(question)]
    with ThreadPoolExecutor(PARALLEL) as pool:
        list(pool.map(task, jobs))
    return ledger.stopped or "complete"


def said_amounts(text: str) -> set[float]:
    """Read amounts with the scale word behind them."""
    return {
        float(number.replace(",", "")) * 10 ** _SCALES.get(scale.lower(), 0)
        for number, scale in _SAID.findall(text)
        if digits(number)
    }


def outcome(question: Mapping[str, Any], result: Mapping[str, Any]) -> str:
    """Compare the amounts of the answer with the right one and with those of other periods."""
    statements = [each["text"] for each in result["statements"]]
    if result["coverage"] == CoverageStatus.INSUFFICIENT.value or not statements:
        return "withheld"
    text = " ".join([result["text"], *statements])
    right = float(question["amount"])
    if any(abs(each - right) <= 0.001 * right for each in said_amounts(text)):
        said = amounts(text) - amounts(question["question"])
        return "several" if said & set(question["others"]) else "right"
    if digits(f"{right:.3f}") in amounts(text):
        return "wrong or no scale"
    return "other amount"


def summary(questions: Sequence[Mapping[str, Any]], ledger: Mapping[str, Any]) -> dict[str, Any]:
    """Count without repeating questions, answers or document content."""
    results = ledger["results"]
    written_by_model: dict[str, Counter[str]] = defaultdict(Counter)
    shown: dict[str, Counter[str]] = defaultdict(Counter)
    judged: dict[str, Counter[str]] = defaultdict(Counter)
    to_read = []
    for question in questions:
        for variant in VARIANTS:
            name, place = f"{question['id']}:{variant}", f"{question['group']}, {variant}"
            if name not in results:
                written_by_model[place]["no result"] += 1
                continue
            found = outcome(question, results[name])
            written_by_model[place][found] += 1
            # The application shows only the statements that passed the check.
            verdicts = results.get(f"{name}:check", {"supported": []})["supported"]
            kept = [
                each
                for each, passed in zip(results[name]["statements"], verdicts, strict=False)
                if passed
            ]
            rest = {**results[name], "text": "", "statements": kept}
            after = outcome(question, rest) if kept or found == "withheld" else "rejected"
            shown[place][after] += 1
            if found not in ("right", "withheld") or after not in ("right", "withheld"):
                to_read.append(f"{name}: {found}, then {after}")
        for kind in question["claims"]:
            claim = results.get(f"{question['id']}:claim:{kind}")
            if claim:
                judged[kind]["accepted" if claim["supported"][0] else "rejected"] += 1
    return {
        "written by the model": {name: dict(each) for name, each in written_by_model.items()},
        "after the evidence check": {name: dict(each) for name, each in shown.items()},
        "statements about one cell": {name: dict(each) for name, each in judged.items()},
        "to_read": to_read,
        "calls": ledger["calls"],
        "cost_usd": ledger["spent"] / 1_000_000,
    }


def container_command() -> list[str]:
    """Start this script where the key is available, with write access to this folder only."""
    command = docker_command(DEFAULT_PROFILE, "outputs", ())
    command = command[: command.index("scripts.run_portfolio_evaluation")]
    outputs = command.index(f"{REPOSITORY_ROOT}/outputs:/evaluation/outputs")
    del command[outputs - 1 : outputs + 1]
    start = command.index("run") + 1
    command[start:start] = [
        "--no-tty",
        "--interactive=false",
        "--volume",
        f"{FOLDER}:{CONTAINER_ROOT / FOLDER.relative_to(REPOSITORY_ROOT)}",
        "--volume",
        f"{REPOSITORY_ROOT}/backend/src:/evaluation/backend/src:ro",
        "--env",
        "PYTHONPATH=/evaluation/backend/src",
    ]
    return [*command, "scripts.sec_table_answer_trial", "--live"]


def providers(api_key: str) -> tuple[Any, OpenAIStatementSupportEvaluator]:
    return create_openai_citable_unit_answer_generator(
        api_key=api_key, model=MODEL.value
    ), create_openai_statement_support_evaluator(
        api_key=api_key,
        model=MODEL.value,
        include_decision_reason=True,
        include_attribution_context=True,
        include_document_attribution_context=True,
    )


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
        return run(json.loads(QUESTIONS.read_bytes()), generator, evaluator, ANSWERS)
    finally:
        generator.close()
        evaluator.close()


def preview(questions: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Build every request without a call. The placeholder key is never sent."""
    generator, evaluator = providers("not-a-key")
    sizes: dict[str, list[int]] = {variant: [] for variant in VARIANTS}
    claimed = 0
    try:
        for question in questions:
            for variant in VARIANTS:
                sizes[variant].append(len(body_of(generator, request_for(question, variant))))
            claimed += len(claim_inputs(question))
    finally:
        generator.close()
        evaluator.close()
    return {
        "questions": dict(Counter(each["group"] for each in questions)),
        "passages": dict(sorted(Counter(len(each["passages"]) for each in questions).items())),
        "answers": sum(map(len, sizes.values())),
        "answer checks, at most": sum(map(len, sizes.values())),
        "statements about one cell": claimed,
        "tagged values without certain labels": sum(
            not claim_inputs(each) for each in questions if each["group"] == "tagged"
        ),
        "median_request_bytes": {
            name: sorted(each)[len(each) // 2] for name, each in sizes.items()
        },
        "model": MODEL.value,
        "limit_usd": BUDGET / 1_000_000,
        "questions_sha256": sha256(QUESTIONS.read_bytes()).hexdigest(),
    }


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
    if ANSWERS.exists():
        print(json.dumps(summary(questions, json.loads(ANSWERS.read_bytes())), indent=1))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f"SEC table trial stopped ({type(error).__name__}). No retry.")
