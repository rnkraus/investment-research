"""Experimental native text profile. All offsets are physical PDFium character indices."""

import ctypes
import math
import re
from collections import Counter
from collections.abc import Callable
from functools import lru_cache
from typing import Any, NamedTuple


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


def layout_edits(
    value: str,
    lookup: Lookup,
    generated: Callable[[int], bool],
    hyphen: Callable[[int], bool],
    counts: Counter[str],
    raised: list[int],
    *,
    paragraphs: bool = True,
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

    if not paragraphs:
        return edits
    # Only add a blank line at an existing sentence break with a large downward step.
    for match in re.finditer(r"[.!?][ \t]*\r?\n[ \t]*[A-Z]", value):
        a, b = lookup(match.start()), lookup(match.end() - 1)
        if a and b and a.bottom - b.bottom >= 1.55 * max(a.height, b.height) and b.left <= a.left:
            i = value.index("\n", match.start(), match.end())
            edits[i] = "\n\n"
            counts["paragraph"] += 1
    return edits


def apply_edits(value: str, edits: dict[int, str]) -> str:
    if not edits:
        return value
    return "".join(edits.get(i, char) for i, char in enumerate(value))


def spacing(
    value: str,
    lookup: Lookup,
    generated: Callable[[int], bool],
    hyphen: Callable[[int], bool],
    counts: Counter[str],
    raised: list[int],
) -> str:
    return apply_edits(value, layout_edits(value, lookup, generated, hyphen, counts, raised))


def native_edits(
    raw: Any,
    text: Any,
    value: str,
    counts: Counter[str],
    raised: list[int],
    *,
    paragraphs: bool = True,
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

    return layout_edits(
        value,
        lookup,
        lambda i: raw.FPDFText_IsGenerated(text, i) == 1,
        lambda i: raw.FPDFText_IsHyphen(text, i) == 1,
        counts,
        raised,
        paragraphs=paragraphs,
    )


def refine(raw: Any, text: Any, value: str, counts: Counter[str], raised: list[int]) -> str:
    return apply_edits(value, native_edits(raw, text, value, counts, raised))
