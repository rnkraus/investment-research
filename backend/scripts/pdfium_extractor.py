"""Locate text of the production PDFium extractor on the displayed page. Offline checks only."""

import json
import re
import sys
from importlib import import_module

from investment_research.infrastructure.parsing.pdfium_text import (
    PageText,
    Region,
    assemble,
    attach_markers,
    extract_page,
    highlight,
)

__all__ = [
    "PageText",
    "Region",
    "assemble",
    "attach_markers",
    "extract_page",
    "highlight",
    "locate",
    "occurrences",
]


def occurrences(text: str, phrase: str) -> list[tuple[int, int]]:
    """Find exact words with any whitespace between them, as in the B.1 scoring rule."""
    pattern = r"\s+".join(re.escape(word) for word in phrase.split())
    if not pattern:
        raise ValueError("empty phrase")
    return [match.span() for match in re.finditer(pattern, text)]


def locate(max_bytes: int) -> None:
    """Return regions for exact phrases in one bounded PDF. Emit no page text."""
    requests = json.loads(sys.stdin.buffer.readline(256_000))
    data = sys.stdin.buffer.read(max_bytes + 1)
    if not 0 < len(data) <= max_bytes or not 1 <= len(requests) <= 64:
        raise ValueError("invalid location request")
    raw = import_module("pypdfium2.raw")
    with import_module("pypdfium2").PdfDocument(data) as pdf:
        for number, phrase in requests:
            page = pdf[number - 1]
            text = page.get_textpage()
            try:
                result = extract_page(raw, page, text)
            finally:
                text.close()
                page.close()
            print(
                json.dumps([highlight(result, *span) for span in occurrences(result.text, phrase)])
            )
