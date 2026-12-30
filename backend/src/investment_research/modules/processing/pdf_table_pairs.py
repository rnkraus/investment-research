"""Link rows of a PDF table to their column labels in an earlier chunk.

The text decides which labels may belong to a row. If the printed positions are known, the columns
of both parts must also stand exactly below each other. Positions alone are not enough, because
other tables of a report often use the same columns.

Search words may name the heading of another table because they only influence the ranking. A pair
can support a claim. It is refused if the period of any column stays unclear, if the number of
columns differs, if another period or other column names stand in between or if too much text stands
in between. It can still be wrong, so it never proves a value.
"""

import re
from collections import Counter
from collections.abc import Sequence
from typing import NamedTuple, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .pdf_table_columns import is_label_part, is_sentence, name_columns, names_period
from .pdf_table_units import continued_table_unit
from .pdf_table_values import TableRow, is_value_row, read_rows, table_columns
from .search_context import CARRIED_PAGES, LINE_LIMIT, count_columns
from .value_positions import column_of_words, same_columns, value_ends

TABLE_PAIR_VERSION = "table-pairs-v7"
TABLE_PAIR_PAGES = CARRIED_PAGES
# Both the search and the evidence check read at most this many earlier chunks.
TABLE_PAIR_CHUNK_LIMIT = 96
TABLE_PAIR_TEXT_LIMIT = 1_500
# A heading in a narrow column takes one line for every month and every year.
_LABEL_LINES = 12
# Titles such as "Assets" that may stand between the labels and the first row.
_TITLE_LINES = 3
# A cell without an amount, or an amount with its unit. Both are values and no column names.
_VALUE_IN_WORDS = re.compile(
    r"(?:n\.?/?[ma]\.?|nil|none|[^A-Za-z\d]*\d[\d,.]*\)?\s?"
    r"(?:bps|basis points?|percentage points?|pts?|pp|x|thousand|million|billion|trillion))"
    r"[^A-Za-z]*",
    re.IGNORECASE,
)
# A row label that names a date can take two lines before its values.
_WRAPPED_LINES = 2


class TableMatch(NamedTuple):
    """Labels in an earlier chunk and the end of the rows they apply to in the later one.

    `columns` names every column from left to right. `lines_between` ends with the last chunk before
    the rows. See `lines_above_row`.
    """

    position: int
    label_start: int
    label_end: int
    rows_end: int
    lines_between: str
    columns: tuple[str, ...]


class TablePart(NamedTuple):
    """One stored block of a PDF with its printed positions, if they are known.

    `words` holds the position in the text and both edges of every group of words that does not
    start on the left side of the page.
    """

    block_id: UUID
    page: int
    text: str
    edges: tuple[int, ...] | None
    words: tuple[tuple[int, int, int], ...] | None = None


