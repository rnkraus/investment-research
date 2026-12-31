"""Assign the values of a continued PDF table to its columns and find the row a question names.

The values are copied from the original rows. They only show which value belongs to which column
and are no evidence.
"""

import re
from collections.abc import Iterator, Sequence
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict, Field

from .pdf_table_columns import names_period
from .search_context import LINE_LIMIT, PERIOD, is_table_row, row_values
from .value_positions import UNKNOWN_EDGE, assign_columns, column_edges, value_ends

# Enough for the few rows that one question or statement is about.
ASSIGNED_ROW_LIMIT = 4
# Rows with an empty cell that the answer model gets, because counting their values misleads.
_GAP_ROW_LIMIT = 12
_NUMBER = re.compile(r"\d[\d,.]*")
_WORD = re.compile(r"[^\W\d_]+")
_DASH = re.compile(r"[\u2212\u2013\u2014-]")
_CURRENCY = re.compile(r"[$\u20ac\u00a3\u00a5\u20a9]")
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


def is_value_row(line: str) -> bool:
    """Recognize a table row, but not a forecast such as "EPS: $1.85 - $2.25".

    Each range is one value, although it reads like two amounts beside an empty cell.
    """
    return is_table_row(line) and not _only_ranges(row_values(line)[1])


def _only_ranges(values: Sequence[str]) -> bool:
    """Return whether all values form ranges. Without signs, a dash may be an empty cell."""
    return len(values) % 3 == 0 and all(
        _DASH.fullmatch(dash) and _same_kind(low, high)
        for low, dash, high in zip(values[::3], values[1::3], values[2::3], strict=True)
    )


def _same_kind(low: str, high: str) -> bool:
    """Compare the signs of two amounts. One sign can count for both: "$1.85 - 2.25", "58 - 60%"."""
    return (_CURRENCY.search(low) is not None) != ("%" in high)


