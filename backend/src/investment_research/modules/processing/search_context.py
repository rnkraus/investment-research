"""Words that help to find a PDF chunk but do not stand in it. They are never evidence."""

import re
from collections.abc import Iterable, Iterator, Sequence

from .domain import SEARCH_CONTEXT_LIMIT

# A table that continues for longer usually repeats its heading.
CARRIED_PAGES = 2
_LINES_ABOVE = 4
_ROW_DISTANCE = 4
LINE_LIMIT = 160

MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?"
    r"|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
)
YEAR = r"(?:19|20)\d\d"
PERIOD = re.compile(
    rf"\b(?:months?|weeks?|quarters?|years?)\s+end(?:ed|ing)\b|\b{MONTH}\s+\d{{1,2}}\b"
    rf"|\b[1-4]?Q[1-4]?\s*(?:FY)?\s*['\u2019]?\d{{2,4}}\b|\bFY\s*['\u2019]?\d{{2,4}}\b"
    rf"|^\W*{YEAR}(?:\W+{YEAR})+\W*$",
    re.IGNORECASE,
)
_SIGNS = "$\u20ac\u00a3\u00a5\u20a9%()\u2212\u2013\u2014-"
_AMOUNT = re.compile(rf"[{_SIGNS}]*\d[\d,.]*[%)]*")
_PLAIN_YEAR = re.compile(YEAR)
_DASHES = frozenset("\u2212\u2013\u2014-")


def _take_values(words: list[str]) -> list[str]:
    """Remove the amounts and signs from the end and return them.

    Reading words from the end stays linear for any text of an untrusted PDF.
    """
    values = []
    while words and (_AMOUNT.fullmatch(words[-1]) or not words[-1].strip(_SIGNS)):
        values.append(words.pop())
    return values


def count_columns(line: str) -> int:
    """Count the values at the end of a line. A dash is an empty column, a currency sign none."""
    values = _take_values(line.split())
    return sum(bool(each.strip(_SIGNS)) or _is_empty_value(each.strip("%")) for each in values)


def row_values(line: str) -> tuple[str, tuple[str, ...]]:
    """Split a line into its label and the values that `count_columns` counts, with their signs."""
    words = line.split()
    values: list[str] = []
    opening = ""
    for word in reversed(_take_values(words)):
        if word.strip(_SIGNS) or _is_empty_value(word.strip("%")):
            values.append(opening + word)
            opening = ""
        elif values and not opening and not word.strip("%)"):
            values[-1] += word
        else:
            opening += word
    return " ".join(words), tuple(values)


def _is_empty_value(word: str) -> bool:
    return bool(word) and _DASHES.issuperset(word)


def is_table_row(line: str) -> bool:
    """Recognize a label with at least two amounts. A line of dates or years is no row."""
    words = line.split()
    amounts = [value for value in _take_values(words) if value.strip(_SIGNS)]
    return (
        len(amounts) >= 2
        and not all(_PLAIN_YEAR.fullmatch(each) for each in amounts)
        and any(letter.isalpha() for word in words for letter in word)
        and PERIOD.search(line) is None
    )


def find_headings(lines: Sequence[str], rows: Sequence[bool]) -> Iterator[tuple[int, int]]:
    """Yield the line with the period and the first row below it for every table heading."""
    index = 0
    while index < len(lines):
        following = rows[index + 1 : index + _ROW_DISTANCE + 1]
        if (
            rows[index]
            or True not in following
            or len(lines[index]) > LINE_LIMIT
            or PERIOD.search(lines[index]) is None
        ):
            index += 1
            continue
        end = index + 1 + following.index(True)
        yield index, end
        index = end + 1


def _tables(text: str) -> tuple[bool, str | None]:
    """Return whether rows stand above the first heading, and the last heading."""
    lines = [line for each in text.splitlines() if (line := " ".join(each.split()))]
    rows = [is_table_row(line) for line in lines]
    if True not in rows:
        return False, None
    open_start, heading = True, None
    for index, end in find_headings(lines, rows):
        start = index
        while start > max(0, index - _LINES_ABOVE) and not rows[start - 1]:
            start -= 1
        heading = "\n".join(line for line in lines[start:end] if len(line) <= LINE_LIMIT)
        open_start = open_start and index > rows.index(True)
    return open_start, heading


def build_search_contexts(title: str, chunks: Iterable[tuple[int, str]]) -> tuple[str, ...]:
    """Name the report for every chunk and the heading for table rows that lack their own.

    Every chunk comes with its page. The heading comes from an earlier chunk of the same document.
    It can belong to another table, so it may only influence the ranking.
    """
    name = " ".join(re.sub(r"[-_]", " ", title).split())
    contexts: list[str] = []
    carried: tuple[int, str] | None = None
    for page, text in chunks:
        open_start, heading = _tables(text)
        if carried and page - carried[0] > CARRIED_PAGES:
            carried = None
        parts = (name, carried[1] if open_start and carried else "")
        contexts.append("\n".join(filter(None, parts))[:SEARCH_CONTEXT_LIMIT].rstrip())
        if heading:
            carried = page, heading
        elif open_start and carried:
            # The table goes on, so its heading stays valid for the next page.
            carried = page, carried[1]
    return tuple(contexts)
