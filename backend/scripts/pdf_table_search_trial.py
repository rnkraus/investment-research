"""Measure whether keyword search finds table rows, with and without added search words.

The run repeats the Weighted OR ranking and the report supplement of the application on local
PDFs. It needs no app, network or model. Vector search and reranking are not part of it. SQLite
stems words much like PostgreSQL, so compare the columns with each other and not with the app.
The console shows counts only. Page texts stay in the ignored local-docs folder.
"""

import json
import logging
import math
import re
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from functools import cache
from typing import NamedTuple
from uuid import NAMESPACE_URL, UUID, uuid5

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from investment_research.infrastructure.parsing.media import _source_ranges, block_ranges
from investment_research.infrastructure.parsing.pypdf import _financial_page_text
from investment_research.infrastructure.search.postgresql import CONTEXT_WEIGHT
from investment_research.modules.documents.domain import DocumentCategory, SourceLocatorKind
from investment_research.modules.processing.pdf_table_pairs import (
    TABLE_PAIR_CHUNK_LIMIT,
    TABLE_PAIR_PAGES,
    match_table,
)
from investment_research.modules.processing.search_context import (
    build_search_contexts,
    find_headings,
    is_table_row,
)
from investment_research.modules.research.report_scope import (
    LOCAL_LIMIT,
    Issuer,
    Report,
    resolve,
    supplement,
)
from investment_research.modules.search.contracts import (
    M1_CONTEXT_CHARACTER_LIMIT,
    LexicalSearchHit,
    SelectedRetrievalCandidate,
)
from investment_research.modules.search.domain import RetrievalOrigin
from investment_research.modules.search.table_headings import NearbyPdfChunk, complete_tables
from scripts.evaluation_profiles import REPOSITORY_ROOT
from scripts.pdf_docling_tables import without_note
from scripts.pdf_docling_trial import save
from scripts.pdf_ocr_trial import LOCAL
from scripts.pdf_table_answer_trial import candidates, period_of, table_rows, title_of
from scripts.pdf_table_trial import key
from scripts.pdf_text_table_trial import EARLIER_PAGES, FILES, HEADINGS, ORIGINALS

FOLDER = LOCAL / "pdf-table-search"
PAGES = FOLDER / "pages.json"
# Reviewed questions of earlier evaluations, mostly about text. They show what else changes.
REVIEWED = (
    "retrieval-gold-v1",
    "retrieval-50-v1",
    "retrieval-100-v1",
    "retrieval-100-holdout-v1",
    "required-evidence-100-v1",
)
RULES: dict[str, Callable[[str], list[tuple[int, int]]]] = {
    "blocks today": _source_ranges,
    "3,000-character blocks": block_ranges,
}
# Name, added words and how much a word counts that stands only in the added words.
VARIANTS = (
    ("text only", "text", 0.0),
    ("title and heading, full weight", "title and heading", 1.0),
    ("title, half weight", "title", CONTEXT_WEIGHT),
    ("title and heading, half weight", "title and heading", CONTEXT_WEIGHT),
)
# The answer model gets at most 8 chunks. Reranking chooses them from 20 keyword hits.
DEPTHS = (8, 20)
COMPANIES = {"AMZN": "Amazon", "SK": "SK hynix", "Bloom": "Bloom Energy"}
# The English stop words of PostgreSQL.
_STOP_WORDS = """
i me my myself we our ours ourselves you your yours yourself yourselves he him his himself she
her hers herself it its itself they them their theirs themselves what which who whom this that
these those am is are was were be been being have has had having do does did doing a an the and
but if or because as until while of at by for with about against between into through during
before after above below to from up down in out on off over under again further then once here
there when where why how all any both each few more most other some such no nor not only own
same so than too very s t can will just don should now
"""
STOP_WORDS = frozenset(_STOP_WORDS.split())


class Chunk(NamedTuple):
    file: str
    page: int
    text: str


class Question(NamedTuple):
    group: str
    # Questions about the same page count together, so that long tables do not dominate.
    place: str
    text: str
    # Every part needs a hit in one of its chunks.
    parts: tuple[Callable[[Chunk], bool], ...]


type Index = dict[str, set[int]]


def company_of(file: str) -> str:
    first = re.split(r"[-_ ]", file)[0]
    return COMPANIES.get(first, first)


