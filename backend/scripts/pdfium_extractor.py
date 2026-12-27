"""Experimental single-pass PDFium text with a position for every native character."""

import ctypes
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass
from importlib import import_module
from typing import Any, NamedTuple

from scripts.pdfium_layout import native_edits

# PDFium maps page points to integers. A large virtual page keeps the fractions precise.
_GRID = 1_000_000
_MARKER = re.compile(r"(?<!\S)\(\d{1,2}\)(?!\S)")


class Region(NamedTuple):
    """Fractions of the displayed page from its top left, after rotation and cropping."""

    left: float
    top: float
    right: float
    bottom: float


@dataclass(frozen=True, slots=True)
class PageText:
    text: str
    # Native character index per output character. None marks an inserted character.
    origins: tuple[int | None, ...]
    regions: dict[int, Region]
    raised: int
    unaligned: int
    counts: Counter[str]

    def highlight(self, start: int, end: int) -> list[Region]:
        """Return one region per displayed line for an exact range of the page text."""
        if not 0 <= start < end <= len(self.text):
            raise ValueError("invalid text range")
        lines: list[Region] = []
        broken = False
        for char, origin in zip(self.text[start:end], self.origins[start:end], strict=True):
            box = self.regions.get(origin) if origin is not None else None
            if box is None or char.isspace():
                broken = broken or char == "\n"
                continue
            if lines and (
                _same_line(lines[-1], box) or (not broken and _same_column(lines[-1], box))
            ):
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


def assemble(value: str, edits: dict[int, str]) -> tuple[str, tuple[int | None, ...]]:
    """Apply edits and normalize line endings while keeping each character's origin."""
    pieces: list[tuple[str, int | None]] = []
    for i, char in enumerate(value):
        for new in edits.get(i, char):
            kept = new == char or (char == "\ufffe" and new == "-")
            pieces.append((new, i if kept else None))
    text: list[str] = []
    origins: list[int | None] = []
    for position, (char, origin) in enumerate(pieces):
        if char == "\r":
            if position + 1 < len(pieces) and pieces[position + 1][0] == "\n":
                continue
            char = "\n"
        text.append(char)
        origins.append(origin)
    return "".join(text), tuple(origins)


def _marker_target(
    text: str, origins: tuple[int | None, ...], regions: dict[int, Region], start: int, end: int
) -> int | None:
    """Return where a displaced superscript marker belongs, or None to leave it in place."""

    def box(i: int) -> Region | None:
        origin = origins[i]
        return regions.get(origin) if origin is not None else None

    own = [b for i in range(start, end) if (b := box(i)) is not None]
    first = text.rfind("\n", 0, start) + 1
    line = [(i, b) for i in range(first, start) if (b := box(i)) is not None]
    if len(own) != end - start or not line:
        return None
    left, right = own[0].left, own[-1].right
    top, bottom = min(b.top for b in own), max(b.bottom for b in own)
    if left >= line[-1][1].left:
        return None  # The marker follows the text before it, as displayed.
    row = [(i, b) for i, b in line if min(b.bottom, bottom) - max(b.top, top) > 0]
    before = [(b.right, i, b) for i, b in row if b.left < left]
    if not before:
        return None
    _, index, anchor = max(before)
    width = right - left
    if (
        not text[index].isalpha()
        or text[index + 1].isalnum()
        or bottom - top >= 0.9 * (anchor.bottom - anchor.top)
        or not -0.2 * width <= left - anchor.right <= width
        # The displayed gap must be empty.
        or any(b.left < right - 0.2 * width for _, b in row if b.left >= left)
    ):
        return None
    return index + 1


def attach_markers(
    text: str, origins: tuple[int | None, ...], regions: dict[int, Region]
) -> tuple[str, tuple[int | None, ...], int]:
    """Move a footnote marker from the end of a table row back to its displayed label.

    Behind the last amount, "(3)" would read like a negative value.
    """
    moved = 0
    for start, end in [match.span() for match in _MARKER.finditer(text)]:
        target = _marker_target(text, origins, regions, start, end)
        if target is None:
            continue
        # The space before the marker stays at the row end. Offsets of later text do not change.
        order = [*range(target), *range(start, end), *range(target, start), *range(end, len(text))]
        text = "".join(text[i] for i in order)
        origins = tuple(origins[i] for i in order)
        moved += 1
    return text, origins, moved


def _native_indices(raw: Any, text: Any, value: str) -> dict[int, int]:
    """Map string to native indices. Drop a character whose native value disagrees."""
    aligned = text.count_chars() == len(value)
    indices = {}
    for i, char in enumerate(value):
        index = i if aligned else raw.FPDFText_GetCharIndexFromTextIndex(text, i)
        if index >= 0 and (char == "\ufffe" or raw.FPDFText_GetUnicode(text, index) == ord(char)):
            indices[i] = index
    return indices


def _region(raw: Any, page: Any, text: Any, index: int) -> Region | None:
    rect = raw.FS_RECTF()
    if not raw.FPDFText_GetLooseCharBox(text, index, ctypes.byref(rect)):
        return None
    corners = []
    for x, y in ((rect.left, rect.top), (rect.right, rect.bottom)):
        device_x, device_y = ctypes.c_int(), ctypes.c_int()
        if not raw.FPDF_PageToDevice(
            page, 0, 0, _GRID, _GRID, 0, x, y, ctypes.byref(device_x), ctypes.byref(device_y)
        ):
            return None
        corners.append((device_x.value / _GRID, device_y.value / _GRID))
    (x1, y1), (x2, y2) = corners
    box = Region(
        max(0.0, min(x1, x2)), max(0.0, min(y1, y2)), min(1.0, max(x1, x2)), min(1.0, max(y1, y2))
    )
    # Text outside the visible page has no area left after clipping.
    return box if box.left < box.right and box.top < box.bottom else None


def extract_page(raw: Any, page: Any, text: Any) -> PageText:
    """Read one page once. Rotated or unaligned pages keep their text and gain positions."""
    from scripts.pdf_text_probe import raised_digits

    value: str = text.get_text_range()
    counts: Counter[str] = Counter()
    raised: list[int] | None = []
    edits: dict[int, str] = {}
    if value and not page.get_rotation():
        raised = raised_digits(raw, text, value)
        if raised is not None:
            edits = native_edits(raw, text, value, counts, raised, paragraphs=False)
    output, string_origins = assemble(value, edits)
    native = _native_indices(raw, text, value)
    origins = tuple(native.get(i) if i is not None else None for i in string_origins)
    regions = {}
    for char, index, source in zip(output, origins, string_origins, strict=True):
        if source is None:
            counts["inserted"] += 1
        elif char.isspace():
            continue
        elif index is None:
            counts["unmapped"] += 1
        elif (box := _region(raw, page, text, index)) is None:
            counts["unplaced"] += 1
        else:
            regions[index] = box
            counts["placed"] += 1
    output, origins, moved = attach_markers(output, origins, regions)
    if moved:
        counts["marker"] += moved
    return PageText(output, origins, regions, len(raised or ()), int(raised is None), counts)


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
                json.dumps([result.highlight(*span) for span in occurrences(result.text, phrase)])
            )
