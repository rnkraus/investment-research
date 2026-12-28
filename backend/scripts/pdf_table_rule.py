"""Link the numbers of a page to row label and column heading by their positions.

The rule needs words with boxes and, if available, the drawn horizontal lines. It has no
company or document knowledge. A number without a safe label is counted and not linked.
"""

import re
from dataclasses import dataclass, field
from itertools import pairwise
from statistics import median
from typing import Any, NamedTuple

from scripts.pdf_table_trial import Link, rows_of, value

# All distances are multiples of the median text height.
WORD_GAP = 0.6
PERCENT_GAP = 1.5
HEADING_GAP = 4.0
LINE_BELOW = 2.5
SAME_LEFT = 0.3
NO_ROOM = 1.0
# Touching pieces of one drawn line, and lines at the same height.
TOUCHING = 0.03
# A centered heading may start slightly outside its column.
OUTSIDE = 0.5
# Boxes share a column if this part of the narrower one overlaps.
SHARED = 0.5
TOUCHED = 0.3

_AMOUNT = re.compile(r"[$\u20ac]?\(?[$\u20ac]?[-+\u2212]?[$\u20ac]?\d[\d.,]*\)?%?\)?")
_YEAR = re.compile(r"(?:19|20)\d\d")
_ADDRESS = re.compile(r"https?://|www\.")


class Piece(NamedTuple):
    """Words that belong together. Positions are in text heights from the top left."""

    text: str
    left: float
    top: float
    right: float
    bottom: float

    @property
    def center(self) -> float:
        return (self.left + self.right) / 2

    @property
    def amount(self) -> bool:
        return value(self.text) is not None and not _YEAR.fullmatch(self.text.strip())

    @property
    def heading(self) -> bool:
        """Several numbers in one piece are a reading error, not a heading."""
        return bool(_YEAR.fullmatch(self.text.strip()) or re.search(r"[^\W\d_]", self.text))


@dataclass
class Row:
    pieces: list[Piece]
    label: list[Piece] = field(default_factory=list)

    @property
    def amounts(self) -> list[Piece]:
        return [piece for piece in self.pieces if piece.amount]


def _joins(before: Piece, after: Piece, first_word: str) -> bool:
    """Decide whether the next word of a row continues the piece before it."""
    gap = after.left - before.right
    if after.text == "%" and _AMOUNT.fullmatch(before.text):
        return gap < PERCENT_GAP
    if before.text in "$\u20ac":
        return gap < WORD_GAP and _AMOUNT.fullmatch(after.text) is not None
    if after.text in "$\u20ac" or gap >= WORD_GAP:
        return False
    # Two amounts side by side are two columns, even without a gap. "1, 2026" is a date.
    return not (_AMOUNT.fullmatch(first_word) and _AMOUNT.fullmatch(after.text)) or (
        before.text.endswith(",")
    )


def pieces_of(words: list[Piece]) -> list[Piece]:
    """Join the words of one row where the gap is a normal space."""
    found: list[Piece] = []
    last = ""
    for word in sorted(words, key=lambda each: each.left):
        if found and _joins(found[-1], word, last):
            before = found[-1]
            found[-1] = Piece(
                f"{before.text} {word.text}",
                before.left,
                min(before.top, word.top),
                max(before.right, word.right),
                max(before.bottom, word.bottom),
            )
        else:
            found.append(word)
        last = word.text
    return [piece for piece in found if re.search(r"\w", piece.text)]


def scaled(boxes: list[list[Any]], aspect: float, height: float) -> list[list[Any]]:
    """Convert page fractions, so that both directions use the text height as unit."""
    return [
        [
            *box[:-4],
            box[-4] * aspect / height,
            box[-3] / height,
            box[-2] * aspect / height,
            box[-1] / height,
        ]
        for box in boxes
    ]


def shared(piece: Piece, left: float, right: float) -> float:
    """Return the overlapping part of the narrower width."""
    width = min(piece.right, right) - max(piece.left, left)
    return width / min(piece.right - piece.left, right - left)


def columns_of(rows: list[Row]) -> list[list[Piece]]:
    """Amounts that overlap horizontally share a column, whatever their alignment."""
    columns: list[list[Piece]] = []
    amounts = [piece for row in rows for piece in row.amounts]
    for piece in sorted(amounts, key=lambda each: each.center):
        if columns and any(shared(piece, p.left, p.right) >= SHARED for p in columns[-1]):
            columns[-1].append(piece)
        else:
            columns.append([piece])
    return columns


def extent(pieces: list[Piece]) -> list[float]:
    return [min(piece.left for piece in pieces), max(piece.right for piece in pieces)]


