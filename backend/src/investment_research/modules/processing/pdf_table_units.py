"""Recognize an explicit financial scale in an otherwise unstructured PDF page."""

import re
from collections.abc import Sequence
from typing import Annotated

from pydantic import Field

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