def stems(texts: Iterable[str]) -> Index:
    """Map each stemmed word to the texts that contain it."""
    database = sqlite3.connect(":memory:")
    try:
        database.execute("CREATE VIRTUAL TABLE t USING fts5(b, tokenize='porter unicode61')")
        database.executemany("INSERT INTO t(rowid, b) VALUES (?, ?)", enumerate(texts))
        database.execute("CREATE VIRTUAL TABLE v USING fts5vocab(t, 'instance')")
        index: Index = defaultdict(set)
        for word, number in database.execute("SELECT term, doc FROM v"):
            index[word].add(number)
        return index
    finally:
        database.close()


def question_words(texts: Sequence[str]) -> list[set[str]]:
    kept = (
        " ".join(word for word in re.findall(r"\w+", text.lower()) if word not in STOP_WORDS)
        for text in texts
    )
    words: list[set[str]] = [set() for _ in texts]
    for word, numbers in stems(kept).items():
        for number in numbers:
            words[number].add(word)
    return words


def ranked(
    texts: Index,
    added: Index,
    share_of_added: float,
    words: Iterable[str],
    scope: set[int],
    limit: int,
) -> list[int]:
    """Repeat the Weighted OR score. Only the text decides how rare a word is in the scope."""
    score: dict[int, float] = defaultdict(float)
    for word in sorted(words):
        found = texts.get(word, set()) & scope
        weight = math.log(1 + (len(scope) - len(found) + 0.5) / (len(found) + 0.5))
        for number in found:
            score[number] += weight
        for number in (added.get(word, set()) & scope) - found:
            score[number] += share_of_added * weight
    hits = (number for number, value in score.items() if value > 0)
    return sorted(hits, key=lambda number: (-round(score[number], 9), number))[:limit]


def read_pages() -> dict[str, list[str]]:
    """Read the PDFs once with the text path of the application."""
    if PAGES.exists():
        return dict(json.loads(PAGES.read_bytes()))
    logging.getLogger("pypdf").setLevel(logging.CRITICAL)
    pages: dict[str, list[str]] = {}
    for path in sorted(ORIGINALS.glob("*.pdf")):
        try:
            reader = PdfReader(path, strict=True)
            if not reader.is_encrypted:
                pages[path.name] = [_financial_page_text(each, 1_000_000) for each in reader.pages]
        except PyPdfError:
            print(f"skipped {path.name}", flush=True)
    FOLDER.mkdir(mode=0o700, exist_ok=True)
    save(PAGES, pages)
    return pages


@cache
def row_text(text: str) -> str:
    return key(without_note(text))


def contains(company: str, row: str) -> Callable[[Chunk], bool]:
    """Accept the complete row in any report of the company, because later ones repeat it."""
    return lambda chunk: company_of(chunk.file) == company and row in row_text(chunk.text)


def shows(file: str, pages: Sequence[int], marker: str) -> Callable[[Chunk], bool]:
    return lambda chunk: chunk.file == file and chunk.page in pages and marker in plain(chunk.text)


@cache
def plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def table_questions(corpus: dict[str, list[str]]) -> list[Question]:
    known = json.loads((LOCAL / HEADINGS).read_bytes())["columns"]
    questions = []
    for name in FILES.values():
        for page in json.loads((LOCAL / name).read_bytes())["pages"]:
            file, number = page["file"], page["page"]
            if file not in corpus:
                continue
            rows = {
                label: key(without_note(label)) + "".join(key(without_note(v)) for v in values)
                for _, _, label, values in table_rows(page, known)
            }
            texts = corpus[file][max(0, number - 1 - EARLIER_PAGES) : number]
            for each in candidates(page, texts, known):
                company = company_of(file)
                questions.append(
                    Question(
                        f"table, {each['group']} heading",
                        f"{file}:{number}",
                        f"What was {company}'s {each['label']} {period_of(each['column'])}?",
                        (contains(company, rows[each["label"]]),),
                    )
                )
    return questions


def reviewed_questions(corpus: dict[str, list[str]]) -> list[Question]:
    """Take the answerable questions whose sources are local and whose passages are in the text."""
    files = {plain(title_of(file)): file for file in corpus}
    questions: dict[str, Question] = {}
    for name in REVIEWED:
        data = json.loads((REPOSITORY_ROOT / "eval/local" / f"{name}.json").read_bytes())
        for case in data["cases"]:
            parts = []
            for target in case["context_targets"]:
                file = files.get(plain(data["sources"].get(target["source"], "")))
                for marker in map(plain, target["markers"]):
                    texts = corpus[file] if file else []
                    found = any(marker in plain(texts[n - 1]) for n in target["pages"] if texts)
                    parts.append(shows(file, target["pages"], marker) if file and found else None)
            if case["kind"] == "answer" and parts and None not in parts:
                text = case["question"]
                complete = tuple(each for each in parts if each)
                questions.setdefault(text, Question("reviewed", text, text, complete))
    return list(questions.values())


