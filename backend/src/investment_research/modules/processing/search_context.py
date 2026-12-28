"""Words that help to find a PDF chunk but do not stand in it. They are never evidence."""

import re
from collections.abc import Iterable

from .domain import SEARCH_CONTEXT_LIMIT

# A table that continues for longer usually repeats its heading.
CARRIED_PAGES = 2
_LINES_ABOVE = 4
_ROW_DISTANCE = 4
_LINE_LIMIT = 160

_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?"
    r"|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
)
_YEAR = r"(?:19|20)\d\d"
_PERIOD = re.compile(
    rf"\b(?:months?|weeks?|quarters?|years?)\s+end(?:ed|ing)\b|\b{_MONTH}\s+\d{{1,2}}\b"
    rf"|\b[1-4]?Q[1-4]?\s*(?:FY)?\s*['\u2019]?\d{{2,4}}\b|\bFY\s*['\u2019]?\d{{2,4}}\b"
    rf"|^\W*{_YEAR}(?:\W+{_YEAR})+\W*$",
    re.IGNORECASE,
)
_SIGNS = "$\u20ac\u00a3\u00a5\u20a9%()\u2212\u2013\u2014-"
_AMOUNT = re.compile(rf"[{_SIGNS}]*\d[\d,.]*[%)]*")
_PLAIN_YEAR = re.compile(_YEAR)


def is_table_row(line: str) -> bool:
    """Recognize a label with at least two amounts. A line of dates or years is no row."""
    words = line.split()
    amounts = []
    # Reading words from the end stays linear for any text of an untrusted PDF.
    while words and (_AMOUNT.fullmatch(words[-1]) or not words[-1].strip(_SIGNS)):
        word = words.pop()
        if word.strip(_SIGNS):
            amounts.append(word)
    return (
        len(amounts) >= 2
        and not all(_PLAIN_YEAR.fullmatch(each) for each in amounts)
        and any(letter.isalpha() for word in words for letter in word)
        and _PERIOD.search(line) is None
    )


def _tables(text: str) -> tuple[bool, str | None]:
    """Return whether rows stand above the first heading, and the last heading."""
    lines = [line for each in text.splitlines() if (line := " ".join(each.split()))]
    rows = [is_table_row(line) for line in lines]
    if True not in rows:
        return False, None
    open_start, heading, index = True, None, 0
    while index < len(lines):
        following = rows[index + 1 : index + _ROW_DISTANCE + 1]
        if (
            rows[index]
            or True not in following
            or len(lines[index]) > _LINE_LIMIT
            or _PERIOD.search(lines[index]) is None
        ):
            index += 1
            continue
        start, end = index, index + 1 + following.index(True)
        while start > max(0, index - _LINES_ABOVE) and not rows[start - 1]:
            start -= 1
        heading = "\n".join(line for line in lines[start:end] if len(line) <= _LINE_LIMIT)
        open_start = open_start and index > rows.index(True)
        index = end + 1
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