def separate(piece: Piece) -> list[Piece]:
    """Undo what OCR joined across columns. Only a currency sign proves a new column.

    A space alone does not: "1 234" may be one number with a lost comma.
    """
    width = (piece.right - piece.left) / len(piece.text)
    found = []
    start = 0
    for match in re.finditer(r"(?<=[\d)%])\s*[$\u20ac]\s*(?=[\d(]|$)|$", piece.text):
        text = piece.text[start : match.start()]
        if re.search(r"\w", text):
            left, right = piece.left + start * width, piece.left + match.start() * width
            found.append(piece._replace(text=text, left=left, right=right))
        start = match.end()
    return found


def is_data(row: Row) -> bool:
    """A table row holds amounts, with nothing but a label before the first one."""
    amounts = row.amounts
    return bool(amounts) and sum(p.right <= amounts[0].left for p in row.pieces) <= 1


def tables_of(rows: list[Row]) -> list[tuple[int, int]]:
    """Return first and last data row of each table. Text above the columns ends a table."""
    found: list[tuple[int, int]] = []
    current: list[int] = []
    for i, row in enumerate(rows):
        if is_data(row) and (row.pieces[0] not in row.amounts or current):
            current.append(i)
        elif current:
            columns = columns_of([rows[j] for j in current])
            start = extent(columns[0])[0]
            if any(piece.right > start and piece.heading for piece in row.pieces):
                found.append((current[0], current[-1]))
                current = []
    if current:
        found.append((current[0], current[-1]))
    return found


def underline(piece: Piece, row: Row, lines: list[Piece]) -> Piece | None:
    """Return the line drawn below one heading, but not a line below the whole row."""
    middle = (piece.top + piece.bottom) / 2
    below = [
        line
        for line in lines
        if line.left <= piece.center <= line.right
        and 0 < (line.top + line.bottom) / 2 - middle < LINE_BELOW
    ]
    if not below:
        return None
    closest = min(below, key=lambda line: line.top)
    above = [each for each in row.pieces if closest.left <= each.center <= closest.right]
    return closest if len(above) == 1 else None


def covered(row: Row, columns: list[list[float]], lines: list[Piece]) -> list[Piece | None]:
    """Choose the heading of each column in one heading row."""
    chosen: list[Piece | None] = [None] * len(columns)
    middles = [sum(column) / 2 for column in columns]
    wide = []
    for piece in row.pieces:
        line = underline(piece, row, lines)
        if line:
            touched = [i for i, x in enumerate(middles) if line.left <= x <= line.right]
        else:
            touched = [i for i, column in enumerate(columns) if shared(piece, *column) >= TOUCHED]
            if len(touched) != 1:
                wide.append(piece)
        for i in touched:
            chosen[i] = piece
    for i, middle in enumerate(middles):
        # Without a drawn line, a wide heading also covers the columns closest to it.
        if chosen[i] is None and wide:
            nearest = min(row.pieces, key=lambda piece: abs(piece.center - middle))
            chosen[i] = nearest if nearest in wide else None
    return chosen


def whole_lines(lines: list[Piece]) -> list[Piece]:
    """Join lines that a file draws in touching parts."""
    found: list[Piece] = []
    for line in sorted(lines, key=lambda each: (round(each.top / TOUCHING), each.left)):
        last = found[-1] if found else None
        if last and abs(last.top - line.top) <= TOUCHING and line.left - last.right <= TOUCHING:
            found[-1] = last._replace(right=max(last.right, line.right))
        else:
            found.append(line)
    return found


def areas_of(
    places: list[list[float]], lines: list[Piece], edge: float, top: float, bottom: float
) -> list[list[float]]:
    """Widen each column to the lines drawn for it alone. Amounts often fill only a part."""
    areas = [list(place) for place in places]
    for line in lines:
        if not top <= line.top <= bottom or line.left < edge:
            continue
        own = [i for i, place in enumerate(places) if line.left <= sum(place) / 2 <= line.right]
        if len(own) == 1:
            area = areas[own[0]]
            area[:] = [min(area[0], line.left), max(area[1], line.right)]
    return areas


def share_groups(chosen: list[list[Piece | None]]) -> None:
    """Let a single heading below a group heading cover the whole group.

    "September 30," below "Three Months Ended" belongs to all years below it, even if it is
    not centered. The rows go from top to bottom. The last one names single columns.
    """
    for upper, lower in pairwise(chosen[:-1]):
        for group in {piece for piece in upper if piece}:
            columns = [i for i, piece in enumerate(upper) if piece == group]
            below = {lower[i] for i in columns} - {None}
            if len(columns) > 1 and len(below) == 1:
                for i in columns:
                    lower[i] = next(iter(below))