def reports(files: Iterable[str]) -> dict[UUID, tuple[str, Report]]:
    found = {}
    for file in files:
        company = company_of(file).lower()
        transcript = re.search(r"transcript|call", file, re.IGNORECASE)
        category = DocumentCategory.TRANSCRIPT if transcript else DocumentCategory.EARNINGS_BRIEF
        version = uuid5(NAMESPACE_URL, file)
        issuer = Issuer(uuid5(NAMESPACE_URL, company), company, None)
        found[version] = file, Report(version, title_of(file), category, (issuer,))
    return found


def chunk_contexts(chunks: Sequence[Chunk], variant: str) -> list[str]:
    if variant == "text":
        return [""] * len(chunks)
    contexts: list[str] = []
    for file in dict.fromkeys(chunk.file for chunk in chunks):
        own = [(chunk.page, chunk.text) for chunk in chunks if chunk.file == file]
        contexts += build_search_contexts(title_of(file), own)
    return contexts if variant != "title" else [each.split("\n")[0] for each in contexts]


def search(
    chunks: Sequence[Chunk],
    texts: Index,
    added: Index,
    share_of_added: float,
    questions: Sequence[Question],
) -> list[list[int]]:
    """Return the numbers of the hits for each question."""
    by_file: dict[str, set[int]] = defaultdict(set)
    for number, chunk in enumerate(chunks):
        by_file[chunk.file].add(number)
    everything = set(range(len(chunks)))
    known = reports(by_file)
    titles = [report for _, report in known.values()]
    result = []
    words = question_words([question.text for question in questions])
    for question, terms in zip(questions, words, strict=True):
        hits = ranked(texts, added, share_of_added, terms, everything, max(DEPTHS))
        _, version = resolve(question.text, titles, distinguish_calls=True)
        if version is not None:
            scope = by_file[known[version][0]]
            local = ranked(texts, added, share_of_added, terms, scope, LOCAL_LIMIT)
            hits = supplement(hits, local)
        result.append(list(hits))
    return result


def complete(chunks: Sequence[Chunk], hits: Iterable[int], question: Question) -> bool:
    return all(any(part(chunks[number]) for number in hits) for part in question.parts)


def candidate(chunks: Sequence[Chunk], number: int, rank: int = 1) -> SelectedRetrievalCandidate:
    """Describe a chunk like the application. Its number is its ID."""
    version = uuid5(NAMESPACE_URL, chunks[number].file)
    return SelectedRetrievalCandidate(
        chunk_id=UUID(int=number),
        document_id=version,
        document_version_id=version,
        structure_block_id=UUID(int=number),
        source_locator_kind=SourceLocatorKind.PDF_PAGE,
        page_number=chunks[number].page,
        text=chunks[number].text,
        raw_score=1.0,
        origin=RetrievalOrigin.LEXICAL,
        rank=rank,
        selection_rank=rank,
    )


def chunks_before(chunks: Sequence[Chunk], number: int) -> list[int]:
    """Return the chunks that the application reads to find the heading, nearest first."""
    row = chunks[number]
    found = []
    for earlier in range(number - 1, max(-1, number - TABLE_PAIR_CHUNK_LIMIT - 1), -1):
        if chunks[earlier].file != row.file or row.page - chunks[earlier].page > TABLE_PAIR_PAGES:
            break
        found.append(earlier)
    return found


def with_headings(chunks: Sequence[Chunk], hits: Sequence[int]) -> list[int]:
    """Apply step 2 of ADR-0030 to the hits that the answer model would get."""
    earlier = [
        NearbyPdfChunk(
            UUID(int=number),
            distance,
            LexicalSearchHit(
                **candidate(chunks, each).model_dump(exclude={"origin", "rank", "selection_rank"})
            ),
        )
        for number in hits
        for distance, each in enumerate(chunks_before(chunks, number), 1)
    ]
    # This trial measures only added headings, so it offers no later chunks.
    selected = complete_tables(
        "",
        tuple(candidate(chunks, number, rank) for rank, number in enumerate(hits, 1)),
        earlier,
        (),
        chunk_limit=DEPTHS[0],
        character_limit=M1_CONTEXT_CHARACTER_LIMIT,
        may_replace=True,
    )
    return [item.chunk_id.int for item in selected.candidates]


