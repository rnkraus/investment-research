"""Measure whether keyword search finds table pages that are images, with and without OCR text.

The run repeats the Weighted OR ranking of the application on local PDFs and on the stored OCR
readings. It needs no app, network or model. The image pages are the ones read in the OCR
tests, not all of the archive. The console shows counts only.
"""

import json
import re
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from typing import NamedTuple

from investment_research.infrastructure.parsing.media import _source_ranges
from investment_research.infrastructure.search.postgresql import CONTEXT_WEIGHT
from investment_research.modules.search.image_text import (
    IMAGE_TEXT_HIT_LIMIT,
    MIN_WORD_SHARE,
    rank_pages,
)
from investment_research.modules.search.page_context import term_weights
from scripts.pdf_image_text_trial import replay
from scripts.pdf_ocr_trial import LOCAL
from scripts.pdf_table_answer_trial import period_of, title_of
from scripts.pdf_table_search_trial import (
    Chunk,
    Index,
    Question,
    company_of,
    question_words,
    ranked,
    read_pages,
    reviewed_questions,
    search,
    stems,
)
from scripts.pdf_table_trial import OCR_FILES, key

NATIVE_DEPTHS = (8, 20)
IMAGE_DEPTHS = (1, 3, 10)
SHARES = (0.0, MIN_WORD_SHARE, 0.7)
_PAGE = re.compile(r"PDF (\d+) page (\d+)")


class ImagePage(NamedTuple):
    pdf: int
    page: int
    text: str


def words_of(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]{3,}", text.lower()))


def stored_lines() -> dict[tuple[int, int], set[str]]:
    """Return the words of the full pages. They include the native text beside the images."""
    result = {}
    for name in OCR_FILES.values():
        for row in json.loads((LOCAL / name).read_bytes())["rapidocr"]["pages"]:
            match = _PAGE.fullmatch(row["page"])
            assert match is not None
            place = int(match[1]), int(match[2])
            result[place] = words_of(" ".join(line[0] for line in row["lines"]))
    return result


def find_files(
    pages: Mapping[tuple[int, int], set[str]], corpus: Mapping[str, Sequence[str]]
) -> dict[int, str]:
    """Match the numbered PDFs of the OCR tests to the files whose native text they show."""
    by_pdf: dict[int, dict[int, set[str]]] = defaultdict(dict)
    for (pdf, page), words in pages.items():
        by_pdf[pdf][page] = words
    result = {}
    for pdf, read in by_pdf.items():
        shares = []
        for file, texts in corpus.items():
            if max(read) > len(texts):
                continue
            native = {page: words_of(texts[page - 1]) for page in read}
            total = sum(map(len, native.values()))
            shown = sum(len(words & read[page]) for page, words in native.items())
            if total:
                shares.append((shown / total, total, file))
        share, total, file = max(shares)
        if share >= 0.8 and total >= 5:
            result[pdf] = file
    return result


def questions_for(files: Mapping[int, str]) -> tuple[list[Question], list[tuple[str, int, str]]]:
    """Ask for each value of the reference tables. Claude read them, no person checked them."""
    questions, targets = [], []
    for entry in json.loads((LOCAL / "pdf-table-reference.json").read_bytes())["pages"]:
        file, page = files[entry["pdf"]], entry["page"]
        for table in entry["tables"]:
            for label, *values in table["rows"]:
                for value, column in zip(values, table["columns"], strict=True):
                    if not value:
                        continue
                    text = f"What was {company_of(file)}'s {label} {period_of(column)}?"
                    questions.append(Question("image table", f"{file}:{page}", text, ()))
                    targets.append((file, page, key(label) + "|" + key(value)))
    return questions, targets


def share(questions: Sequence[Question], found: Sequence[bool]) -> str:
    """Average over pages first, so that a long table does not dominate."""
    places: dict[str, list[bool]] = defaultdict(list)
    for question, hit in zip(questions, found, strict=True):
        places[question.place].append(hit)
    return f"{sum(sum(each) / len(each) for each in places.values()) / len(places):.0%}"


