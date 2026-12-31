"""PDFium page text with a position for every native character.

The rules were accepted in eval/visual-evidence.md sections B.2.2p to B.2.2r. The offline
checks import this module, so they test the production code. It never loads PDFium itself.
"""

import ctypes
import math
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from statistics import median
from typing import Any, NamedTuple

from investment_research.modules.processing.value_positions import (
    EDGE_SCALE,
    UNKNOWN_EDGE,
    value_ends,
)

# PDFium maps page points to integers. A large virtual page keeps the fractions precise.
_GRID = 1_000_000
_MARKER = re.compile(r"(?<!\S)\(\d{1,2}\)(?!\S)")


class Box(NamedTuple):
    left: float
    bottom: float
    right: float
    top: float

    @property
    def height(self) -> float:
        return self.top - self.bottom


type Lookup = Callable[[int], Box | None]


def horizontal_gap(a: Box, b: Box) -> float | None:
    scale = max(a.height, b.height)
    if min(a.height, b.height) < 0.8 * scale or abs(a.bottom - b.bottom) > 0.15 * scale:
        return None
    return (b.left - a.right) / scale


class Region(NamedTuple):
    """Fractions of the displayed page from its top left, after rotation and cropping."""

    left: float
    top: float
    right: float
    bottom: float


# Text that starts within this part of the page width beside the leftmost text is no column name.
_LEFT_SIDE = 0.05
# More groups than one per this many characters of a page are no table. They would only fill the
# bounded answer of the parser, so such a page keeps no groups.
_GROUP_CHARACTERS = 8
# A gap between two groups of words, in usual character widths of their line.
_WORD_GAP = 1.5


class _WordGroup(NamedTuple):
    start: int
    left: float
    right: float
    letters: bool


@dataclass(frozen=True, slots=True)
class PageText:
    text: str
    # Native character index per output character. None marks an inserted character.
    origins: tuple[int | None, ...]
    regions: dict[int, Region]
    raised: int
    unaligned: int
    counts: Counter[str]


def raised_digits(raw: Any, text: Any, original: str) -> list[int] | None:
    """Find B.2.2 digit boundaries. Return None if native and string indices differ."""
    if text.count_chars() != len(original):
        return None
    positions: list[int] = []
    for i in range(1, len(original)):
        if not (original[i - 1].isdecimal() and original[i].isdecimal()):
            continue
        if any(raw.FPDFText_GetUnicode(text, j) != ord(original[j]) for j in (i - 1, i)):
            return None
        old_size = raw.FPDFText_GetFontSize(text, i - 1)
        if not 0 < raw.FPDFText_GetFontSize(text, i) < old_size:
            continue
        x, y, px, py = (ctypes.c_double() for _ in range(4))
        if (
            raw.FPDFText_GetCharOrigin(text, i, ctypes.byref(x), ctypes.byref(y))
            and raw.FPDFText_GetCharOrigin(text, i - 1, ctypes.byref(px), ctypes.byref(py))
            and x.value > px.value
            and 0 < y.value - py.value < old_size
        ):
            positions.append(i)
    return positions


def layout_edits(
    value: str,
    lookup: Lookup,
    generated: Callable[[int], bool],
    hyphen: Callable[[int], bool],
    counts: Counter[str],
    raised: list[int],
) -> dict[int, str]:
    """Compare advance boxes, not ink edges. Preserve source order and real spaces."""
    edits = {i: " " + value[i] for i in raised}
    for match in re.finditer(r"(?<=[A-Za-z])(?=[A-Za-z(])|(?<= -)(?=[A-Za-z])", value):
        i = match.start()
        a, b = lookup(i - 1), lookup(i)
        if not a or not b:
            continue
        gap = horizontal_gap(a, b)
        if gap is None or gap < 0.13:
            continue
        # Avoid splitting letter-spaced headings at every glyph.
        if gap < 0.4:
            neighbors = []
            for j in (i - 1, i + 1):
                if 0 < j < len(value) and value[j - 1 : j + 1].isalpha():
                    c, d = lookup(j - 1), lookup(j)
                    if c and d and (adjacent := horizontal_gap(c, d)) is not None:
                        neighbors.append(adjacent)
            if not neighbors or min(neighbors) > gap * 0.5:
                continue
        edits[i] = " " + value[i]
        counts["gap"] += 1

    for match in re.finditer(r"(?<=[A-Za-z]) ([A-Za-z])", value):
        i = match.start()
        if not generated(i):
            continue
        a, b = lookup(i - 1), lookup(i + 1)
        if a and b and (gap := horizontal_gap(a, b)) is not None and -0.02 <= gap <= 0.01:
            edits[i] = ""
            counts["tight"] += 1

    for match in re.finditer(r"(?<=[A-Za-z])\ufffe(?=[A-Za-z])", value):
        i = match.start()
        if not hyphen(i):
            continue
        a, b = lookup(i - 1), lookup(i + 1)
        if a and b and a.bottom - b.bottom > 0.5 * max(a.height, b.height):
            edits[i] = "-\n"
            counts["hyphen"] += 1

    return edits


type LayoutRules = Callable[
    [str, Lookup, Callable[[int], bool], Callable[[int], bool], Counter[str], list[int]],
    dict[int, str],
]


