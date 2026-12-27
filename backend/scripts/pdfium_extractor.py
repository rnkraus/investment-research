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


def highlight(page: PageText, start: int, end: int) -> list[Region]:
    """Return one region per displayed line for an exact range of the page text."""
    if not 0 <= start < end <= len(page.text):
        raise ValueError("invalid text range")
    lines: list[Region] = []
    broken = False
    for char, origin in zip(page.text[start:end], page.origins[start:end], strict=True):
        box = page.regions.get(origin) if origin is not None else None
        if box is None or char.isspace():
            broken = broken or char == "\n"
            continue
        if lines and (_same_line(lines[-1], box) or (not broken and _same_column(lines[-1], box))):
            last = lines[-1]
            lines[-1] = Region(
                min(last.left, box.left),
                min(last.top, box.top),
                max(last.right, box.right),
                max(last.bottom, box.bottom),
            )
        else:
            lines.append(box)
        broken = False
    return lines


def _same_line(line: Region, box: Region) -> bool:
    shared = min(line.bottom, box.bottom) - max(line.top, box.top)
    smaller = min(line.bottom - line.top, box.bottom - box.top)
    # A step back to the left starts a new line even when boxes overlap vertically.
    return shared >= 0.5 * smaller and box.left >= line.left


def _same_column(line: Region, box: Region) -> bool:
    """Continue sideways text, which runs up or down the displayed page."""
    shared = min(line.right, box.right) - max(line.left, box.left)
    narrow, wide = sorted((line.right - line.left, box.right - box.left))
    gap = max(line.top, box.top) - min(line.bottom, box.bottom)
    # A line wider than one character runs across the page. The next line is separate.
    return shared >= 0.5 * narrow and wide <= 1.5 * narrow and gap <= 1.5 * (box.bottom - box.top)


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
