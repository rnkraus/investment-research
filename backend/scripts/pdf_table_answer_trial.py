"""Ask Luna for values of PDF tables, with and without the pages before.

Without --live, the run only selects the questions and checks every request locally. It needs
no network and no credentials. With --live, the owner spends money, at most BUDGET. The prompt,
source units and model are those of the application. Retrieval and the later evidence check are
not part of this trial. The console shows counts only. Texts stay in the ignored local-docs.
"""

import argparse
import json
import logging
import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from pypdf import PdfReader

from investment_research.infrastructure.generation.openai import OPENAI_ANSWER_MAX_OUTPUT_TOKENS
from investment_research.infrastructure.generation.openai_citable_units import (
    OpenAICitableUnitAnswerGenerator,
    create_openai_citable_unit_answer_generator,
)
from investment_research.infrastructure.openai_models import RESEARCH_MODEL_PRICES
from investment_research.infrastructure.parsing.pypdf import _financial_page_text
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.domain import StructureBlock, StructureBlockType
from investment_research.modules.processing.pdf_table_units import pdf_page_table_unit_header
from investment_research.modules.research.citable_unit_contracts import (
    CitableAnswerGenerationInput,
    CitableUnitSource,
)
from investment_research.modules.research.citable_units import build_citable_unit_catalog
from investment_research.modules.research.contracts import CanonicalCandidateSource, ResearchModel
from investment_research.modules.research.domain import CoverageStatus
from investment_research.modules.research.ports import (
    AnswerGenerationProviderConfigurationError,
    AnswerGenerationProviderError,
)
from scripts.evaluation_profiles import DEFAULT_PROFILE, REPOSITORY_ROOT
from scripts.evaluation_workflow import docker_command
from scripts.pdf_docling_tables import without_note
from scripts.pdf_docling_trial import save
from scripts.pdf_ocr_trial import LOCAL
from scripts.pdf_table_trial import key
from scripts.pdf_text_table_trial import FILES, HEADINGS, ORIGINALS, pages_before, with_headings

FOLDER = LOCAL / "pdf-table-answers"
QUESTIONS = FOLDER / "questions.json"
ANSWERS = FOLDER / "answers.json"
CONTAINER_ROOT = Path("/evaluation")
MODEL = ResearchModel.LUNA_6
PRICE = RESEARCH_MODEL_PRICES[MODEL]
# Micro-USD for all runs together. A call starts only if its highest possible cost still fits.
BUDGET = 100_000
MAX_FAILURES = 3
# The page alone is what the application can give today. "earlier" adds up to two pages before.
VARIANTS = ("page", "earlier")
# Rows with empty cells that leave no sign in the text. Only a few exist, so these are chosen by
# hand: file, page, label and number of the column.
_DELL, _HYNIX = (
    "Dell-FY2027-Q2-Earnings-Release.pdf",
    "SK-hynix-FY2026-Q1-Earnings-Presentation.pdf",
)
BLANK = (
    (_DELL, 11, "% of ISG net revenue", 1),
    (_DELL, 11, "% of ISG net revenue", 3),
    (_DELL, 11, "% of CSG net revenue", 4),
    (_HYNIX, 19, "Net F/X Transaction & Translation P/L", 2),
    (_HYNIX, 19, "EPS(KRW) Basic", 1),
)
GROUPS = {"continued": 15, "own": 10, "blank": len(BLANK)}
CONTEXT = WorkspaceContext(
    user_id=uuid5(NAMESPACE_URL, "pdf-table-answers:user"),
    workspace_id=uuid5(NAMESPACE_URL, "pdf-table-answers:workspace"),
)
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_MONTH = re.compile(
    r"(?:January|February|March|April|May|June|July|August|September|October"
    r"|November|December)\b"
)
_YEAR = re.compile(r"20\d\d|[\u2018\u2019']\d\d")
# Signs and percentages are not part of this trial.
_PLAIN_AMOUNT = re.compile(r"[$\u20ac\u20a9\s]*\d[\d,.]*\s*")
_COMPARISON = re.compile(r"change|[\u0394\u2206%]|qoq|yoy|vs\.", re.IGNORECASE)


def digits(text: str) -> str:
    """Compare amounts without sign, separators and scale: 1,250 equals 1.25 thousand."""
    return re.sub(r"\D", "", text).strip("0")


def amounts(text: str) -> set[str]:
    return {digits(each) for each in _NUMBER.findall(text)} - {""}


def title_of(file: str) -> str:
    return file.removesuffix(".pdf").replace("-", " ")


