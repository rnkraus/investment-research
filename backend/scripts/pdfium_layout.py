"""Offline layout v2 rules. They add paragraph breaks to the production text rules."""

import re
from collections import Counter
from collections.abc import Callable
from typing import Any

from investment_research.infrastructure.parsing.pdfium_text import Box, Lookup, native_edits
from investment_research.infrastructure.parsing.pdfium_text import layout_edits as text_edits

__all__ = ["Box", "refine", "spacing"]


def layout_edits(
    value: str,
    lookup: Lookup,
    generated: Callable[[int], bool],
    hyphen: Callable[[int], bool],
    counts: Counter[str],
    raised: list[int],
) -> dict[int, str]:
    edits = text_edits(value, lookup, generated, hyphen, counts, raised)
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


def refine(raw: Any, text: Any, value: str, counts: Counter[str], raised: list[int]) -> str:
    return apply_edits(value, native_edits(raw, text, value, counts, raised, layout_edits))
