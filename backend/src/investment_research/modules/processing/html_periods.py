"""Find the line above a paragraph of an SEC document that names its reporting period.

Filings write "Third Quarter 2026 Highlights" once and then only "Free cash flow was $4.4 billion".
The published text has no headings, so fixed rules decide by wording alone. They rather find no line
than a wrong one.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from uuid import UUID

HTML_PERIOD_VERSION = "sec-html-periods-v2"
# Stored profiles name the rules for tables (sec-html-tables-v2) and periods (v2) together, because
# a version holds at most 128 characters. Raise it with every change of either one.
HTML_CONTEXT_VERSION = "sec-html-context-v2"
# A line applies to at most this many paragraphs below it.
HTML_PERIOD_REACH = 40
HTML_PERIOD_LINE_LIMIT = 160

_YEAR = re.compile(r"\b(?:19|20)\d\d\b")
_PERIOD = re.compile(
    r"(?:(?:three|six|nine|twelve|\d{1,2})[\s-]+(?:months?|weeks?)|quarter(?:ly period)?|\byear)"
    r"\s+ended\b.{0,30}\b(?:19|20)\d\d"
    r"|\b(?:(?:first|second|third|fourth)[\s-]+(?:fiscal\s+)?quarter|q[1-4]|[1-4]q"
    r"|(?:fiscal\s+)?(?:full[\s-]+)?year)\b.{0,25}\b(?:19|20)\d\d",
    re.IGNORECASE,
)
_ABOUT_A_TABLE = re.compile(
    r"following table|table below|tables? (?:set|present)|presented? (?:below|in)", re.IGNORECASE
)
# A cover page states the period of the whole report, and an index lists several years. The title of
# an update or a presentation says when it was given, while its text can speak of any time.
_NO_HEADING = re.compile(
    r"^for the (?:quarterly period|(?:fiscal )?year) ended\b"
    r"|\b(?:19|20)\d\d\s*(?:,|and|&)\s*(?:and\s+)?(?:19|20)\d\d\b"
    r"|\b(?:update|presentation|webcast|conference call)\b"
    r"|[$\u20ac\u00a3\u00a5]\s?\d|\b(?:million|billion)\b",
    re.IGNORECASE,
)
# "Halden Inc. | Q3 2031 Form 10-Q | 7" is repeated on every page.
_PAGE_FOOTER = re.compile(r"\bform\s+(?:10|8|20|6)-[kqf]\b", re.IGNORECASE)
_FOOTNOTE = re.compile(r"\(\w{1,2}\)")
_NEW_SECTION = re.compile(
    r"(?:note\s+\d+|\d{1,2}\.\s+[A-Z]|item\s+\d|part\s+[iv]+|liquidity|critical accounting"
    r"|subsequent)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class HtmlText:
    """One published block in document order. Table cells only mark where a table stands."""

    block_id: UUID
    ordinal: int
    text: str = field(repr=False)
    in_table: bool = False


def needs_period(text: str) -> bool:
    """Tell whether a paragraph states numbers without any year of its own."""
    return (
        any(letter.isdigit() for letter in text)
        and len(text.split()) > 2  # Page numbers stand alone.
        and _FOOTNOTE.match(text) is None
        and _YEAR.search(text) is None
    )


def period_lines(blocks: Iterable[HtmlText]) -> dict[UUID, str]:
    """Return the period line of every paragraph that needs one and has a certain one."""
    found: dict[UUID, str] = {}
    line: str | None = None
    age = 0
    previous: HtmlText | None = None
    for block in blocks:
        if previous is not None and block.ordinal != previous.ordinal + 1:
            # The parser withheld text here. It may have been another heading.
            line = None
        if block.in_table:
            if previous is not None and not previous.in_table and previous.text.endswith(":"):
                # "... for the third quarter 2026 were as follows:" belongs to the table only.
                line = None if line == previous.text else line
            previous = block
            continue
        previous = block
        age += 1
        if age > HTML_PERIOD_REACH:
            line = None
        if len(block.text) < HTML_PERIOD_LINE_LIMIT and not (
            block.text.startswith(("\u2022", "(", "*")) or _PAGE_FOOTER.search(block.text)
        ):
            if _names_period(block.text):
                line, age = block.text, 0
            elif _ends_period(block.text):
                line = None
        if line is not None and needs_period(block.text):
            found[block.block_id] = line
    return found


def _names_period(text: str) -> bool:
    return bool(
        _PERIOD.search(text)
        and not _ABOUT_A_TABLE.search(text)
        and not _NO_HEADING.search(text)
        and not text.endswith(".")
        and not text[0].islower()
    )


def _ends_period(text: str) -> bool:
    """Tell whether a line starts another part of the document or names a year differently."""
    return bool(
        _NEW_SECTION.match(text)
        or (text.isupper() and len(text.split()) > 1)
        or (_YEAR.search(text) and not text.endswith("."))
    )
