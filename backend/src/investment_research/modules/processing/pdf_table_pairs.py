"""Link rows of a PDF table to their column labels in an earlier chunk.

Search words may name the heading of another table because they only influence the ranking. A pair
can support a claim. It is refused if the number of columns differs, if any other period stands in
between or if too much text stands in between. It can still be wrong, so it never proves a value.
"""

from collections import Counter
from collections.abc import Sequence
from typing import NamedTuple, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .search_context import (
    CARRIED_PAGES,
    LINE_LIMIT,
    PERIOD,
    count_columns,
    find_headings,
    is_table_row,
)

TABLE_PAIR_VERSION = "table-pairs-v1"
TABLE_PAIR_PAGES = CARRIED_PAGES
# Both the search and the evidence check read at most this many earlier chunks.
TABLE_PAIR_CHUNK_LIMIT = 96
TABLE_PAIR_TEXT_LIMIT = 1_500
# A heading in a narrow column takes one line for every month and every year.
_LABEL_LINES = 12


class TableMatch(NamedTuple):
    """Labels in an earlier chunk and the end of the rows they apply to in the later one.

    `lines_between` ends with the last chunk before the rows. See `lines_before_quote`.
    """

    position: int
    label_start: int
    label_end: int
    rows_end: int
    lines_between: str


class PdfTablePair(BaseModel):
    """Canonical position of the labels for the rows of one block. It is no evidence itself."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    heading_block_id: UUID
    label_start: int = Field(ge=0, strict=True)
    label_end: int = Field(gt=0, strict=True)
    rows_end: int = Field(gt=0, strict=True)
    lines_between: str = Field(max_length=TABLE_PAIR_TEXT_LIMIT, repr=False)

    @model_validator(mode="after")
    def require_visible_labels(self) -> Self:
        if self.label_end <= self.label_start:
            raise ValueError("table labels must have an ordered range")
        return self


class _Lines(NamedTuple):
    starts: list[int]
    texts: list[str]
    rows: list[bool]


def _read(text: str) -> _Lines:
    starts, texts = [], []
    position = 0
    for line in text.splitlines(keepends=True):
        if visible := " ".join(line.split()):
            starts.append(position + len(line) - len(line.lstrip()))
            texts.append(visible)
        position += len(line)
    return _Lines(starts, texts, [is_table_row(line) for line in texts])


def _usual_columns(texts: Sequence[str], rows: Sequence[bool]) -> int:
    counts = Counter(count_columns(text) for text, row in zip(texts, rows, strict=True) if row)
    return max(counts, key=lambda count: (counts[count], count), default=0)


def _other_lines(texts: Sequence[str]) -> list[str]:
    """Keep every line that could start another table."""
    return [text[:LINE_LIMIT] for text in texts if not is_table_row(text)]


def _names_a_period(texts: Sequence[str]) -> bool:
    return any(PERIOD.search(text) for text in texts)


def match_table(earlier: Sequence[tuple[int, str]], page: int, text: str) -> TableMatch | None:
    """Find the column labels for the rows at the start of a chunk, or refuse if in doubt.

    `earlier` holds the preceding chunks of the same document in order, each with its page.
    """
    own = _read(text)
    if True not in own.rows:
        return None
    first = own.rows.index(True)
    # A period above the first row belongs to its own heading, also if that was not recognized.
    stop = next((i for i, line in enumerate(own.texts) if PERIOD.search(line)), len(own.texts))
    if stop <= first:
        return None
    columns = _usual_columns(own.texts[first:stop], own.rows[first:stop])
    rows_end = own.starts[stop] if stop < len(own.texts) else len(text)
    above = sum(len(line) + 1 for line in _other_lines(own.texts[:first]))
    between: list[str] = []
    for position in range(len(earlier) - 1, -1, -1):
        number, chunk = earlier[position]
        if not 0 <= page - number <= TABLE_PAIR_PAGES:
            return None
        lines = _read(chunk)
        headings = list(find_headings(lines.texts, lines.rows))
        start, end = headings[-1] if headings else (0, 0)
        if _names_a_period(lines.texts[end:]):
            return None
        between = _other_lines(lines.texts[end:]) + between
        if above + sum(len(line) + 1 for line in between) > TABLE_PAIR_TEXT_LIMIT:
            return None
        if not headings:
            continue
        if _usual_columns(lines.texts[end:], lines.rows[end:]) != columns:
            return None
        return TableMatch(
            position=position,
            label_start=lines.starts[_first_label(lines, start)],
            label_end=lines.starts[end],
            rows_end=rows_end,
            lines_between="\n".join(between),
        )
    return None


def _first_label(lines: _Lines, period: int) -> int:
    """Go up to the first period of the same heading, which can span several short lines."""
    first = period
    for index in range(period - 1, max(-1, period - _LABEL_LINES - 1), -1):
        if lines.rows[index] or len(lines.texts[index]) > LINE_LIMIT:
            break
        if PERIOD.search(lines.texts[index]):
            first = index
    return first


def lines_before_quote(text: str, start: int) -> str:
    """Return the lines above a quote in its own chunk that could start another table."""
    return "\n".join(_other_lines(_read(text[:start]).texts))


def has_table_row(text: str) -> bool:
    return any(is_table_row(line) for line in text.splitlines())
