"""Assign the values of a continued PDF table to its columns and find the row a question names.

The values are copied from the original rows. They only show which value belongs to which column
and are no evidence.
"""

import re
from collections.abc import Iterator, Sequence

from .search_context import LINE_LIMIT, is_table_row, row_values

# Enough for the few rows that one question or statement is about.
ASSIGNED_ROW_LIMIT = 4
_NUMBER = re.compile(r"\d[\d,.]*")
_WORD = re.compile(r"[^\W\d_]+")
# These words alone do not say what a row is about.
_GENERIC_WORDS = frozenset(
    {"and", "for", "from", "in", "net", "of", "on", "or", "other", "per", "the", "total"}
)
# A line that ends like this goes on in the next one.
_OPEN_END = re.compile(r"(?:,|\b(?:and|by|for|from|in|of|on|or|per|the|to|with))$", re.IGNORECASE)


def _words(text: str) -> frozenset[str]:
    """Return the words of a text without a plural ending."""
    return frozenset(
        word if len(word) < 4 or word.endswith("ss") else word.removesuffix("s")
        for word in _WORD.findall(text.casefold())
    )


def _rows(text: str, count: int) -> Iterator[tuple[str, tuple[str, ...]]]:
    """Yield the label and values of each row that has one value for every column."""
    above = ""
    for line in filter(None, (" ".join(each.split()) for each in text.splitlines())):
        label, values = row_values(line)
        if is_table_row(line) and len(values) == count:
            goes_on = label[:1].islower() or _OPEN_END.search(above) is not None
            yield (f"{above} {label}" if above and goes_on else label), values
        above = line if not values and len(line) <= LINE_LIMIT else ""


def _assign(label: str, values: Sequence[str], columns: Sequence[str]) -> str:
    cells = (f"{column}: {value}" for column, value in zip(columns, values, strict=True))
    return " | ".join((label, *cells))


def _numbers(text: str) -> set[str]:
    return {number.rstrip(".,").replace(",", "") for number in _NUMBER.findall(text)}


def stated_rows(text: str, columns: Sequence[str], statement: str) -> tuple[str, ...]:
    """Assign the values of the rows that share a number with a statement."""
    stated = _numbers(statement)
    found = [
        _assign(label, values, columns)
        for label, values in _rows(text, len(columns))
        if not stated.isdisjoint(_numbers(" ".join(values)))
    ]
    return tuple(found[:ASSIGNED_ROW_LIMIT])


def _asked_words(label: str, question: frozenset[str]) -> int:
    """Count the words of a row label if the question names all of them."""
    words = _words(label)
    return len(words) if words <= question and words - _GENERIC_WORDS else 0


def asked_words(text: str, columns: Sequence[str], question: str) -> int:
    """Return the length of the longest row label whose words all stand in the question."""
    asked = _words(question)
    return max((_asked_words(label, asked) for label, _ in _rows(text, len(columns))), default=0)


def asked_rows(text: str, columns: Sequence[str], question: str) -> tuple[str, ...]:
    """Assign the values of the row that the question names best.

    If several rows share this label, only the sections above them could tell them apart.
    """
    asked = _words(question)
    rows = [(_asked_words(label, asked), label, each) for label, each in _rows(text, len(columns))]
    best = max((count for count, _, _ in rows), default=0)
    found = {label: each for count, label, each in rows if 0 < count == best}
    if len(found) != sum(0 < count == best for count, _, _ in rows):
        return ()
    return tuple(_assign(*row, columns) for row in found.items())[:ASSIGNED_ROW_LIMIT]
