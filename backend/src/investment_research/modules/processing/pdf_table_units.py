"""Recognize an explicit financial scale in an otherwise unstructured PDF page."""

import re
from collections.abc import Sequence
from typing import Annotated

from pydantic import Field

from .search_context import is_table_row

PDF_TABLE_PAGE_BLOCK_LIMIT = 32
PDF_TABLE_PAGE_CHARACTER_LIMIT = 12_000
PDF_TABLE_UNIT_HEADER_LIMIT = 120

type PdfTableUnitHeader = Annotated[
    str, Field(min_length=1, max_length=PDF_TABLE_UNIT_HEADER_LIMIT)
]

_UNIT_HEADER = re.compile(
    r"^[^\S\n]*(?P<header>\([^\S\n]*(?:(?:amounts|dollars|[A-Z]{3}|US\$|[$€£])[^\S\n]+)?"
    r"(?:in[^\S\n]+)?(?:thousands|millions|billions)"
    r"(?:[^\S\n]+of[^\S\n]+(?:dollars|euros|pounds|yen|won))?"
    r"(?:[^\S\n]*,[^\S\n]*except[^\n()]{1,70})?[^\S\n]*\))[^\S\n]*$",
    re.IGNORECASE | re.MULTILINE,
)
# The same declaration may also share its line with other text at the head of a table.
_UNIT_AT_HEAD = re.compile(
    r"\([^()\n]{0,40}\bin[^\S\n]+(?:thousands|millions|billions)\b[^()\n]{0,80}\)"
    r"|^[^\S\n]*(?:(?:amounts|dollars|[$\u20ac\u00a3])[^\S\n]+)?"
    r"in[^\S\n]+(?:thousands|millions|billions)\b(?:[^\S\n]*,[^\S\n]*except[^\n()]{1,70})?[^\S\n]*$",
    re.IGNORECASE | re.MULTILINE,
)
# Any mention of a scale, to notice a second one.
_SCALE = re.compile(r"\bin[^\S\n]+(?:thousands|millions|billions)\b", re.IGNORECASE)
# The title, the unit and "unaudited" may each take lines above or below the column labels.
_HEAD_LINES = 6
_COLUMN_SEPARATOR = re.compile(r"[^\S\n]{2,}|\t")
_NUMBER_CELL = re.compile(r"\(?[\u2212-]?[$€£]?[^\S\n]*\d[\d,.]*\)?")


def has_table_number_rows(text: str) -> bool:
    """Require a labeled row with at least two space-separated numeric columns."""

    for line in text.splitlines():
        columns = _COLUMN_SEPARATOR.split(line.strip())
        if (
            len(columns) >= 3
            and columns[0][0].isalpha()
            and sum(_NUMBER_CELL.fullmatch(value) is not None for value in columns[1:]) >= 2
        ):
            return True
    return False


def pdf_page_table_unit_header(block_texts: Sequence[str]) -> str | None:
    """Return the original page-opening declaration when its scope is unambiguous."""

    if (
        not 0 < len(block_texts) <= PDF_TABLE_PAGE_BLOCK_LIMIT
        or sum(map(len, block_texts)) > PDF_TABLE_PAGE_CHARACTER_LIMIT
    ):
        return None
    opening = _UNIT_HEADER.search(block_texts[0])
    if opening is None or has_table_number_rows(block_texts[0][: opening.start()]):
        return None
    header = opening["header"]
    normalized = " ".join(header.casefold().split())
    if len(header) > PDF_TABLE_UNIT_HEADER_LIMIT or any(
        " ".join(match["header"].casefold().split()) != normalized
        for text in block_texts
        for match in _UNIT_HEADER.finditer(text)
    ):
        return None
    return header


def continued_table_unit(
    heading: str, label_start: int, label_end: int, later_texts: Sequence[str]
) -> tuple[int, int] | None:
    """Return the range of the unit at the head of a table, or nothing if it is not certain.

    It must stand in the column labels or a few lines beside them, with no table row in between. A
    later unit could replace it, so none may follow.
    """

    if any(_SCALE.search(text) for text in later_texts):
        return None
    start, end = label_start, label_end
    for _ in range(_HEAD_LINES):
        line = heading.rfind("\n", 0, max(0, start - 1)) + 1
        if start == 0 or is_table_row(heading[line:start]):
            break
        start = line
    for _ in range(_HEAD_LINES):
        following = heading.find("\n", end)
        line = len(heading) if following < 0 else following + 1
        if end == len(heading) or is_table_row(heading[end:line]):
            break
        end = line
    head = heading[start:end]
    found = [match for match in _UNIT_AT_HEAD.finditer(head)]
    if len(found) != 1 or len(_SCALE.findall(head)) != 1 or _SCALE.search(heading[end:]):
        return None
    text = found[0][0]
    if len(text.strip()) > PDF_TABLE_UNIT_HEADER_LIMIT:
        return None
    first = start + found[0].start() + len(text) - len(text.lstrip())
    return first, first + len(text.strip())