def period_of(column: str) -> str:
    """Put a column heading into a question."""
    text = re.sub(r"\s*\((?:un)?audited\)", "", column, flags=re.IGNORECASE).strip()
    text = re.sub(r"^as of ", "", text, flags=re.IGNORECASE)
    month = _MONTH.search(text)
    if month and month.start() == 0:
        return f"as of {text}"
    if month and re.match(r"(?:\w+ )*(?:ended|ending|to date) ", text, re.IGNORECASE):
        return f"for the {text[: month.start()].lower()}{text[month.start() :]}"
    return f"for {text}"


def rank(*parts: object) -> str:
    """Order by a hash, so that nobody chooses the questions."""
    return sha256("|".join(map(str, ("pdf-table-answers-1", *parts))).encode()).hexdigest()


def is_heading_of_period(column: str) -> bool:
    return bool(_YEAR.search(column)) and not _COMPARISON.search(column)


def table_rows(
    page: dict[str, Any], known: dict[str, list[Any]]
) -> Iterator[tuple[bool, list[str], str, list[str]]]:
    """Return for each row whether its heading stands on an earlier page, and all headings."""
    for table, complete in zip(page["tables"], with_headings(page, known), strict=True):
        columns = [each if isinstance(each, str) else each[0] for each in complete["columns"]]
        for label, *values in table["rows"]:
            yield not any(table["columns"]), columns, label, values


def entry(
    group: str, page: dict[str, Any], columns: list[str], label: str, values: list[str], index: int
) -> dict[str, Any]:
    title, period = title_of(page["file"]), period_of(columns[index])
    # A single digit occurs in an answer by chance. As an answer, it counts as another number.
    others = {digits(each) for i, each in enumerate(values) if i != index}
    return {
        "group": group,
        "file": page["file"],
        "page": page["page"],
        "label": label,
        "column": columns[index],
        "question": f'According to the {title}, what was "{label}" {period}? '
        "State the amount as printed in the table.",
        "value": digits(values[index]),
        "others": sorted(each for each in others if len(each) > 1),
        "rank": rank(page["file"], page["page"], label, columns[index]),
    }


def candidates(
    page: dict[str, Any], texts: list[str], known: dict[str, list[Any]]
) -> Iterator[dict[str, Any]]:
    """Return values with one right answer. The last text is the page of the table."""
    here = key(without_note(texts[-1]))
    before = "".join(key(without_note(text)) for text in texts[:-1])
    for continued, columns, label, values in table_rows(page, known):
        name = key(without_note(label))
        row = name + "".join(key(without_note(each)) for each in values)
        periods = [is_heading_of_period(each) for each in columns]
        # The label must be unique, and the text must hold the complete row. Otherwise the trial
        # would measure the text and not how the model reads it.
        if (
            len(label.split()) < 2
            or here.count(name) != 1
            or name in before
            or row not in here
            or sum(periods) < 2
        ):
            continue
        for index, value in enumerate(values):
            if not periods[index] or not _PLAIN_AMOUNT.fullmatch(value):
                continue
            found = entry("continued" if continued else "own", page, columns, label, values, index)
            if (
                len(found["value"]) >= 3
                and found["value"] not in found["others"]
                and found["value"] not in amounts(found["question"])
            ):
                yield found


def chosen_by_hand(page: dict[str, Any], known: dict[str, list[Any]]) -> Iterator[dict[str, Any]]:
    for file, number, name, index in BLANK:
        if (file, number) == (page["file"], page["page"]):
            for _, columns, label, values in table_rows(page, known):
                if label == name:
                    yield entry("blank", page, columns, label, values, index)


