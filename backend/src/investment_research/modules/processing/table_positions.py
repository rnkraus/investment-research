"""Link the numbers of a page to row label and column heading by their positions.

The rule needs words with boxes and, if available, the drawn horizontal lines. It has no
company or document knowledge. A number without a safe label is counted and not linked. It was
measured in eval/visual-evidence.md. The offline checks import this module, so they test the
production code.
"""

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from statistics import median
from typing import Any, NamedTuple

# All distances are multiples of the median text height.
WORD_GAP = 0.6
PERCENT_GAP = 1.5
HEADING_GAP = 4.0
LINE_BELOW = 2.5
SAME_LEFT = 0.3
NO_ROOM = 1.0
# Lines of one label stand close together. A page header does not.
WRAP_GAP = 1.0
# Touching pieces of one drawn line, and lines at the same height.
TOUCHING = 0.03
# A centered heading may start slightly outside its column.
OUTSIDE = 0.5
# Parts of one heading line may leave a gap between columns, but not between groups.
LINE_GAP = 1.0
CENTERED = 0.5
# Page numbers, addresses and dates around a table that continues on the next page.
MAX_MARGIN_ROWS = 2
# Boxes share a column if this part of the narrower one overlaps.
SHARED = 0.5
TOUCHED = 0.3

NUMBER = re.compile(
    r"(?P<open>\()?(?P<minus>(?<!\w)[-\u2010-\u2015\u2212])?[$\u20ac]?"
    r"(?P<digits>\d+(?:[.,]\d+)*)(?:\s?(?P<percent>%))?(?P<close>\))?"
)
_AMOUNT = re.compile(r"[$\u20ac]?\(?[$\u20ac]?[-+\u2212]?[$\u20ac]?\d[\d.,]*\)?%?\)?")
_YEAR = re.compile(r"(?:19|20)\d\d")
# The rest of a date whose month stands on the line above.
_DAY = re.compile(r"\d{1,2},(?:\s*(?:19|20)\d\d)?")
_ADDRESS = re.compile(r"https?://|www\.")

# Text followed by its left, top, right and bottom edge as fractions of the page.
type Boxed = Sequence[Any]


class Link(NamedTuple):
    value: str
    row: str
    column: str


def number_of(match: re.Match[str]) -> str:
    """Keep sign, separators and percent, also after a space. Brackets mean a negative value."""
    negative = match["minus"] or (match["open"] and match["close"])
    return "-" * bool(negative) + match["digits"] + (match["percent"] or "")


def numbers(texts: Iterable[str]) -> Counter[str]:
    return Counter(number_of(match) for text in texts for match in NUMBER.finditer(text))


def value(text: str) -> str | None:
    """Return the number of a cell that holds one number and nothing else."""
    found = list(numbers([text]).elements())
    if len(found) == 1 and not re.search(r"[^\W\d_]", text):
        return found[0]
    return None


def rows_of[T: Boxed](lines: Sequence[T]) -> list[list[T]]:
    """Group lines whose centers lie at about the same height."""
    rows: list[list[T]] = []
    limit = 0.5 * median([line[4] - line[2] for line in lines]) if lines else 0
    for line in sorted(lines, key=lambda each: each[2] + each[4]):
        middle = (line[2] + line[4]) / 2
        if rows and middle - (rows[-1][0][2] + rows[-1][0][4]) / 2 < limit:
            rows[-1].append(line)
        else:
            rows.append([line])
    return rows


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
    def width(self) -> float:
        return self.right - self.left

    @property
    def date_part(self) -> bool:
        text = self.text.strip()
        return bool(_YEAR.fullmatch(text) or _DAY.fullmatch(text))

    @property
    def amount(self) -> bool:
        return value(self.text) is not None and not self.date_part

    @property
    def heading(self) -> bool:
        """Several numbers in one piece are a reading error, not a heading."""
        return self.date_part or bool(re.search(r"[^\W\d_]", self.text))


@dataclass
class Row:
    pieces: list[Piece]

    @property
    def amounts(self) -> list[Piece]:
        return [piece for piece in self.pieces if piece.amount]


def _joins(before: Piece, after: Piece) -> bool:
    """Decide whether the next word of a row continues the piece before it."""
    gap = after.left - before.right
    if after.text == "%" and _AMOUNT.fullmatch(before.text):
        return gap < PERCENT_GAP
    if before.text in "$\u20ac":
        return gap < WORD_GAP and _AMOUNT.fullmatch(after.text) is not None
    # Numbers with a normal space between them are one damaged number, as in "7 274 0". The
    # joined piece is no amount, so its parts are never shown as values.
    return after.text not in "$\u20ac" and gap < WORD_GAP


