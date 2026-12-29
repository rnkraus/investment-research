"""Write the citable table rows of one page image from its checked reading."""

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Sequence
from typing import NamedTuple

from .domain import SEARCH_CONTEXT_LIMIT
from .image_evidence import (
    MAX_IMAGE_EVIDENCE_CHARACTERS,
    ImageEvidenceMark,
    ImageEvidenceText,
)
from .image_text import ImagePageText, ImageTableValue
from .pdf_table_units import pdf_page_table_unit_header
from .table_positions import numbers, rows_of

# A quote must hold a whole line. This is the limit of one citable unit.
MAX_ROW_CHARACTERS = 800

_WORD = re.compile(r"[^\W_]+(?:[.,][^\W_]+)*%?")


class NativePage(NamedTuple):
    """The rows and all words of one page of the text layer."""

    rows: tuple[tuple[str, frozenset[str]], ...]
    words: str


def read_native_page(text: str) -> NativePage:
    """Attach numbers that stand on lines of their own to the line above them."""
    rows: list[tuple[str, set[str]]] = []
    for line in text.splitlines():
        found = set(numbers([line]))
        if rows and found and not any(sign.isalpha() for sign in line):
            rows[-1][1].update(found)
        elif line.strip():
            rows.append((_words(line), found))
    return NativePage(tuple((key, frozenset(found)) for key, found in rows if found), _words(text))


def build_image_evidence(
    reading: ImagePageText, native: Iterable[NativePage]
) -> tuple[ImageEvidenceText, ...]:
    """Keep only values with a row label and a heading that the text layer does not cover.

    The text layer is the better source. If it has the same row and heading with another number,
    the two may disagree. Nothing decides that here, so the value is left out.
    """
    pages = tuple(native)
    values = [value for value in _unique(reading.values) if not _covered(value, pages)]
    return tuple(_parts(_lines(values)))


def image_unit_header(reading: ImagePageText) -> str | None:
    """Return a scale such as "(in millions)" if it is the only one on the page."""
    lines = "\n".join(line.text for row in reading.rows for line in row)
    return pdf_page_table_unit_header((lines,))


def image_search_words(reading: ImagePageText) -> str | None:
    """Return the first words of the page, such as its title. They are never evidence."""
    text = " ".join(reading.text.split())
    if len(text) > SEARCH_CONTEXT_LIMIT:
        text = text[: SEARCH_CONTEXT_LIMIT + 1].rpartition(" ")[0] or text[:SEARCH_CONTEXT_LIMIT]
    return text or None


def _unique(values: Sequence[ImageTableValue]) -> list[ImageTableValue]:
    """Leave out rows and headings that name two different numbers, as in two similar tables."""
    found: dict[tuple[str, str], set[str]] = defaultdict(set)
    for value in values:
        found[_words(value.row), _words(value.column)].update(_numbers(value))
    seen: set[tuple[str, str]] = set()
    kept = []
    for value in values:
        key = _words(value.row), _words(value.column)
        if len(found[key]) == 1 and all(key) and key not in seen:
            seen.add(key)
            kept.append(value)
    return kept


def _covered(value: ImageTableValue, pages: Sequence[NativePage]) -> bool:
    label, column = _words(value.row), _words(value.column)
    for page in pages:
        for key, found in page.rows:
            if not re.match(rf"{re.escape(label)}(?:\s+\W*\d|$)", key):
                continue
            if found & _numbers(value) or f" {column} " in f" {page.words} ":
                return True
    return False


def _lines(values: Sequence[ImageTableValue]) -> Iterator[ImageEvidenceText]:
    """Write one line per row and height. Rows of two tables side by side stay apart."""
    boxed = [
        (each.value, each.box.left, each.box.top, each.box.right, each.box.bottom, each)
        for each in values
    ]
    for height in rows_of(boxed):
        by_label: dict[str, list[ImageTableValue]] = defaultdict(list)
        for *_, value in sorted(height, key=lambda item: item[1]):
            by_label[_clean(value.row)].append(value)
        for label, row in by_label.items():
            yield from _line(label, row)


def _line(label: str, row: Sequence[ImageTableValue]) -> Iterator[ImageEvidenceText]:
    text, marks = label, list[ImageEvidenceMark]()
    for value in row:
        number = _clean(value.value)
        addition = f" | {_clean(value.column)}: {number}"
        if len(label) + len(addition) > MAX_ROW_CHARACTERS:
            continue
        if len(text) + len(addition) > MAX_ROW_CHARACTERS:
            yield ImageEvidenceText(text=text, marks=tuple(marks))
            text, marks = label, []
        text += addition
        marks.append(ImageEvidenceMark(start=len(text) - len(number), end=len(text), box=value.box))
    if marks:
        yield ImageEvidenceText(text=text, marks=tuple(marks))


def _parts(lines: Iterable[ImageEvidenceText]) -> Iterator[ImageEvidenceText]:
    """Pack whole lines, so that a long table does not fill the context of an answer."""
    text, marks = "", list[ImageEvidenceMark]()
    for line in lines:
        if text and len(text) + 1 + len(line.text) > MAX_IMAGE_EVIDENCE_CHARACTERS:
            yield ImageEvidenceText(text=text, marks=tuple(marks))
            text, marks = "", []
        offset = len(text) + 1 if text else 0
        text = f"{text}\n{line.text}" if text else line.text
        marks.extend(
            ImageEvidenceMark(start=offset + mark.start, end=offset + mark.end, box=mark.box)
            for mark in line.marks
        )
    if marks:
        yield ImageEvidenceText(text=text, marks=tuple(marks))


def _numbers(value: ImageTableValue) -> frozenset[str]:
    return frozenset(Counter(numbers([value.value])))


def _words(text: str) -> str:
    return " ".join(_WORD.findall(text.casefold()))


def _clean(text: str) -> str:
    return " ".join(text.split())
