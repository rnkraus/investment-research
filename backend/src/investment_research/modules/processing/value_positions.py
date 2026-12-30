"""Where the numbers of a PDF page end on the printed page, and where words stand beside them.

Numbers of one table column share their right edge, also if the table continues on the next page.
Words over several columns name them, so they show where another table starts. The positions only
show which column a value belongs to. They are no evidence.
"""

import re
from collections.abc import Sequence
from itertools import pairwise
from statistics import median_low

# Edges are parts of the page width, counted from its left side.
EDGE_SCALE = 10_000
UNKNOWN_EDGE = -1
# The right edges of the same column on two pages. In the local PDFs they differ by less than half.
_TABLE_TOLERANCE = 100
# A percent sign or bracket can move a value a little within its column.
_VALUE_TOLERANCE = 200

# A column name can reach a little beyond the values below it.
_NAME_TOLERANCE = 300

# A number without signs and brackets, which may hang over the edge, or a dash for an empty value.
_NUMBER = re.compile(
    r"\d[\d,.]*|[\u2212\u2013\u2014-](?![\w$\u20ac\u00a3\u00a5\u20a9(.\u2212\u2013\u2014-])"
)


def value_ends(text: str) -> list[int]:
    """Return the position behind every number or dash of a text, in order."""
    return [match.start() + len(match[0].rstrip(".,")) for match in _NUMBER.finditer(text)]


def column_edges(rows: Sequence[Sequence[int]]) -> tuple[int, ...] | None:
    """Return the usual edge of every column of rows with the same number of values."""
    placed = [row for row in rows if UNKNOWN_EDGE not in row]
    if not placed:
        return None
    edges = tuple(median_low(column) for column in zip(*placed, strict=True))
    if any(right - left <= 2 * _TABLE_TOLERANCE for left, right in pairwise(edges)):
        return None
    return edges


def same_columns(first: Sequence[int], second: Sequence[int]) -> bool:
    """Return whether the columns of two table parts stand exactly below each other."""
    return len(first) == len(second) and all(
        abs(a - b) <= _TABLE_TOLERANCE for a, b in zip(first, second, strict=True)
    )


def column_of_words(left: int, right: int, columns: Sequence[int]) -> int | None:
    """Return the column that words stand over, or nothing for a title or a label on the left.

    Names of neighboring columns stand side by side, so words much wider than a column are a title.
    """
    if len(columns) < 2:
        return None
    start = 2 * columns[0] - columns[1]
    if left < start - _TABLE_TOLERANCE:
        return None
    middle = (left + right) // 2
    for index, edge in enumerate(columns):
        if start < middle <= edge + _NAME_TOLERANCE:
            return index if right - left <= edge - start + _NAME_TOLERANCE else None
        start = edge
    return None


def assign_columns(edges: Sequence[int], columns: Sequence[int]) -> tuple[int, ...] | None:
    """Return the column of every value from left to right, or nothing if one of them is unsure."""
    gap = min((right - left for left, right in pairwise(columns)), default=0)
    found: list[int] = []
    for edge in edges:
        nearest = min(range(len(columns)), key=lambda index: abs(columns[index] - edge))
        if (
            edge == UNKNOWN_EDGE
            or abs(columns[nearest] - edge) > min(_VALUE_TOLERANCE, gap // 3)
            or (found and nearest <= found[-1])
        ):
            return None
        found.append(nearest)
    return tuple(found)
