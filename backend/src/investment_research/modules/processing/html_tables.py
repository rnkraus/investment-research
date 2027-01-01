"""Read the row, column and unit of every value from the cells of one SEC HTML table.

The source markup states which columns a cell covers, so nothing is counted or guessed from text
positions. A value stays unresolved if its labels are missing or fit more than one column.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import groupby
from uuid import UUID

HTML_TABLE_VERSION = "sec-html-tables-v2"
# Text blocks to load above a table for its title and unit.
HTML_TABLE_TITLE_BLOCKS = 12
_TITLE_LIMIT = 300
_LABEL_LIMIT = 300

_NUMBER = re.compile(
    r"[~<>]?\s*[(\-\u2013\u2014\u2212+]?\s*(?:US|C|A)?[$\u20ac\u00a3\u00a5]?\s*\(?"
    r"\d[\d,]*(?:\.\d+)?\s*(?:%|x|bps|ppts?)?\s*\)?\s*%?"
)
_AMOUNT = (
    r"(?:US|C|A)?[$\u20ac\u00a3\u00a5]?\s*\(?\d[\d,]*(?:\.\d+)?\)?\s*"
    r"(?:%|x|bps|(?:thousand|million|billion|trillion|[kmbt]|[mg]wh?)\b)?"
)
# Outlook tables write a scale or a range into one cell: "$58 billion", "$1.10 - $1.20".
_QUANTITY = re.compile(
    r"[~<>\u2248+\-\u2212]?\s*(?:(?:approximately|about|around|up to)\s+)?" + _AMOUNT + r"(?:\s*"
    r"(?:-|\u2013|\u2014|to|\u00b1|\+/-|\+/\u2212|plus or minus)\s*" + _AMOUNT + r")?",
    re.IGNORECASE,
)
_YEARS = re.compile(r"(?:19|20)\d\d\s*(?:-|\u2013|\u2014|to)\s*(?:(?:19|20)\d\d|\d\d)")
_EMPTY_VALUE = re.compile(r"[\-\u2013\u2014\u2212]+\s*%?|n/?[am]\.?", re.IGNORECASE)
_YEAR = re.compile(r"(?:19|20)\d\d[E*]?")
# Filings often put a sign, a bracket or a percent sign into a cell of its own.
_BEFORE = re.compile(r"(?:US|C|A)?[$\u20ac\u00a3\u00a5]\s*\(?|\(")
_AFTER = re.compile(r"\)?\s*%?\s*\)?|bps|ppts?|x")
_NOTE = re.compile(r"\(?(?:[a-z]|\d{1,2})\)|[*\u2020\u2021\u2070\u00b9\u00b2\u00b3\u2074-\u2079]+")
_PERIOD = re.compile(
    r"\b(?:jan|feb|mar|apr|may|june?|july?|aug|sept?|oct|nov|dec)[a-z]*\.?\s+\d"
    r"|\b(?:19|20)\d\d\b|\b(?:[1-4]q|q[1-4]|fy)\b|\bq[1-4]['\u2019]?\d\d\b|\bended\b",
    re.IGNORECASE,
)
# A row that only names a period applies to all rows below it, like an upper column label.
_PERIOD_ROW = re.compile(
    r"(?:(?:for|as|at|of|the|and|fiscal|full|years?|quarters?|months?|weeks?|days?|ended|ending"
    r"|three|six|nine|twelve|thirteen|twenty-six|thirty-nine|fifty-two|fifty-three|first|second"
    r"|third|fourth|[1-4]q|q[1-4]|fy|jan|feb|mar|apr|may|june?|july?|aug|sept?|oct|nov|dec"
    r"|january|february|march|april|august|september|october|november|december"
    r"|\d{1,2}|(?:19|20)\d\d|\d{1,2}/\d{1,2}/(?:\d\d){1,2})\b[\s.,:\-\u2013\u2014]*)+",
    re.IGNORECASE,
)
_BALANCE = re.compile(r"(?:\w+\s+)?balances?\b", re.IGNORECASE)
_ANY_YEAR = re.compile(r"\b(?:19|20)\d\d\b|\d/\d\d(?:\d\d)?\b")
_DURATION = re.compile(
    r"\b(?:(?:three|six|nine|twelve|\d{1,2})[\s-]+(?:months?|weeks?)|years?|quarters?)\b",
    re.IGNORECASE,
)
# One column for two durations does not say which of them a value covers.
_TWO_DURATIONS = re.compile(
    r"\b(?:three|six|nine|\d{1,2})(?:[\s-]+months?)?(?:\s+ended)?\s*(?:,|and|&)\s*"
    r"(?:six|nine|twelve|\d{1,2})[\s-]+(?:months?|weeks?)\b",
    re.IGNORECASE,
)
_UNIT = re.compile(
    r"\b(?:in|of)\s+(?:\w+\s+){0,3}(?:thousands|millions|billions)\b"
    r"|(?:^|[(,;$]\s*)(?:dollars?\s+|amounts?\s+|shares?\s+)?(?:in\s+)?"
    r"(?:thousands|millions|billions)\b|\$\s*(?:000s?|mm?|bn?)\b",
    re.IGNORECASE,
)
_UNIT_ABOVE = re.compile(
    r"\((?:[^()]{0,80}\s)?in (?:thousands|millions|billions)\b[^()]{0,120}\)", re.IGNORECASE
)
_CONFLICTS = (_ANY_YEAR, _DURATION)
_TOTAL = re.compile(r"(?:sub-?)?total\b", re.IGNORECASE)
_WORD = re.compile(r"[^\W\d_]+")


@dataclass(frozen=True, slots=True)
class HtmlCell:
    """One displayed cell. `end` and `row_end` lie behind the last column and row."""

    block_id: UUID
    row: int
    row_end: int
    start: int
    end: int
    text: str = field(repr=False)
    # Text directly before this cell was withheld by the parser. It may be a label.
    gap: bool = False


@dataclass(frozen=True, slots=True)
class HtmlTableValue:
    """The labels that the original table gives to one value, from its own text only."""

    block_id: UUID
    row: str = field(repr=False)
    # Column labels from top to bottom, such as "Nine Months Ended" and "September 26, 2026".
    columns: tuple[str, ...] = field(repr=False)
    # The closest row above without values, such as "Current assets:".
    section: str | None = field(default=None, repr=False)
    # The value as displayed, with a sign, bracket or percent sign from neighboring cells.
    shown: str = field(default="", repr=False)
    # The exact text of the value's own cell, and its row in the table.
    text: str = field(default="", repr=False)
    line: int = 0


@dataclass(frozen=True, slots=True)
class HtmlTable:
    """All values of one table. No label here is evidence without the cited original cell."""

    title: str = field(default="", repr=False)
    unit: str | None = field(default=None, repr=False)
    values: Mapping[UUID, HtmlTableValue] = field(default_factory=dict, repr=False)
    # Cells of rows with values whose labels are missing or not certain.
    unresolved: frozenset[UUID] = frozenset()
    # Cells that only hold the sign, bracket or percent sign of a resolved neighbor.
    signs: frozenset[UUID] = frozenset()
    # Cells with the label of a row that has resolved values.
    labels: frozenset[UUID] = frozenset()

    @property
    def not_citable(self) -> frozenset[UUID]:
        """Cells that no statement may cite on their own."""
        return self.unresolved | self.signs | self.labels


def _is_number(text: str) -> bool:
    return bool(_NUMBER.fullmatch(text) or _QUANTITY.fullmatch(text)) and not (
        _YEAR.fullmatch(text) or _YEARS.fullmatch(text)
    )


def _is_value(text: str) -> bool:
    return _is_number(text) or bool(_EMPTY_VALUE.fullmatch(text))


def _has_values(row: Sequence[HtmlCell]) -> bool:
    cells = row[1:] or row
    numbers = [cell.text for cell in cells if _is_number(cell.text)]
    # A footnote mark next to a column label can have a cell of its own.
    marks = all(len(text) == 1 for text in numbers) and len(numbers) * 2 < sum(
        any(letter.isalpha() for letter in cell.text) for cell in cells
    )
    return bool(numbers) and not marks


def _overlaps(one: HtmlCell, start: int, end: int) -> bool:
    return one.start < end and start < one.end


@dataclass(slots=True)
class _Header:
    """The column labels that apply to the next rows. `known` is false if they are in doubt."""

    rows: list[list[HtmlCell]] = field(default_factory=list)
    used: bool = False
    known: bool = True
    # A period that stands in a row of its own.
    period: str | None = None
    # Columns with a percent sign in an earlier row. Filings often show it only once.
    percent: set[int] = field(default_factory=set)

    # The next level to replace while the labels are repeated in the middle of a table.
    level: int = 0

    def repeat(self, row: list[HtmlCell]) -> None:
        """Replace the labels from the top. Lower levels stay if their columns are the same."""
        places = [(cell.start, cell.end) for cell in row]
        if self.used:
            self.level = 0
        same = self.level < len(self.rows) and places == [
            (cell.start, cell.end) for cell in self.rows[self.level]
        ]
        if same and not self.level:
            self.known = True
        if same:
            self.rows[self.level] = row
        elif self.level:
            self.rows[self.level :] = [row]
        else:
            # Without the top level, an upper label such as "Nine Months Ended" may be missing.
            self.known = len(self.rows) <= 1
            self.rows = [row]
        self.level += 1
        self.used = False
        self.percent = set()

    def path(self, start: int, end: int, left: int) -> tuple[HtmlCell, ...] | None:
        """Return the labels over a value, or nothing if a level has several."""
        path: list[HtmlCell] = []
        for row in self.rows:
            over = [cell for cell in row if cell.start >= left and _overlaps(cell, start, end)]
            if len(over) > 1:
                return None
            if over and over[0] not in path:
                path.append(over[0])
        return tuple(path) or None

    def labels(self, path: tuple[HtmlCell, ...]) -> tuple[str, ...] | None:
        """Return the texts of a path with the period row above it, or nothing if they disagree."""
        texts = tuple(cell.text for cell in path)
        whole = " ".join(texts)
        if self.period:
            if any(kind.search(whole) and kind.search(self.period) for kind in _CONFLICTS):
                return None
            texts = (self.period, *texts)
        return None if _TWO_DURATIONS.search(" ".join(texts)) else texts


def text_above(blocks: Sequence[tuple[int | None, str]]) -> list[str]:
    """Return the text between the previous table with values and the next one.

    Each block is its table number and its text. Filings also put titles and page headers into
    tables, so a table without values counts as text.
    """
    tables = {table for table, text in blocks if table is not None and _is_value(text)}
    above: list[str] = []
    for table, text in reversed(blocks):
        if table in tables:
            break
        above.append(text)
    return above[::-1]


def _is_total_of(label: str, section: str) -> bool:
    """Tell whether "Total current assets" closes the section "Current assets:".

    "Total automotive revenues" is only a part of "Revenues" and does not close it.
    """
    found = _TOTAL.match(label)
    if found is None:
        return False
    return _WORD.findall(label[found.end() :].lower()) == _WORD.findall(section.lower())


def _heading(row: Sequence[HtmlCell], left: int) -> str | None:
    """Return a heading such as "REPORTED EARNINGS" that stands beside the column labels."""
    text = row[0].text
    if (
        row[0].start != left
        or len(row) == 1
        or text.startswith("(")
        or not re.match(r"[^\W\d_]{2}", text)
        or _UNIT.search(text)
        or _PERIOD_ROW.fullmatch(text)
    ):
        return None
    return text[:_LABEL_LIMIT]


def _unit_lines(cells: Sequence[HtmlCell]) -> list[str]:
    return [cell.text for cell in cells if _UNIT.search(cell.text)]


def read_html_table(cells: Sequence[HtmlCell], before: Sequence[str] = ()) -> HtmlTable:
    """Assign labels to the values of one table in document order.

    `before` holds the text directly above the table. It can name the statement, the accounting
    basis and the unit.
    """
    counts: dict[UUID, int] = {}
    for cell in cells:
        counts[cell.block_id] = counts.get(cell.block_id, 0) + 1
    if not cells or max(counts.values()) > 1:
        return HtmlTable()
    places = [(cell.row, cell.start) for cell in cells]
    # An image or a very long text can split one cell. Its parts have no reading of their own.
    split = (
        {place for place in places if places.count(place) > 1}
        if len(set(places)) < len(places)
        else set()
    )
    left = min(cell.start for cell in cells)
    header = _Header()
    titles: list[str] = []
    units: list[str] = []
    section: str | None = None
    missing = False
    values: dict[UUID, HtmlTableValue] = {}
    unresolved: set[UUID] = set()
    signs: set[UUID] = set()
    named: set[UUID] = set()
    spanning: list[HtmlCell] = []
    for number, group in groupby(cells, key=lambda cell: cell.row):
        own = list(group)
        spanning = [cell for cell in spanning if cell.row_end > number]
        row = sorted([*spanning, *own], key=lambda cell: cell.start)
        spanning.extend(cell for cell in own if cell.row_end > number + 1)
        gap = any(cell.gap for cell in own)
        if not _has_values(row):
            if len(row) == 1 and row[0].start == left:
                # A title stands above the first labels. Later ones name a section of the table.
                if not header.rows and not header.used:
                    titles.append(row[0].text)
                else:
                    if _PERIOD_ROW.fullmatch(row[0].text):
                        header.period = row[0].text[:_LABEL_LIMIT]
                        section = None
                    else:
                        section = row[0].text[:_LABEL_LIMIT]
                units += _unit_lines(row)
                header.known = header.known and not (gap and not header.used)
                missing = False
                continue
            if all(_is_value(cell.text) or cell.start == left for cell in row):
                continue
            if not header.used:
                section = _heading(row, left) or section
            _read_labels(header, row, left)
            header.known = header.known and not gap
            # A unit in one of several column labels belongs to that column only.
            units += _unit_lines(row[:1] if row[0].start == left or len(row) == 1 else [])
            continue
        if gap:
            # The missing text is a column label, a section, or the label of this row.
            header.known = header.known and header.used
            missing = True
        header.used = True
        header.level = 0
        sure = header.known
        header.known = sure and not missing
        label = _read_values(
            row, own, left, header, section, split, values, unresolved, signs, named
        )
        header.known = sure
        # "Balance as of June 27, 2026" says to which period the changes below it belong.
        if _ANY_YEAR.search(label) and _BALANCE.match(label):
            section = label
        elif section and _is_total_of(label, section):
            section = None
    _withhold_repeated(values, unresolved)
    near = [text for text in before if len(text) <= _TITLE_LIMIT]
    near_units = [text for text in near if _UNIT.search(text)][-1:]
    # The unit often closes a longer sentence above the table: "... as follows (in millions):".
    above = [found.group() for text in before for found in _UNIT_ABOVE.finditer(text)]
    declared = list(dict.fromkeys(units or near_units or above[-1:]))
    return HtmlTable(
        title="\n".join(dict.fromkeys([*near, *titles]))[-_TITLE_LIMIT * 2 :],
        unit=declared[0][:_TITLE_LIMIT] if len(declared) == 1 else None,
        values=values,
        unresolved=frozenset(unresolved),
        signs=frozenset(signs),
        labels=frozenset(named),
    )


def _same_column(one: tuple[HtmlCell, ...], other: tuple[HtmlCell, ...]) -> bool:
    """Compare label cells. An upper label can be too narrow and miss one of its columns."""
    return set(one) <= set(other) or set(other) <= set(one)


def _withhold_repeated(values: dict[UUID, HtmlTableValue], unresolved: set[UUID]) -> None:
    """Withhold values with equal labels: these do not tell which one a statement means."""
    places: dict[tuple[str | None, str, tuple[str, ...]], list[HtmlTableValue]] = {}
    for value in values.values():
        places.setdefault((value.section, value.row, value.columns), []).append(value)
    for same in places.values():
        if len({value.shown for value in same}) > 1:
            for value in same:
                del values[value.block_id]
                unresolved.add(value.block_id)


def _read_labels(header: _Header, row: list[HtmlCell], left: int) -> None:
    """Add a row of column labels. Labels in the middle of a table replace the earlier ones."""
    first = row[0]
    stub = first if first.start == left and len(row) > 1 else None
    period = stub.text if stub and _PERIOD_ROW.fullmatch(stub.text) else None
    if header.used and stub and not period and not _UNIT.search(stub.text):
        # Dates in a labeled row can be values, such as a maturity, or new column labels.
        if any(_PERIOD.search(cell.text) for cell in row[1:]):
            header.known = False
        return
    labels = [
        cell
        for cell in row
        if cell is not stub and not _is_number(cell.text) and not _NOTE.fullmatch(cell.text)
    ]
    if not labels:
        return
    if header.used or header.level:
        header.repeat(labels)
    else:
        header.rows.append(labels)
    if period:
        # "Three Months Ended September 30," in the corner applies to all columns.
        header.period = period[:_LABEL_LIMIT]


def _read_values(
    row: list[HtmlCell],
    own: list[HtmlCell],
    left: int,
    header: _Header,
    section: str | None,
    split: set[tuple[int, int]],
    values: dict[UUID, HtmlTableValue],
    unresolved: set[UUID],
    signs: set[UUID],
    named: set[UUID],
) -> str:
    first = next(
        (i for i, cell in enumerate(row) if _is_number(cell.text) and (i or len(row) == 1)), 0
    )
    while first > 1 and (_BEFORE.fullmatch(row[first - 1].text) or _is_value(row[first - 1].text)):
        first -= 1
    labels = [
        cell
        for cell in row[:first]
        if not _NOTE.fullmatch(cell.text) and not _BEFORE.fullmatch(cell.text)
    ]
    # A text between label and first number belongs to a column of its own, if that has a label.
    edge = labels[0].end if labels else left
    while len(labels) > 1 and header.path(labels[-1].start, labels[-1].end, edge):
        first = row.index(labels.pop())
    label = " ".join(cell.text for cell in labels)[:_LABEL_LIMIT]
    found: list[tuple[HtmlCell, str, tuple[HtmlCell, ...] | None, list[HtmlCell]]] = []
    index = first
    while index < len(row):
        parts = [row[index]]
        if _BEFORE.fullmatch(row[index].text) and index + 1 < len(row):
            index += 1
            parts.append(row[index])
        value = parts[-1]
        while (
            index + 1 < len(row)
            and _is_value(value.text)
            and _AFTER.fullmatch(row[index + 1].text)
            and row[index + 1].start == parts[-1].end
        ):
            index += 1
            parts.append(row[index])
        index += 1
        path = header.path(parts[0].start, parts[-1].end, edge) or header.path(
            value.start, value.end, edge
        )
        shown = "".join(part.text for part in parts)
        if "%" in shown:
            header.percent.add(value.start)
        found.append((value, shown, path, [part for part in parts if part is not value]))
    mine = {cell.block_id for cell in own}
    for value, shown, path, others in found:
        if value.block_id not in mine:
            continue
        columns = header.labels(path) if path else None
        if not header.rows and len(found) == 1:
            # Without any column labels, a single value is fully named by its row.
            columns = (header.period,) if header.period else ()
        # An amount and its share can stand below one label. Only the percent sign separates them.
        same = [other for other, _, its, _ in found if path and its and _same_column(its, path)]
        if len(same) > 1:
            shares = [other for other in same if other.start in header.percent]
            if len(same) != 2 or len(shares) != 1:
                columns = None
            elif columns and value is shares[0]:
                columns = (*columns, "%")
        if not label or columns is None or not header.known or (value.row, value.start) in split:
            unresolved.add(value.block_id)
            continue
        values[value.block_id] = HtmlTableValue(
            value.block_id,
            label,
            tuple(text[:_LABEL_LIMIT] for text in columns),
            section,
            shown,
            value.text,
            value.row,
        )
        signs.update(part.block_id for part in others if part.block_id in mine)
        named.update(cell.block_id for cell in labels if cell.block_id in mine)
    return label
