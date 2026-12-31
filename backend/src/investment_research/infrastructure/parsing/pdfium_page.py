"""Render one PDF page and locate a cited passage. Only an isolated parser child may call it."""

import struct
import zlib
from typing import Any

from investment_research.infrastructure.parsing.pdfium import open_pdf, read_page
from investment_research.infrastructure.parsing.pdfium_text import (
    PageText,
    fully_placed,
    highlight,
    passage_ranges,
)
from investment_research.modules.processing.page_view import (
    PAGE_VIEW_PIXELS,
    PNG_SIGNATURE,
    PageRegion,
    PageView,
    PageViewRequest,
)
from investment_research.modules.processing.ports import DocumentParserError

# The densest archived page has about 16,000 characters.
MAX_PAGE_CHARACTERS = 100_000
_CHANNELS = 3


def view_page(body: bytes, request: PageViewRequest) -> PageView:
    """Render the requested page. Mark the passage only if it is found exactly once."""

    if len(body) != request.passage_bytes + request.original_bytes:
        raise DocumentParserError("page request does not match its declared size")
    try:
        passage = body[: request.passage_bytes].decode("utf-8", errors="strict")
    except UnicodeDecodeError as error:
        raise DocumentParserError("passage is not valid UTF-8") from error
    if not passage.replace("\x00", " ").strip():
        raise DocumentParserError("passage contains no visible text")

    with open_pdf(body[request.passage_bytes :], max_pages=request.max_pdf_pages) as (raw, pdf):
        if request.page_number > len(pdf):
            raise DocumentParserError("PDF does not contain the requested page")
        page = pdf[request.page_number - 1]
        try:
            text = read_page(raw, page, max_characters=MAX_PAGE_CHARACTERS)
            width, height, image = render_page(raw, page, PAGE_VIEW_PIXELS)
        finally:
            page.close()

    ranges = passage_ranges(text.text, passage)
    regions = _regions(text, *ranges[0]) if len(ranges) == 1 else ()
    return PageView(
        page_number=request.page_number,
        width=width,
        height=height,
        passage="AMBIGUOUS" if len(ranges) > 1 else "LOCATED" if regions else "NOT_FOUND",
        regions=regions,
        image_png=image,
    )


def _regions(text: PageText, start: int, end: int) -> tuple[PageRegion, ...]:
    """Return no region instead of marking only a part of the passage."""

    if not fully_placed(text, start, end):
        return ()
    return tuple(PageRegion(**box._asdict()) for box in highlight(text, start, end))


def render_page(raw: Any, page: Any, longest_side: int) -> tuple[int, int, bytes]:
    """Scale the displayed page to a fixed pixel limit, whatever size the PDF declares."""

    longest = max(page.get_size())
    if not 0 < longest < float("inf"):
        raise DocumentParserError("PDF page has no usable size")
    # PDFium rounds each side up. Half a pixel keeps the longest side within the limit.
    bitmap = page.render(
        scale=(longest_side - 0.5) / longest,
        may_draw_forms=False,
        force_bitmap_format=raw.FPDFBitmap_BGR,
        rev_byteorder=True,
    )
    try:
        return bitmap.width, bitmap.height, encode_png(bitmap)
    finally:
        bitmap.close()


def encode_png(bitmap: Any) -> bytes:
    """Encode RGB rows with the standard library. PDFium pads rows, PNG does not."""

    data, row = bytes(bitmap.buffer), bitmap.width * _CHANNELS
    rows = b"".join(
        b"\x00" + data[start : start + row]
        for start in range(0, bitmap.height * bitmap.stride, bitmap.stride)
    )
    header = struct.pack(">IIBBBBB", bitmap.width, bitmap.height, 8, 2, 0, 0, 0)
    chunks = ((b"IHDR", header), (b"IDAT", zlib.compress(rows, 6)), (b"IEND", b""))
    return PNG_SIGNATURE + b"".join(
        struct.pack(">I", len(content))
        + kind
        + content
        + struct.pack(">I", zlib.crc32(kind + content))
        for kind, content in chunks
    )