def native_edits(
    raw: Any,
    text: Any,
    value: str,
    counts: Counter[str],
    raised: list[int],
    rules: LayoutRules = layout_edits,
) -> dict[int, str]:
    """Skip pages with any unresolved index drift, even at matching string lengths."""
    for i, char in enumerate(value):
        if raw.FPDFText_GetUnicode(text, i) != ord(char) and char != "\ufffe":
            counts["drift"] += 1
            return {j: " " + value[j] for j in raised}

    @lru_cache(maxsize=64)
    def lookup(i: int) -> Box | None:
        rect = raw.FS_RECTF()
        if not raw.FPDFText_GetLooseCharBox(text, i, ctypes.byref(rect)):
            return None
        box = Box(rect.left, rect.bottom, rect.right, rect.top)
        if (
            not all(math.isfinite(x) for x in box)
            or box.right <= box.left
            or box.height <= 0
            or raw.FPDFText_GetCharAngle(text, i) != 0
        ):
            return None
        return box

    return rules(
        value,
        lookup,
        lambda i: raw.FPDFText_IsGenerated(text, i) == 1,
        lambda i: raw.FPDFText_IsHyphen(text, i) == 1,
        counts,
        raised,
    )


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
    return displayed_region(raw, page, rect.left, rect.top, rect.right, rect.bottom)


def displayed_region(
    raw: Any, page: Any, left: float, top: float, right: float, bottom: float
) -> Region | None:
    """Convert a box in page points to the displayed page. Return None outside of it."""
    corners = []
    for x, y in ((left, top), (right, bottom)):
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
    # A box outside the visible page has no area left after clipping.
    return box if box.left < box.right and box.top < box.bottom else None


def extract_page(raw: Any, page: Any, text: Any) -> PageText:
    """Read one page once. Rotated or unaligned pages keep their text and gain positions."""
    value: str = text.get_text_range()
    counts: Counter[str] = Counter()
    raised: list[int] | None = []
    edits: dict[int, str] = {}
    if value and not page.get_rotation():
        raised = raised_digits(raw, text, value)
        if raised is not None:
            edits = native_edits(raw, text, value, counts, raised)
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


def value_edges(page: PageText) -> tuple[int, ...]:
    """Return the right edge of every number of the page text, in the order of `value_ends`."""
    edges = []
    for end in value_ends(page.text):
        origin = page.origins[end - 1]
        box = page.regions.get(origin) if origin is not None else None
        edges.append(UNKNOWN_EDGE if box is None else round(box.right * EDGE_SCALE))
    return tuple(edges)


def word_spans(page: PageText) -> tuple[tuple[int, int, int], ...]:
    """Return the position in the text and both edges of every group of words beside the left side.

    A gap wider than between two words of the line separates groups. Column names form such groups,
    while titles and row labels usually start on the left.
    """
    if not page.regions:
        return ()
    margin = min(box.left for box in page.regions.values()) + _LEFT_SIDE
    groups: list[_WordGroup] = []
    offset = 0
    for line in page.text.splitlines(keepends=True):
        placed = [
            (index, box)
            for index in range(offset, offset + len(line))
            if (origin := page.origins[index]) is not None
            and (box := page.regions.get(origin)) is not None
        ]
        offset += len(line)
        if not placed:
            continue
        gap = _WORD_GAP * median(box.right - box.left for _, box in placed)
        first = len(groups)
        for index, box in placed:
            letter = page.text[index].isalpha()
            last = groups[-1] if len(groups) > first else None
            if last is not None and last.left <= box.left <= last.right + gap:
                groups[-1] = _WordGroup(
                    last.start, last.left, max(last.right, box.right), last.letters or letter
                )
            else:
                groups.append(_WordGroup(index, box.left, box.right, letter))
    beside = [each for each in groups if each.letters and each.left >= margin]
    if len(beside) * _GROUP_CHARACTERS > len(page.text):
        return ()
    return tuple(
        (each.start, round(each.left * EDGE_SCALE), round(each.right * EDGE_SCALE))
        for each in beside
    )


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


def _visible(text: str) -> tuple[str, list[int]]:
    """Drop whitespace and keep the position of each remaining character."""
    # Stored text replaces NUL with a space. U+FFFE and U+00AD mark a displayed hyphen.
    positions = [i for i, char in enumerate(text) if not char.isspace() and char != "\x00"]
    return "".join("-" if text[i] in "\ufffe\xad" else text[i] for i in positions), positions


def passage_ranges(text: str, passage: str) -> list[tuple[int, int]]:
    """Find the same visible characters, also in text that another parser spaced differently.

    A match must start and end at whitespace or the page edge. Otherwise "500" would match
    inside "1,500" or "(500)". Overlapping matches count separately.
    """
    wanted, _ = _visible(passage)
    if not wanted:
        raise ValueError("empty passage")
    haystack, positions = _visible(text)
    found = []
    at = haystack.find(wanted)
    while at >= 0:
        start, end = positions[at], positions[at + len(wanted) - 1] + 1
        before, after = text[start - 1 : start], text[end : end + 1]
        if all(not edge or edge.isspace() or edge == "\x00" for edge in (before, after)):
            found.append((start, end))
        at = haystack.find(wanted, at + 1)
    return found


def fully_placed(page: PageText, start: int, end: int) -> bool:
    """Report whether every source character of the range has a visible position."""
    return all(
        char.isspace() or (origin is not None and origin in page.regions)
        for char, origin in zip(page.text[start:end], page.origins[start:end], strict=True)
    )