def choose(pool: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Take the fixed number of each group, with at most one value per page by rank."""
    chosen: list[dict[str, Any]] = []
    for group, wanted in GROUPS.items():
        used = {(each["file"], each["page"]) for each in chosen}
        picked = []
        for each in sorted(pool, key=lambda item: str(item["rank"])):
            place = (each["file"], each["page"])
            if each["group"] == group and (group == "blank" or place not in used):
                used.add(place)
                picked.append(each)
        if len(picked) < wanted:
            raise ValueError(f"only {len(picked)} questions in group {group}")
        chosen += picked[:wanted]
    return [
        {"id": f"{each['group']}-{number}", **each} for number, each in enumerate(chosen, start=1)
    ]


def prepare() -> list[dict[str, Any]]:
    """Select the questions once. Later runs use the stored questions and page texts."""
    if QUESTIONS.exists():
        return list(json.loads(QUESTIONS.read_bytes()))
    known = json.loads((LOCAL / HEADINGS).read_bytes())["columns"]
    # The library reports repaired files. These notes do not matter here.
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    pool: list[dict[str, Any]] = []
    texts: dict[tuple[str, int], list[str]] = {}
    for name in FILES.values():
        for page in json.loads((LOCAL / name).read_bytes())["pages"]:
            reader = PdfReader(ORIGINALS / page["file"], strict=True)
            numbers = [each["page"] for each in pages_before(page)] + [page["page"]]
            found = [_financial_page_text(reader.pages[each - 1], 100_000) for each in numbers]
            texts[page["file"], page["page"]] = found
            pool += [*candidates(page, found, known), *chosen_by_hand(page, known)]
    questions = choose(pool)
    for each in questions:
        first = each["page"] - len(texts[each["file"], each["page"]]) + 1
        each["sources"] = [
            {"page": number, "text": text}
            for number, text in enumerate(texts[each["file"], each["page"]], start=first)
        ]
    FOLDER.mkdir(mode=0o700, exist_ok=True)
    save(QUESTIONS, questions)
    return questions


def request_for(question: dict[str, Any], variant: str) -> CitableAnswerGenerationInput:
    """Build the input that the application would give to the model for these pages."""

    def identity(*parts: object) -> UUID:
        return uuid5(NAMESPACE_URL, "|".join(map(str, ("pdf-table-answers", *parts))))

    file = question["file"]
    title = title_of(file)
    chosen = question["sources"] if variant == "earlier" else question["sources"][-1:]
    sources = []
    for source in chosen:
        block = StructureBlock(
            id=identity("block", file, source["page"]),
            workspace_id=CONTEXT.workspace_id,
            processing_run_id=identity("run", file),
            document_version_id=identity("version", file),
            source_locator_kind=SourceLocatorKind.PDF_PAGE,
            page_number=source["page"],
            block_type=StructureBlockType.PARAGRAPH,
            ordinal=source["page"],
            text=source["text"],
            start_character=0,
            end_character=len(source["text"]),
            created_at=datetime(2026, 12, 28, tzinfo=UTC),
        )
        sources.append(
            CitableUnitSource(
                block=block,
                source=CanonicalCandidateSource(
                    retrieval_candidate_id=identity("candidate", file, source["page"]),
                    chunk_id=identity("chunk", file, source["page"]),
                    document_id=identity("document", file),
                    document_version_id=block.document_version_id,
                    structure_block_id=block.id,
                    source_locator_kind=block.source_locator_kind,
                    page_number=source["page"],
                    text=source["text"],
                ),
                table_unit_header=pdf_page_table_unit_header([source["text"]]),
                report_title=title,
            )
        )
    catalog = build_citable_unit_catalog(
        context=CONTEXT,
        research_request_id=identity("request", question["id"], variant),
        sources=tuple(sources),
    )
    return CitableAnswerGenerationInput.from_catalog(
        context=CONTEXT, question=question["question"], catalog=catalog
    )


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


def highest_cost(body: bytes) -> int:
    """A token has at least one byte, so the size of the request is an upper limit."""
    return cost(len(body) + 512, OPENAI_ANSWER_MAX_OUTPUT_TOKENS)


def run(
    questions: list[dict[str, Any]], generator: OpenAICitableUnitAnswerGenerator, store: Path
) -> str:
    """Ask for every missing answer once. Return why the run ended."""
    ledger: dict[str, Any] = {"spent": 0, "calls": 0, "answers": {}}
    if store.exists():
        ledger = json.loads(store.read_bytes())
    failures = 0
    for question in questions:
        for variant in VARIANTS:
            name = f"{question['id']}:{variant}"
            request = request_for(question, variant)
            body = body_of(generator, request)
            digest = sha256(body).hexdigest()
            if name in ledger["answers"]:
                if ledger["answers"][name]["request"] != digest:
                    raise ValueError("a stored answer belongs to another request")
                continue
            reserve = highest_cost(body)
            if ledger["spent"] + reserve > BUDGET:
                return "budget"
            # Stored before the call. If the call is lost, its highest cost stays counted.
            ledger["spent"] += reserve
            ledger["calls"] += 1
            save(store, ledger)
            try:
                result = generator.generate(request)
            except AnswerGenerationProviderError as error:
                failures += 1
                print(f"{name} failed ({type(error).__name__})", flush=True)
                if isinstance(error, AnswerGenerationProviderConfigurationError):
                    return "configuration"
                if failures == MAX_FAILURES:
                    return "failures"
                continue
            used = result.usage
            ledger["spent"] += cost(used.input_units, used.output_units) - reserve
            pages = {
                item.source.retrieval_candidate_id: item.source.page_number or 0
                for item in request.catalog.sources
            }
            ledger["answers"][name] = {
                "request": digest,
                "coverage": result.answer.coverage_status.value,
                "text": result.answer.rendered_text,
                "statements": [each.text for each in result.answer.statements],
                "missing": result.answer.missing_information,
                "pages": sorted(
                    {
                        pages[each.retrieval_candidate_id]
                        for statement in result.answer.statements
                        for each in statement.evidence
                    }
                ),
                "tokens": [used.input_units, used.output_units],
            }
            save(store, ledger)
    return "complete"


def outcome(question: dict[str, Any], answer: dict[str, Any]) -> str:
    """Compare the numbers of the answer with those of the table row."""
    if answer["coverage"] == CoverageStatus.INSUFFICIENT.value or not answer["statements"]:
        return "withheld"
    # Dates of the question are not amounts.
    said = amounts(" ".join([answer["text"], *answer["statements"]]))
    said -= amounts(question["question"])
    others = said & set(question["others"])
    if question["value"] in said:
        return "several" if others else "right"
    if others:
        return "wrong period"
    return "other number" if said else "withheld"


def summary(questions: list[dict[str, Any]], ledger: dict[str, Any]) -> dict[str, Any]:
    """Count without repeating questions, answers or document content."""
    counts: dict[str, Counter[str]] = {
        f"{group}, {variant}": Counter() for group in GROUPS for variant in VARIANTS
    }
    total: dict[str, Counter[str]] = {variant: Counter() for variant in VARIANTS}
    to_read = []
    earlier = 0
    for question in questions:
        for variant in VARIANTS:
            name = f"{question['id']}:{variant}"
            answer = ledger["answers"].get(name)
            result = outcome(question, answer) if answer else "no answer"
            counts[f"{question['group']}, {variant}"][result] += 1
            total[variant][result] += 1
            if result not in ("right", "withheld"):
                to_read.append(f"{name} {result}")
            earlier += bool(answer) and any(each < question["page"] for each in answer["pages"])
    wrong = ("wrong period", "other number", "several")
    own = {variant: counts[f"own, {variant}"]["right"] for variant in VARIANTS}
    return {
        "counts": {name: dict(each) for name, each in counts.items()},
        "answers_citing_an_earlier_page": earlier,
        "to_read": to_read,
        "goals": {
            "continued tables right with earlier pages, at least 13 of 15": counts[
                "continued, earlier"
            ]["right"]
            >= 13,
            "wrong with earlier pages, at most 1 of 30": sum(
                total["earlier"][each] for each in wrong
            )
            <= 1,
            "tables with their own heading lose at most 1": own["earlier"] >= own["page"] - 1,
        }
        if len(ledger["answers"]) == len(questions) * len(VARIANTS)
        else "not complete",
        "calls": ledger["calls"],
        "cost_usd": ledger["spent"] / 1_000_000,
    }


def container_command() -> list[str]:
    """Start this script where the key is available, with access to this folder only."""
    command = docker_command(DEFAULT_PROFILE, "outputs", ())
    command = command[: command.index("scripts.run_portfolio_evaluation")]
    outputs = command.index(f"{REPOSITORY_ROOT}/outputs:/evaluation/outputs")
    del command[outputs - 1 : outputs + 1]
    start = command.index("run") + 1
    folder = FOLDER.relative_to(REPOSITORY_ROOT)
    command[start:start] = [
        "--no-tty",
        "--interactive=false",
        "--volume",
        f"{FOLDER}:{CONTAINER_ROOT / folder}",
        "--volume",
        f"{REPOSITORY_ROOT}/backend/src:/evaluation/backend/src:ro",
        "--env",
        "PYTHONPATH=/evaluation/backend/src",
    ]
    return [*command, "scripts.pdf_table_answer_trial", "--live"]


def ask_luna() -> str:
    """Only inside the container. The key comes from the settings of the application."""
    from investment_research.settings import load_api_settings

    settings = load_api_settings(env_file=None)
    if settings.environment != "development":
        raise ValueError("local development only")
    os.umask(0o077)
    generator = create_openai_citable_unit_answer_generator(
        api_key=settings.require_generation_provider().api_key.get_secret_value(),
        model=MODEL.value,
    )
    try:
        return run(json.loads(QUESTIONS.read_bytes()), generator, ANSWERS)
    finally:
        generator.close()


def preview(questions: list[dict[str, Any]]) -> dict[str, Any]:
    """Build every request without a call. The placeholder key is never sent."""
    generator = create_openai_citable_unit_answer_generator(api_key="not-a-key", model=MODEL.value)
    try:
        sizes = [
            len(body_of(generator, request_for(question, variant)))
            for question in questions
            for variant in VARIANTS
        ]
    finally:
        generator.close()
    return {
        "questions": dict(Counter(each["group"] for each in questions)),
        "calls": len(sizes),
        "model": MODEL.value,
        "largest_request_bytes": max(sizes),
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
        sys.exit(f"Table answer trial stopped ({type(error).__name__}). No retry.")
