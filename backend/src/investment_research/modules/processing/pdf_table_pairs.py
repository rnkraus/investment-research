"""Link rows of a PDF table to their column labels in an earlier chunk.

Search words may name the heading of another table because they only influence the ranking. A pair
can support a claim. It is refused if the period of any column stays unclear, if the number of
columns differs, if another period stands in between or if too much text stands in between. It can
still be wrong, so it never proves a value.
"""

from collections import Counter
from collections.abc import Sequence
from typing import NamedTuple, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .pdf_table_columns import is_label_part, is_sentence, name_columns, names_period
from .search_context import CARRIED_PAGES, LINE_LIMIT, count_columns, is_table_row

TABLE_PAIR_VERSION = "table-pairs-v3"
TABLE_PAIR_PAGES = CARRIED_PAGES
# Both the search and the evidence check read at most this many earlier chunks.
TABLE_PAIR_CHUNK_LIMIT = 96
TABLE_PAIR_TEXT_LIMIT = 1_500
# A heading in a narrow column takes one line for every month and every year.
_LABEL_LINES = 12
# Titles such as "Assets" that may stand between the labels and the first row.
_TITLE_LINES = 3
# A row label that names a date can take two lines before its values.
_WRAPPED_LINES = 2


class TableMatch(NamedTuple):
    """Labels in an earlier chunk and the end of the rows they apply to in the later one.

    `columns` names every column from left to right. `lines_between` ends with the last chunk before
    the rows. See `lines_before_quote`.
    """

    position: int
    label_start: int
    label_end: int
    rows_end: int
    lines_between: str
    columns: tuple[str, ...]


class PdfTablePair(BaseModel):
    """Canonical position of the labels for the rows of one block. It is no evidence itself."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    heading_block_id: UUID
    label_start: int = Field(ge=0, strict=True)
    label_end: int = Field(gt=0, strict=True)
    rows_end: int = Field(gt=0, strict=True)
    lines_between: str = Field(max_length=TABLE_PAIR_TEXT_LIMIT, repr=False)
    columns: tuple[str, ...] = Field(min_length=1, repr=False)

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


def _periods(lines: _Lines) -> list[int]:
    """Return the lines that name a period, without row labels such as "issued (as of May 3,"."""
    return [
        index
        for index, text in enumerate(lines.texts)
        if names_period(text)
        and not (
            is_sentence(text)
            and not text.endswith(".")
            and True in lines.rows[index + 1 : index + 1 + _WRAPPED_LINES]
        )
    ]


def _next_label_part(lines: _Lines, start: int) -> int | None:
    """Skip titles such as "Revenue by End Market" that stand between two parts of the labels."""
    for index in range(start, min(start + _TITLE_LINES + 1, len(lines.texts))):
        if lines.rows[index] or is_sentence(lines.texts[index]):
            return None
        if is_label_part(lines.texts[index]):
            return index
    return None


def _last_labels(lines: _Lines, period: int) -> tuple[int, int] | None:
    """Return the range of the labels around the last period of a chunk.

    Titles between the labels and the first row, such as "Assets", are no part of it.
    """
    if is_sentence(lines.texts[period]):
        return None
    start = period
    for index in range(period - 1, max(-1, period - _LABEL_LINES - 1), -1):
        if lines.rows[index] or is_sentence(lines.texts[index]):
            break
        if names_period(lines.texts[index]) or is_label_part(lines.texts[index]):
            start = index
    end = period + 1
    while part := _next_label_part(lines, end):
        end = part + 1
    if True in lines.rows[end:] and lines.rows.index(True, end) - end > _TITLE_LINES:
        return None
    return start, end


def ends_with_open_table(text: str) -> bool:
    """Return whether a chunk holds column labels that later rows without labels could use."""
    lines = _read(text)
    periods = _periods(lines)
    return bool(periods) and _last_labels(lines, periods[-1]) is not None


def closes_table(text: str) -> bool:
    """Return whether a chunk names a period, so that later rows cannot use labels before it."""
    return bool(_periods(_read(text)))


def names_columns(text: str) -> bool:
    """Return whether a text has a line with a period that is no row and no sentence."""
    lines = _read(text)
    return any(not is_sentence(lines.texts[index]) for index in _periods(lines))


def match_table(earlier: Sequence[tuple[int, str]], page: int, text: str) -> TableMatch | None:
    """Find the column labels for the rows at the start of a chunk, or refuse if in doubt.

    `earlier` holds the preceding chunks of the same document in order, each with its page.
    """
    own = _read(text)
    if True not in own.rows:
        return None
    first = own.rows.index(True)
    # A period above the first row belongs to its own heading, also if that was not recognized.
    stop = next(iter(_periods(own)), len(own.texts))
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
        periods = _periods(lines)
        labels = _last_labels(lines, periods[-1]) if periods else None
        if periods and labels is None:
            return None
        start, end = labels or (0, 0)
        between = _other_lines(lines.texts[end:]) + between
        if above + sum(len(line) + 1 for line in between) > TABLE_PAIR_TEXT_LIMIT:
            return None
        if labels is None:
            continue
        names = name_columns(lines.texts[start:end], columns)
        # Labels at the end of a chunk have no rows of their own to compare.
        if names is None or _usual_columns(lines.texts[end:], lines.rows[end:]) not in (0, columns):
            return None
        return TableMatch(
            position=position,
            label_start=lines.starts[start],
            label_end=lines.starts[end] if end < len(lines.texts) else len(chunk),
            rows_end=rows_end,
            lines_between="\n".join(between),
            columns=names,
        )
    return None


def lines_before_quote(text: str, start: int) -> str:
    """Return the lines above a quote in its own chunk that could start another table."""
    return "\n".join(_other_lines(_read(text[:start]).texts))


def unclear_rows(text: str, columns: int) -> tuple[str, ...]:
    """Return the rows whose values do not fit the columns, such as rows with an empty cell.

    The text of a PDF does not say which cell is empty, so no value of such a row has a sure column.
    """
    return tuple(
        line[:LINE_LIMIT]
        for line in _read(text).texts
        if count_columns(line) not in (0, columns)
        and any(letter.isalpha() for letter in line)
        and not names_period(line)
    )


def has_clear_row(text: str, columns: int) -> bool:
    lines = _read(text)
    return any(
        row and count_columns(line) == columns
        for line, row in zip(lines.texts, lines.rows, strict=True)
    )


def has_table_row(text: str) -> bool:
    return any(is_table_row(line) for line in text.splitlines())