def holds_value(chunk: Chunk, target: tuple[str, int, str]) -> bool:
    """Accept any text of the company that shows the label and the value."""
    label, value = target[2].split("|")
    text = key(chunk.text)
    return company_of(chunk.file) == company_of(target[0]) and label in text and value in text


def application_hits(texts: Index, words: set[str], count: int, least: float) -> list[int]:
    """Rank the image pages with the rule of the application."""
    held = {
        (number,): frozenset(word for word in words if number in texts.get(word, ()))
        for number in range(count)
    }
    weights = term_weights(frozenset(words), held.values())
    return [n for (n,) in rank_pages(held, weights, IMAGE_TEXT_HIT_LIMIT, min_share=least)]


def main() -> None:
    corpus = read_pages()
    files = find_files(stored_lines(), corpus)
    pages = []
    for sample in OCR_FILES:
        for name, reading in replay(sample).items():
            match = _PAGE.fullmatch(name)
            assert match is not None
            pages.append(ImagePage(int(match[1]), int(match[2]), reading.text))
    questions, targets = questions_for(files)
    print(f"{len(questions)} questions about {len({q.place for q in questions})} pages")

    chunks = [
        Chunk(file, number, text[start:end])
        for file, texts in corpus.items()
        for number, text in enumerate(texts, start=1)
        for start, end in _source_ranges(text)
    ]
    found = search(chunks, stems(chunk.text for chunk in chunks), {}, 0.0, questions)
    on_page = [
        [(chunks[n].file, chunks[n].page) == target[:2] for n in hits]
        for hits, target in zip(found, targets, strict=True)
    ]
    with_value = [
        [holds_value(chunks[n], target) for n in hits]
        for hits, target in zip(found, targets, strict=True)
    ]
    print(f"native text, {len(chunks)} chunks")
    for depth in NATIVE_DEPTHS:
        shares = [
            share(questions, [any(e[:depth]) for e in hits]) for hits in (on_page, with_value)
        ]
        print(f"  first {depth}: page {shares[0]}, label and value {shares[1]}")

    def native(page: ImagePage) -> str:
        file = files.get(page.pdf)
        return "" if file is None else corpus[file][page.page - 1]

    def title(page: ImagePage) -> str:
        return title_of(files.get(page.pdf, ""))

    variants: dict[str, Callable[[ImagePage], str]] = {
        "image text only": lambda page: "",
        "with title": title,
        "with title and native text of the page": lambda page: f"{title(page)}\n{native(page)}",
    }
    texts = stems(page.text for page in pages)
    words = question_words([question.text for question in questions])
    everything = set(range(len(pages)))

    def right_pages(hits: Sequence[Sequence[int]]) -> str:
        right = [
            [(files.get(pages[n].pdf), pages[n].page) == target[:2] for n in numbers]
            for numbers, target in zip(hits, targets, strict=True)
        ]
        return ", ".join(
            f"first {depth} {share(questions, [any(e[:depth]) for e in right])}"
            for depth in IMAGE_DEPTHS
        )

    print(f"image text, {len(pages)} pages")
    for name, context in variants.items():
        added = stems(map(context, pages))
        found = [ranked(texts, added, CONTEXT_WEIGHT, each, everything, 10) for each in words]
        print(f"  {name}: {right_pages(found)}")

    # The reviewed questions have their answer in native text. Most image hits are noise there.
    others = question_words([each.text for each in reviewed_questions(corpus)])
    print(f"search of the application, {len(others)} questions about native text for comparison")
    for least in SHARES:
        found, noise = (
            [application_hits(texts, each, len(pages), least) for each in group]
            for group in (words, others)
        )
        mean = sum(map(len, noise)) / len(noise)
        print(f"  share {least}: {right_pages(found)}. Other questions: {mean:.1f} pages shown")


if __name__ == "__main__":
    main()