def pieces_of(words: list[Piece]) -> list[Piece]:
    """Join the words of one row where the gap is a normal space."""
    found: list[Piece] = []
    for word in sorted(words, key=lambda each: each.left):
        if found and _joins(found[-1], word):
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
    return [piece for piece in found if re.search(r"\w", piece.text)]


def scaled(boxes: Iterable[Boxed], aspect: float, height: float) -> list[list[Any]]:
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


def tables_of(rows: list[Row]) -> list[list[int]]:
    """Return the data rows of each table. Text above the columns ends a table."""
    found: list[list[int]] = []
    current: list[int] = []
    for i, row in enumerate(rows):
        if is_data(row) and row.pieces[0] not in row.amounts:
            current.append(i)
        elif current:
            columns = columns_of([rows[j] for j in current])
            if is_data(row):
                # A total may have no label. A page number is in no column of the table.
                if all(
                    any(shared(piece, *extent(column)) >= SHARED for column in columns)
                    for piece in row.amounts
                ):
                    current.append(i)
                continue
            start = extent(columns[0])[0]
            if any(piece.right > start and piece.heading for piece in row.pieces):
                found.append(current)
                current = []
    return [*found, current] if current else found


def underline(piece: Piece, row: Row, lines: list[Piece]) -> Piece | None:
    """Return the line drawn below one heading, but not a line below the whole row.

    A file may draw this line in one part per column. Then the heading is centered above
    several parts that belong to no other heading.
    """
    middle = (piece.top + piece.bottom) / 2
    below = [line for line in lines if 0 < (line.top + line.bottom) / 2 - middle < LINE_BELOW]
    under = [line for line in below if line.left - LINE_GAP < piece.center < line.right + LINE_GAP]
    if not under:
        return None
    top = min(line.top for line in under)
    level = sorted(
        (line for line in below if abs(line.top - top) <= TOUCHING), key=lambda line: line.left
    )
    best = None
    for i in range(len(level)):
        for j in range(i, len(level)):
            parts = level[i : j + 1]
            if any(after.left - before.right > LINE_GAP for before, after in pairwise(parts)):
                break
            left, right = parts[0].left, parts[-1].right
            alone = [each for each in row.pieces if left <= each.center <= right] == [piece]
            centered = abs((left + right) / 2 - piece.center) <= CENTERED
            if alone and (len(parts) == 1 or centered) and (not best or right - left > best.width):
                best = parts[0]._replace(right=right)
    return best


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
    not centered. The rows go from top to bottom. The last one names single columns. If the
    rows below hold words, the heading is only the first line of a wrapped date.
    """
    for number, (upper, lower) in enumerate(pairwise(chosen[:-1])):
        for group in {piece for piece in upper if piece}:
            columns = [i for i, piece in enumerate(upper) if piece == group]
            below = {lower[i] for i in columns} - {None}
            rest = [piece for row in chosen[number + 2 :] for i in columns if (piece := row[i])]
            if len(columns) > 1 and len(below) == 1 and all(piece.date_part for piece in rest):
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
        close = previous - max(piece.bottom for piece in row.pieces) <= WRAP_GAP
        if found and close and any(not (p.heading or p.amount) for p in above.pieces):
            # Something unreadable belongs to the heading. A part of it would mislead.
            return [""] * len(columns)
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
    if upper.text.rstrip().endswith(":") or lower.top - upper.bottom > WRAP_GAP:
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
    while (
        (lower := line(i)) and lower.text[0].islower() and lower.top - parts[-1].bottom <= WRAP_GAP
    ):
        parts.append(lower)
        i += 1
    if parts[0].text[0].islower():
        return None
    return " ".join(part.text for part in parts)


class Tail(NamedTuple):
    """The last table of a page, if it may continue on the next page."""

    # Left and right end of each column as fractions of the page width.
    places: list[list[float]]
    headings: list[str]


class PlacedLink(NamedTuple):
    """A linked number with its edges as fractions of the page."""

    link: Link
    left: float
    top: float
    right: float
    bottom: float


class PageTables(NamedTuple):
    placed: list[PlacedLink]
    unclear: int
    tail: Tail | None

    @property
    def links(self) -> list[Link]:
        return [each.link for each in self.placed]


def margin_rows(rows: list[Row], start: float) -> int:
    """Count rows that are neither a label nor a damaged number of the table."""
    return sum(any(p.right > start and (p.heading or p.amount) for p in row.pieces) for row in rows)


def continued(
    before: Tail | None, rows: list[Row], table: list[int], places: list[list[float]]
) -> list[str] | None:
    """Take the headings of the previous page if the same columns simply go on."""
    if before is None or len(places) > len(before.places):
        return None
    start = extent(columns_of([rows[i] for i in table])[0])[0]
    above = rows[: table[0]]
    lefts = [rows[i].pieces[0].left for i in table if not rows[i].pieces[0].amount]
    # A line that starts right of every label is a title, so a new table begins.
    if margin_rows(above, start) > MAX_MARGIN_ROWS or any(
        row.pieces[0].left > max(lefts) + OUTSIDE and not _ADDRESS.search(row.pieces[-1].text)
        for row in above
    ):
        return None
    headings = []
    last = -1
    for left, right in places:
        same = [
            i
            for i, (old_left, old_right) in enumerate(before.places)
            if min(right, old_right) - max(left, old_left)
            >= SHARED * min(right - left, old_right - old_left)
        ]
        if len(same) != 1 or same[0] <= last:
            return None
        last = same[0]
        headings.append(before.headings[last])
    return headings


def read_page_tables(
    words: Sequence[Boxed],
    lines: Sequence[Sequence[float]],
    aspect: float,
    *,
    joined: bool = False,
    before: Tail | None = None,
) -> PageTables:
    """Link every amount of the page. Count amounts without a safe label.

    An amount without any heading has an empty column. Set joined for OCR, which already
    returns pieces instead of words. Pass the tail of the previous page as before.
    """
    if not words:
        return PageTables([], 0, None)
    height = median([word[4] - word[2] for word in words])
    units = [Piece(*word) for word in scaled(words, aspect, height)]
    drawn = whole_lines([Piece("", *line) for line in scaled(lines, aspect, height)])
    rows = []
    for group in rows_of(units):
        found = sorted(group, key=lambda piece: piece.left)
        if joined:
            # OCR may read a separate "$" as "S".
            kept = [part for p in found if p.text.strip() != "S" for part in separate(p)]
        else:
            kept = pieces_of(found)
        if kept:
            rows.append(Row(kept))
    placed: list[PlacedLink] = []
    unclear = 0
    across_page = height / aspect
    tail = None
    for order, table in enumerate(tables := tables_of(rows)):
        first, last = table[0], table[-1]
        columns = columns_of([rows[i] for i in table])
        labels = [rows[i].pieces[0] for i in table if not rows[i].pieces[0].amount]
        places = [extent(column) for column in columns]
        start = places[0][0]
        # The first label may already begin above the first row with numbers.
        above = first
        while above:
            upper, lower = rows[above - 1].pieces, rows[above].pieces[0]
            if len(upper) > 1 or upper[0].right > start or lower.top - upper[0].bottom > WRAP_GAP:
                break
            above -= 1
        limit = max(
            (
                piece.right
                for row in rows[above : last + 1]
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
        across = [[side * across_page for side in area] for area in areas]
        if order == 0 and not any(headings):
            headings = continued(before, rows, table, across) or headings
        for number in table:
            label = label_of(rows, number, start, limit)
            for piece in rows[number].amounts:
                amount = value(piece.text)
                column = next(i for i, each in enumerate(columns) if piece in each)
                if label is None or amount is None or not re.search(r"[^\W\d_]", label):
                    unclear += 1
                else:
                    placed.append(
                        PlacedLink(
                            Link(amount, label, headings[column]),
                            piece.left * across_page,
                            piece.top * height,
                            piece.right * across_page,
                            piece.bottom * height,
                        )
                    )
        if (
            order == len(tables) - 1
            and all(headings)
            and margin_rows(rows[last + 1 :], start) <= MAX_MARGIN_ROWS
        ):
            tail = Tail(across, headings)
    return PageTables(placed, unclear, tail)


def read_tables(
    words: Sequence[Boxed],
    lines: Sequence[Sequence[float]],
    aspect: float,
    *,
    joined: bool = False,
) -> tuple[list[Link], int]:
    """Read one page without its previous page."""
    result = read_page_tables(words, lines, aspect, joined=joined)
    return result.links, result.unclear