class PdfTablePair(BaseModel):
    """Canonical position of the labels for the rows of one block. It is no evidence itself.

    With `checked_columns`, the printed positions on both pages agree and decide the column of every
    value. Only then `unit_start` and `unit_end` may name the unit at the head of the same table.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    heading_block_id: UUID
    label_start: int = Field(ge=0, strict=True)
    label_end: int = Field(gt=0, strict=True)
    rows_end: int = Field(gt=0, strict=True)
    lines_between: str = Field(max_length=TABLE_PAIR_TEXT_LIMIT, repr=False)
    columns: tuple[str, ...] = Field(min_length=1, repr=False)
    checked_columns: bool = False
    rows: tuple[TableRow, ...] = Field(default=(), repr=False)
    unit_start: int | None = Field(default=None, ge=0, strict=True)
    unit_end: int | None = Field(default=None, gt=0, strict=True)

    @model_validator(mode="after")
    def require_visible_labels(self) -> Self:
        if self.label_end <= self.label_start:
            raise ValueError("table labels must have an ordered range")
        if any(len(row.values) not in (0, len(self.columns)) for row in self.rows):
            raise ValueError("a table row must have one cell for every column")
        if (self.unit_start is None) != (self.unit_end is None) or (
            self.unit_start is not None and not self.checked_columns
        ):
            raise ValueError("a unit needs a complete range and checked columns")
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
    return _Lines(starts, texts, [is_value_row(line) for line in texts])


def _usual_columns(texts: Sequence[str], rows: Sequence[bool]) -> int:
    counts = Counter(count_columns(text) for text, row in zip(texts, rows, strict=True) if row)
    return max(counts, key=lambda count: (counts[count], count), default=0)


def _other_lines(texts: Sequence[str]) -> list[str]:
    """Keep every line that could start another table."""
    return [text[:LINE_LIMIT] for text in texts if not is_value_row(text)]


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


def read_table_pair(earlier: Sequence[TablePart], own: TablePart) -> PdfTablePair | None:
    """Find the labels for the rows of a block and assign the values of these rows.

    Return nothing if the printed columns of both parts differ. The rows end above a line that names
    other columns by its printed position.
    """
    match = match_table([(part.page, part.text) for part in earlier], own.page, own.text)
    if match is None:
        return None
    count = len(match.columns)
    heading = earlier[match.position]
    before = [(heading, match.label_end), *((part, 0) for part in earlier[match.position + 1 :])]
    columns = table_columns(own.text[: match.rows_end], count, _edges(own, 0, match.rows_end))
    if columns is not None:
        if any(_other_names(part, columns, start) is not None for part, start in before):
            return None
        end = _other_names(own, columns, 0, match.rows_end)
        if end is not None:
            if not has_table_row(own.text[:end]):
                return None
            match = match._replace(rows_end=end)
            columns = table_columns(own.text[:end], count, _edges(own, 0, end)) or columns
    above = [
        found
        for part, start in before
        if (found := table_columns(part.text[start:], count, _edges(part, start))) is not None
    ]
    checked = columns is not None and bool(above)
    if columns is not None and not all(same_columns(columns, each) for each in above):
        return None
    rows = read_rows(
        own.text[: match.rows_end],
        count,
        _edges(own, 0, match.rows_end),
        columns if checked else None,
    )
    lines = match.lines_between
    unit = None
    if checked:
        lines = "\n".join(
            line
            for part, start in before
            for line in _lines_without_rows(
                part.text[start:],
                read_rows(part.text[start:], count, _edges(part, start), columns),
            )
        )
        # Text behind the last row, such as the title of the next table, does not matter.
        last_row = max((row.end for row in rows if row.values), default=0)
        unit = continued_table_unit(
            heading.text,
            match.label_start,
            match.label_end,
            [lines, own.text[:last_row]],
        )
    return PdfTablePair(
        heading_block_id=heading.block_id,
        label_start=match.label_start,
        label_end=match.label_end,
        rows_end=match.rows_end,
        lines_between=lines,
        columns=match.columns,
        checked_columns=checked,
        rows=rows,
        unit_start=unit[0] if unit else None,
        unit_end=unit[1] if unit else None,
    )


def _other_names(
    part: TablePart, columns: Sequence[int], start: int, end: int | None = None
) -> int | None:
    """Return the position of the first line whose words stand over several value columns.

    Names on lines directly below each other count together.
    """
    words = part.words or ()
    found: set[int] = set()
    first = offset = passed = 0
    for line in part.text.splitlines(keepends=True):
        begin, offset = offset, offset + len(line)
        own = set()
        while passed < len(words) and words[passed][0] < offset:
            position, left, right = words[passed]
            passed += 1
            stop = words[passed][0] if passed < len(words) else offset
            text = " ".join(part.text[position : min(stop, offset)].split())
            column = column_of_words(left, right, columns)
            if column is not None and _VALUE_IN_WORDS.fullmatch(text) is None:
                own.add(column)
        if begin < start or not line.strip():
            continue
        if end is not None and begin >= end:
            return None
        if not own:
            found = set()
            continue
        if not found:
            first = begin
        found |= own
        if len(found) > 1:
            return first
    return None


def _edges(part: TablePart, start: int, end: int | None = None) -> tuple[int, ...] | None:
    """Return the edges for a range that starts and ends between two lines."""
    ends = value_ends(part.text)
    if part.edges is None or len(ends) != len(part.edges):
        return None
    last = len(part.text) if end is None else end
    return tuple(
        edge for position, edge in zip(ends, part.edges, strict=True) if start < position <= last
    )


def _lines_without_rows(text: str, rows: Sequence[TableRow]) -> list[str]:
    assigned = {row.start for row in rows if row.values}
    lines = _read(text)
    return _other_lines(
        [
            line
            for start, line in zip(lines.starts, lines.texts, strict=True)
            if start not in assigned
        ]
    )


def lines_above_row(text: str, start: int, rows: Sequence[TableRow] = ()) -> str:
    """Return the lines above a cited row in its own chunk that could start another table."""
    return "\n".join(_lines_without_rows(text[:start], rows))


def has_table_row(text: str) -> bool:
    return any(is_value_row(line) for line in text.splitlines())
