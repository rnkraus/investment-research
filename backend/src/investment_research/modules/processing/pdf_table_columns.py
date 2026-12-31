"""Name the period of every column of a PDF table, or give no answer if one stays unclear.

A PDF often splits a heading into many short lines, such as "November", "2, August 3," and
"2025 2025". The words keep their reading order, so months, days and years can be put together
again. The number of columns must fit the values of the rows. The names only explain the original
labels. They are no evidence.
"""

import re
from collections.abc import Sequence

from .search_context import LINE_LIMIT, MONTH, PERIOD, YEAR

# A sentence or a long row label can name a date without being a column label.
_OTHER_WORDS = 6
_OTHER_WORDS_BESIDE_A_DATE = 2
_PART = re.compile(
    rf"""(?P<span>\b(?:(?:one|two|three|four|six|nine|twelve|\d{{1,2}})\s)?(?:fiscal\s)?
        (?:months?|weeks?|quarters?|years?)\send(?:ed|ing)\b)
    |(?P<quarter>\b[1-4](?:st|nd|rd|th)\sQtr\b\.?)
    |(?P<short>\bFQ[1-4]-\d\d\b|\b(?:[1-4]Q|Q[1-4])\s?(?:FY\s?)?['\u2019]?\d{{2,4}}\b|\bFY\s?['\u2019]?\d{{2,4}}\b)
    |(?P<month>\b{MONTH}(?!\w))
    |(?P<change>(?:%\s)?\bchange\b(?:\s[YQ]/[YQ]\b)?|\b[YQ][o/][YQ]\b)
    |(?P<year>\b{YEAR}\b)
    |(?P<day>(?<![\d.:/])\b[0-3]?\d\b(?=,|\s|$))""",
    re.IGNORECASE | re.VERBOSE,
)
# Several periods side by side at the end are column labels, however long the text before them is.
_COLUMNS_AT_END = re.compile(
    rf"(?:\b(?:{YEAR}|FQ[1-4]-\\d\\d|(?:[1-4]Q|Q[1-4]|FY)\s?['\u2019]?\d{{2,4}})\W*){{2}}$",
    re.IGNORECASE,
)
_FISCAL_QUARTER = re.compile(r"\bFQ[1-4]-\d\d\b")
_WORD = re.compile(r"[^\W\d_]+")


def _other_words(line: str) -> int:
    return len(_WORD.findall(_PART.sub(" ", line)))


def names_period(line: str) -> bool:
    return PERIOD.search(line) is not None or _FISCAL_QUARTER.search(line) is not None


def is_sentence(line: str) -> bool:
    """Recognize running text that names a date. The end of `Qtr.` is no end of a sentence."""
    if len(line) > LINE_LIMIT:
        return True
    if line.endswith("."):
        return not line.lower().endswith("qtr.")
    return _other_words(line) > _OTHER_WORDS and _COLUMNS_AT_END.search(line) is None


def is_label_part(line: str) -> bool:
    """Recognize a line with little more than parts of column labels, unlike a page number."""
    if line.isdecimal() and re.fullmatch(YEAR, line) is None:
        return False
    # "7 of 9" is a page number, but "7," can be the day of a month on the line above.
    named = any(
        match.lastgroup != "day" or line[match.end() : match.end() + 1] == ","
        for match in _PART.finditer(line)
    )
    return named and _other_words(line) <= _OTHER_WORDS_BESIDE_A_DATE


def name_columns(lines: Sequence[str], count: int) -> tuple[str, ...] | None:
    """Return one name per column from left to right, or nothing if any of them is unclear."""
    parts: dict[str, list[str]] = {"span": [], "short": [], "month": [], "year": [], "day": []}
    changes: list[tuple[int, str]] = []
    for match in _PART.finditer(" ".join(lines)):
        kind = "span" if match.lastgroup == "quarter" else str(match.lastgroup)
        if kind == "change":
            # It stands to the right of the periods that were already read.
            changes.append((len(parts["year"]) + len(parts["short"]), match[0]))
            continue
        parts[kind].append(match[0])
        if len(parts["day"]) > len(parts["month"]):
            return None
    if len(parts["day"]) != len(parts["month"]) or any(not place for place, _ in changes):
        return None
    dates = [f"{month} {day}" for month, day in zip(parts["month"], parts["day"], strict=True)]
    periods = _join_periods(dates, parts["year"], parts["short"], len(parts["span"]))
    if periods is None or len(periods) != count - len(changes):
        return None
    names = _add_spans(periods, parts["span"])
    if names is None:
        return None
    for place, change in reversed(changes):
        if place > len(names):
            return None
        names.insert(place, change)
    return tuple(names)


def _join_periods(
    dates: list[str], years: list[str], short: list[str], spans: int
) -> list[str] | None:
    if short:
        return None if dates or years else short
    if not dates:
        return years or None
    if len(dates) == len(years):
        pass
    elif len(dates) == 1:
        dates = dates * len(years)
    elif len(dates) == spans and len(years) % spans == 0:
        # One date stands above the years of each span.
        width = len(years) // spans
        if any(len(set(years[at : at + width])) != width for at in range(0, len(years), width)):
            return None
        dates = [date for date in dates for _ in range(width)]
    else:
        return None
    return [f"{date}, {year}" for date, year in zip(dates, years, strict=True)]


def _add_spans(periods: list[str], spans: list[str]) -> list[str] | None:
    """Put the length of the period in front. A repeated date marks where the next span starts."""
    groups: list[list[str]] = []
    for period in periods:
        if not groups or period in groups[-1]:
            groups.append([])
        groups[-1].append(period)
    if len(spans) == len(periods):
        each = spans
    elif len(groups) == 1 and len(spans) < 2:
        each = (spans or [""]) * len(periods)
    elif len(spans) == len(groups):
        each = [span for span, group in zip(spans, groups, strict=True) for _ in group]
    elif len(spans) == len(groups[0]) + len(groups) - 1 and all(
        "qtr" in span.lower() for span in spans[: len(groups[0])]
    ):
        # "3rd Qtr. 2nd Qtr. Nine Months Ended": single quarters come before one longer span.
        first = len(groups[0])
        each = spans[:first]
        for span, group in zip(spans[first:], groups[1:], strict=True):
            each += [span] * len(group)
    else:
        return None
    names = [f"{span} {period}".strip() for span, period in zip(each, periods, strict=True)]
    return names if len(set(names)) == len(names) else None