def heading_of(chunks: Sequence[Chunk], number: int) -> int | None:
    """Return the earlier chunk with the labels for the first rows of a chunk."""
    before = chunks_before(chunks, number)[::-1]
    match = match_table(
        [(chunks[each].page, chunks[each].text) for each in before],
        chunks[number].page,
        chunks[number].text,
    )
    return None if match is None else before[match.position]


def has_heading(chunks: Sequence[Chunk], number: int, hits: Sequence[int]) -> bool:
    """Accept a heading above the first row of the chunk or the chunk that the pair rule names."""
    lines = [" ".join(line.split()) for line in chunks[number].text.splitlines() if line.strip()]
    rows = [is_table_row(line) for line in lines]
    if any(index < rows.index(True) for index, _ in find_headings(lines, rows)):
        return True
    return heading_of(chunks, number) in hits


def print_headings(
    chunks: Sequence[Chunk], questions: Sequence[Question], found: Sequence[Sequence[int]]
) -> None:
    """Count complete questions, and table questions whose row comes with a heading."""
    groups = list(dict.fromkeys(question.group for question in questions))
    pairs = sum(heading_of(chunks, number) is not None for number in range(len(chunks)))
    print(f"  chunks whose rows continue an earlier table: {pairs}", flush=True)
    before = [hits[: DEPTHS[0]] for hits in found]
    after = [with_headings(chunks, hits) for hits in before]
    for name, shown in (("without added headings", before), ("with added headings", after)):
        counts = []
        for group in groups:
            own = [
                (question, hits)
                for question, hits in zip(questions, shown, strict=True)
                if question.group == group
            ]
            text = f"{group} {sum(complete(chunks, hits, each) for each, hits in own)}"
            if group.startswith("table"):
                paired = sum(
                    any(
                        each.parts[0](chunks[number]) and has_heading(chunks, number, hits)
                        for number in hits
                    )
                    for each, hits in own
                )
                text += f", with heading {paired}"
            counts.append(f"{text} of {len(own)}")
        print(f"  {name}, first {DEPTHS[0]}: {' | '.join(counts)}", flush=True)


def share(questions: Sequence[Question], found: Sequence[bool], group: str) -> float:
    """Average over places first, then over all of them."""
    places: dict[str, list[bool]] = defaultdict(list)
    for question, hit in zip(questions, found, strict=True):
        if question.group == group:
            places[question.place].append(hit)
    return sum(sum(each) / len(each) for each in places.values()) / len(places)


def main() -> None:
    corpus = read_pages()
    questions = table_questions(corpus) + reviewed_questions(corpus)
    groups = list(dict.fromkeys(question.group for question in questions))
    for group in groups:
        own = [question for question in questions if question.group == group]
        print(f"{group}: {len(own)} questions, {len({each.place for each in own})} places")
    for rule, ranges in RULES.items():
        chunks = [
            Chunk(file, number, text[start:end])
            for file, texts in corpus.items()
            for number, text in enumerate(texts, start=1)
            for start, end in ranges(text)
        ]
        print(f"\n{rule}: {len(chunks)} chunks", flush=True)
        texts = stems(chunk.text for chunk in chunks)
        before: list[bool] = []
        found: list[list[int]] = []
        for name, words, share_of_added in VARIANTS:
            added = stems(chunk_contexts(chunks, words))
            found = search(chunks, texts, added, share_of_added, questions)
            result = {
                depth: [
                    complete(chunks, hits[:depth], question)
                    for question, hits in zip(questions, found, strict=True)
                ]
                for depth in DEPTHS
            }
            counts = [
                f"{group} "
                + " / ".join(f"{share(questions, result[d], group):.0%}" for d in DEPTHS)
                for group in groups
            ]
            now = [
                hit
                for question, hit in zip(questions, result[DEPTHS[0]], strict=True)
                if question.group == "reviewed"
            ]
            before = before or now
            gained = sum(new and not old for new, old in zip(now, before, strict=True))
            lost = sum(old and not new for new, old in zip(now, before, strict=True))
            print(f"  {name}: {' | '.join(counts)} (+{gained} -{lost})", flush=True)
        # The last variant is the one that ADR-0030 proposes.
        print_headings(chunks, questions, found)


if __name__ == "__main__":
    main()