class TableRow(BaseModel):
    """One row of a table part with a value or an empty cell for every column.

    Without values the row is unclear, because nobody can tell their columns.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    start: int = Field(ge=0, strict=True)
    end: int = Field(gt=0, strict=True)
    label: str = Field(repr=False)
    values: tuple[str | None, ...] = Field(default=(), repr=False)


class _Line(NamedTuple):
    start: int
    end: int
    text: str
    label: str
    values: tuple[str, ...]
    # The printed edges of the values, or nothing if they are not known.
    edges: tuple[int, ...]


def _lines(text: str, edges: Sequence[int] | None) -> Iterator[_Line]:
    ends = value_ends(text)
    # Positions of an older rule for numbers do not fit any more and count as unknown.
    known = edges is not None and len(edges) == len(ends)
    positions = list(zip(ends, edges or (), strict=True)) if known else []
    offset = passed = 0
    for raw in text.splitlines(keepends=True):
        start = offset + len(raw) - len(raw.lstrip())
        offset += len(raw)
        before = passed
        while passed < len(positions) and positions[passed][0] <= offset:
            passed += 1
        if line := " ".join(raw.split()):
            label, values = row_values(line)
            own = tuple(edge for _, edge in positions[before:passed])
            placed = own[-len(values) :] if values and len(own) >= len(values) else ()
            yield _Line(start, start + len(raw.strip()), line, label, values, placed)


def table_columns(text: str, count: int, edges: Sequence[int] | None) -> tuple[int, ...] | None:
    """Return the printed edge of every column, read from the rows with a value for each."""
    return column_edges(
        [
            line.edges
            for line in _lines(text, edges)
            if len(line.values) == count and line.edges and is_value_row(line.text)
        ]
    )


def _cells(line: _Line, columns: Sequence[int]) -> tuple[str, tuple[str | None, ...]] | None:
    """Assign the values of a line by their printed position. A number before is a footnote."""
    if len(line.edges) != len(line.values) or PERIOD.search(line.text):
        return None
    margin = columns[0] - (columns[1] - columns[0]) // 2
    marks = 0
    while marks < len(line.edges) and UNKNOWN_EDGE != line.edges[marks] < margin:
        marks += 1
    values = line.values[marks:]
    if len(values) < 2 or _only_ranges(values):
        return None
    found = assign_columns(line.edges[marks:], columns)
    if found is None:
        return None
    cells: list[str | None] = [None] * len(columns)
    for column, value in zip(found, values, strict=True):
        cells[column] = value
    return " ".join((line.label, *line.values[:marks])).strip(), tuple(cells)


def read_rows(
    text: str,
    count: int,
    edges: Sequence[int] | None = None,
    columns: Sequence[int] | None = None,
) -> tuple[TableRow, ...]:
    """Read the rows of a table part with `count` columns.

    With the printed edges of the columns, the position of a value decides, also if a cell is empty.
    Otherwise a row needs one value for every column.
    """
    rows = []
    above = ""
    for line in _lines(text, edges):
        label = line.label
        cells: tuple[str | None, ...] = ()
        if columns is not None:
            if (found := _cells(line, columns)) is not None:
                label, cells = found
        elif len(line.values) == count and is_value_row(line.text):
            cells = line.values
        if cells:
            goes_on = label[:1].islower() or _OPEN_END.search(above) is not None
            label = f"{above} {label}".strip() if above and goes_on else label
        if cells or (
            line.values
            and (
                columns is not None
                or len(line.values) != count
                or (is_table_row(line.text) and not is_value_row(line.text))
            )
            and any(letter.isalpha() for letter in line.text)
            and not names_period(line.text)
        ):
            rows.append(TableRow(start=line.start, end=line.end, label=label, values=cells))
        above = line.text if not line.values and len(line.text) <= LINE_LIMIT else ""
    return tuple(rows)


def _assign(row: TableRow, columns: Sequence[str]) -> str:
    cells = (
        f"{column}: {value}"
        for column, value in zip(columns, row.values, strict=True)
        if value is not None
    )
    return " | ".join((row.label, *cells))


def _numbers(text: str) -> set[str]:
    return {number.rstrip(".,").replace(",", "") for number in _NUMBER.findall(text)}


def stated_rows(
    rows: Sequence[TableRow], columns: Sequence[str], statement: str
) -> tuple[str, ...]:
    """Write out the values of the rows that share a number with a statement."""
    stated = _numbers(statement)
    found = [
        _assign(row, columns)
        for row in rows
        if row.label
        and row.values
        and not stated.isdisjoint(_numbers(" ".join(filter(None, row.values))))
    ]
    return tuple(found[:ASSIGNED_ROW_LIMIT])


def _asked_words(label: str, question: frozenset[str]) -> int:
    """Count the words of a row label if the question names all of them."""
    words = _words(label)
    return len(words) if words <= question and words - _GENERIC_WORDS else 0


def asked_words(text: str, count: int, question: str) -> int:
    """Return the length of the longest row label whose words all stand in the question."""
    asked = _words(question)
    return max(
        (_asked_words(row.label, asked) for row in read_rows(text, count) if row.values), default=0
    )


def asked_rows(rows: Sequence[TableRow], columns: Sequence[str], question: str) -> tuple[str, ...]:
    """Write out the values of the row that the question names best.

    If several rows share this label, only the sections above them could tell them apart. An amount
    and its share in percent may stand side by side, because the values show which is which.
    """
    asked = _words(question)
    named = [(_asked_words(row.label, asked), row) for row in rows if row.values]
    best = max((count for count, _ in named), default=0)
    if not best:
        return ()
    found = [row for count, row in named if count == best]
    kinds = {
        (row.label, all(value is None or "%" in value for value in row.values)) for row in found
    }
    if len(kinds) != len(found):
        return ()
    return tuple(_assign(row, columns) for row in found)[:ASSIGNED_ROW_LIMIT]


def shown_rows(
    rows: Sequence[TableRow], columns: Sequence[str], question: str
) -> tuple[tuple[str, ...], tuple[TableRow, ...]]:
    """Return the written rows for the answer model and the rows that it must not use.

    These are the row that the question names and the rows with an empty cell.
    """
    gaps = [row for row in rows if row.label and None in row.values]
    asked = asked_rows(rows, columns, question)
    written = (*asked, *(_assign(row, columns) for row in gaps[:_GAP_ROW_LIMIT]))
    left = {row.start for row in gaps[_GAP_ROW_LIMIT:]}
    unsure = tuple(row for row in rows if not row.values or row.start in left)
    return tuple(dict.fromkeys(written)), unsure