def headings_of(
    rows: list[Row], first: int, columns: list[list[float]], edge: float, lines: list[Piece]
) -> list[str]:
    """Read the heading rows directly above a table, from bottom to top.

    Titles and sentences start left of the edge.
    """
    found: list[list[Piece | None]] = []
    extents = [list(column) for column in columns]
    previous = min(piece.top for piece in rows[first].pieces)
    for row in reversed(rows[:first]):
        above = Row([piece for piece in row.pieces if piece.right > columns[0][0]])
        if (
            any(not piece.heading for piece in above.pieces)
            or previous - max(piece.bottom for piece in row.pieces) > HEADING_GAP
            or any(_ADDRESS.search(piece.text) for piece in row.pieces)
            or any(piece.left < edge for piece in above.pieces)
            or (found and not above.pieces)
        ):
            break
        previous = min(piece.top for piece in row.pieces)
        if not above.pieces:
            continue
        chosen = covered(above, extents, lines)
        found.insert(0, chosen)
        for i, piece in enumerate(chosen):
            if piece and chosen.count(piece) == 1:
                extents[i] = [min(extents[i][0], piece.left), max(extents[i][1], piece.right)]
    share_groups(found)
    return [" ".join(piece.text for row in found if (piece := row[i])) for i in range(len(columns))]


def wraps(upper: Piece, lower: Piece, limit: float) -> bool:
    """Decide whether a label line continues on the next line."""
    if upper.text.rstrip().endswith(":"):
        return False
    if lower.text[0].islower():
        return True
    # The next word stands alone only if it had no room in the line above.
    word = lower.text.split()[0]
    size = (lower.right - lower.left) * len(word) / len(lower.text)
    aligned = abs(upper.left - lower.left) < SAME_LEFT
    return aligned and upper.right + size > limit + NO_ROOM


def label_of(rows: list[Row], number: int, start: float, limit: float) -> str | None:
    """Collect all lines of a label. Return None if a part may be missing."""

    def line(i: int) -> Piece | None:
        """Return a label line without amounts."""
        if not 0 <= i < len(rows) or rows[i].amounts or len(rows[i].pieces) != 1:
            return None
        piece = rows[i].pieces[0]
        return piece if piece.left < start and piece.right <= limit + WORD_GAP else None

    own = [piece for piece in rows[number].pieces if piece.right <= start]
    if len(own) != 1:
        return None
    parts = own[:]
    i = number - 1
    while (upper := line(i)) and wraps(upper, parts[0], limit):
        parts.insert(0, upper)
        i -= 1
    i = number + 1
    while (lower := line(i)) and lower.text[0].islower():
        parts.append(lower)
        i += 1
    if parts[0].text[0].islower():
        return None
    return " ".join(part.text for part in parts)


def read_tables(
    words: list[list[Any]], lines: list[list[float]], aspect: float, *, joined: bool = False
) -> tuple[list[Link], int]:
    """Link every amount of the page. Count amounts without a safe label.

    An amount without any heading on the page has an empty column. Set joined for OCR,
    which already returns pieces instead of words.
    """
    if not words:
        return [], 0
    height = median([word[4] - word[2] for word in words])
    units = [Piece(*word) for word in scaled(words, aspect, height)]
    drawn = whole_lines([Piece("", *line) for line in scaled(lines, aspect, height)])
    rows = []
    for group in rows_of([list(unit) for unit in units]):
        found = sorted((Piece(*each) for each in group), key=lambda piece: piece.left)
        kept = [part for p in found for part in separate(p)] if joined else pieces_of(found)
        if kept:
            rows.append(Row(kept))
    links: list[Link] = []
    unclear = 0
    for first, last in tables_of(rows):
        table = [row for row in rows[first : last + 1] if is_data(row)]
        columns = columns_of(table)
        labels = [row.pieces[0] for row in table if not row.pieces[0].amount]
        places = [extent(column) for column in columns]
        start = places[0][0]
        limit = max(
            (
                piece.right
                for row in rows[first : last + 1]
                for piece in row.pieces[:1]
                if not piece.amount and piece.right <= start
            ),
            default=start,
        )
        edge = min(max((piece.right for piece in labels), default=start), start)
        top = rows[first].pieces[0].top - HEADING_GAP
        areas = areas_of(places, drawn, edge, top, rows[last].pieces[0].bottom + 1)
        if areas[0][0] < start:
            edge = max(edge, areas[0][0] - OUTSIDE)
        headings = headings_of(rows, first, areas, edge, drawn)
        for number in range(first, last + 1):
            if not is_data(rows[number]):
                continue
            label = label_of(rows, number, start, limit)
            for piece in rows[number].amounts:
                amount = value(piece.text)
                column = next(i for i, each in enumerate(columns) if piece in each)
                if label is None or amount is None or not re.search(r"[^\W\d_]", label):
                    unclear += 1
                else:
                    links.append(Link(amount, label, headings[column]))
    return links, unclear
