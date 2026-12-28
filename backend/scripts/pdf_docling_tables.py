"""Read the numbers of Docling's tables with label and heading, and mark the doubtful ones.

Docling reports a heading row even where a table continues from the page before. This module
undoes that and takes the heading from the earlier part. It never repairs a number or a
heading. Whatever fails a check keeps its text and gets a reason, so that the caller can
withhold it or have the page read in another way.
"""

import re
from collections import Counter
from collections.abc import Sequence
from statistics import median
from typing import Any, NamedTuple

from investment_research.modules.processing.table_positions import Link, numbers, value
from scripts.pdf_table_trial import Placed, key, links
from scripts.pdf_text_table_trial import with_label_column

# Share of the page width.
SAME_COLUMN = 0.03
SEVERAL = "several numbers in one cell"

_MONTH = "(?:january|february|march|april|may|june|july|august|september|october|november|december)"
_DATE = rf"{_MONTH} \d{{1,2}}, (?:19|20)\d\d"
_SPAN = (
    r"(?:(?:one|two|three|six|nine|twelve) (?:fiscal )?(?:months?|quarters?)"
    r"|\d\d? weeks|(?:fiscal )?(?:quarter|year)) ended"
)
_CHANGE = r"(?:% ?)?(?:organic )?(?:change|\u03b4|qoq|yoy|q/q|y/y)(?: ?%)?(?: (?:qoq|yoy|q/q|y/y))?"
_PERIODS = re.compile(
    rf"(?:(?:as of|at|year to date|{_SPAN}|(?:1st|2nd|3rd|4th) qtr\.) )?{_DATE}"
    r"|q[1-4] ?(?:'\d\d|(?:19|20)\d\d)|'\d\d q[1-4]|(?:fy ?)?(?:19|20)\d\d|fy ?'?\d\d"
    rf"|(?:{_SPAN} {_MONTH} \d{{1,2}},? )?{_CHANGE}|vs\. q[1-4] ?(?:'\d\d|(?:19|20)\d\d)"
)
_YEAR = re.compile(r"(?:19|20)\d\d")
# Both signs stand for letters that the font of the file does not name.
_UNREADABLE = re.compile("[\ufffd\ufffe]")
_NOTE = re.compile(r"\s*\((?:\d|unaudited)\)", re.IGNORECASE)


class Reading(NamedTuple):
    """One number with its place. Without a problem, every check passed."""

    link: Link
    problem: str


class _Part(NamedTuple):
    """Columns of a table, as far as its continuation on the next page needs them."""

    page: int
    edges: list[float]
    headings: list[str]


def tables_on(document: dict[str, Any], page: int) -> list[dict[str, Any]]:
    found = [
        table
        for table in document["tables"]
        if any(place["page_no"] == page for place in table["prov"])
    ]
    return sorted(found, key=lambda each: _box(document, page, each)[1])


def placed(cell: dict[str, Any]) -> Placed:
    """Docling excludes the last row and column of a cell, the shared grid includes them."""
    return Placed(
        cell["text"],
        cell["start_row_offset_idx"],
        cell["end_row_offset_idx"] - 1,
        cell["start_col_offset_idx"],
        cell["end_col_offset_idx"] - 1,
    )


def marked_rows(cells: Sequence[dict[str, Any]]) -> set[int]:
    """Return the rows that Docling marked as headings."""
    return {
        row
        for cell in cells
        if cell["column_header"]
        for row in range(cell["start_row_offset_idx"], cell["end_row_offset_idx"])
    }


def heading_rows(cells: Sequence[dict[str, Any]]) -> set[int]:
    """Leave out marked rows that are data, which have a label and an amount."""
    labeled, amounts = set(), set()
    for text, first_row, _, first_column, _ in map(placed, cells):
        if first_column == 0 and re.search(r"[^\W\d_]", text):
            labeled.add(first_row)
        elif first_column > 0 and value(text) and not _YEAR.fullmatch(text.strip()):
            amounts.add(first_row)
    return marked_rows(cells) - (labeled & amounts)


def split_grid(
    cells: Sequence[dict[str, Any]], rows: set[int]
) -> tuple[list[Placed], list[Placed]]:
    """Separate headings and labeled rows. Leave out rows without a label."""
    grid = [placed(cell) for cell in cells]
    body = with_label_column([cell for cell in grid if cell.first_row not in rows])
    labeled = {
        row
        for cell in body
        if cell.first_column == 0
        for row in range(cell.first_row, cell.last_row + 1)
    }
    # Text in the first column would turn a heading row into a row with a label.
    headings = [
        cell._replace(first_column=max(1, cell.first_column))
        for cell in grid
        if cell.first_row in rows and cell.last_column > 0
    ]
    return headings, [cell for cell in body if cell.first_row in labeled]


def without_note(heading: str) -> str:
    """Leave out "(unaudited)" and footnote numbers, which do not name the period."""
    return _NOTE.sub("", heading).strip()


def is_period(heading: str) -> bool:
    """Accept only complete forms, such as a date, a quarter or a span with its end."""
    text = without_note(heading).lower().replace("\u2206", "\u03b4").replace("\u2019", "'")
    return bool(_PERIODS.fullmatch(" ".join(text.split())))


def _box(document: dict[str, Any], page: int, table: dict[str, Any]) -> list[float]:
    """Return left, top, right and bottom as shares of the page."""
    size = document["pages"][str(page)]["size"]
    box = next(place["bbox"] for place in table["prov"] if place["page_no"] == page)
    top, bottom = box["t"], box["b"]
    if box["coord_origin"] == "BOTTOMLEFT":
        top, bottom = size["height"] - top, size["height"] - bottom
    return [
        box["l"] / size["width"],
        top / size["height"],
        box["r"] / size["width"],
        bottom / size["height"],
    ]


def _has_letter(text: str) -> bool:
    return bool(re.search(r"[a-z]", key(text)))


def _digits(text: str) -> list[str]:
    return re.findall(r"\d+(?:[.,]\d+)*", text)


def _start(cell: dict[str, Any]) -> tuple[int, int]:
    return cell["start_row_offset_idx"], cell["start_col_offset_idx"]


def _place(cell: Placed) -> tuple[int, int]:
    return cell.first_row, cell.first_column


def _crowded(text: str) -> bool:
    """Find a cell with the numbers of several columns and nothing else."""
    return len(_digits(text)) > 1 and not re.search(r"[^\W\d_]", text)


def _covers(cell: dict[str, Any], number: Placed, axis: str) -> bool:
    start = number.first_row if axis == "row" else number.first_column
    return bool(cell[f"start_{axis}_offset_idx"] <= start < cell[f"end_{axis}_offset_idx"])


def _nearer_elsewhere(
    number: Placed, box: dict[str, Any], cells: Sequence[dict[str, Any]], axis: str
) -> bool:
    """Check whether a cell of another row or column is closer on the page than the own one."""
    start, end = ("t", "b") if axis == "row" else ("l", "r")
    middle = (box[start] + box[end]) / 2
    own: list[float] = []
    other: list[float] = []
    for cell in cells:
        if place := cell.get("bbox"):
            low, high = sorted((place[start], place[end]))
            distance = max(low - middle, middle - high, 0)
            (own if _covers(cell, number, axis) else other).append(distance)
    return bool(own and other) and min(other) < min(own)


def _place_problem(
    cells: Sequence[dict[str, Any]], rows: set[int], ends: dict[int, float], number: Placed
) -> str:
    """Compare the row and the column of a number with its position on the page."""
    boxes = {_start(cell): cell["bbox"] for cell in cells if cell.get("bbox")}
    box = boxes.get(_place(number))
    if not box:
        return "place on the page is unknown"
    labels = [
        cell
        for cell in cells
        if cell["start_col_offset_idx"] < number.first_column
        and cell["start_row_offset_idx"] not in rows
        and _has_letter(cell["text"])
    ]
    if _nearer_elsewhere(number, box, labels, "row"):
        return "label at another height"
    others = [cell for cell in cells if _start(cell) != _place(number)]
    if _nearer_elsewhere(number, box, others, "row"):
        return "numbers of the row at another height"
    if min(ends, key=lambda each: abs(ends[each] - box["r"])) != number.first_column:
        return "closer to another column"
    for row in rows:
        headings = [
            cell
            for cell in cells
            if cell["start_row_offset_idx"] == row
            and cell["start_col_offset_idx"] > 0
            and re.search(r"\w", cell["text"])
        ]
        if _nearer_elsewhere(number, box, headings, "col"):
            return "heading above another column"
    return ""


def _table_problem(
    cells: Sequence[dict[str, Any]], box: list[float], words: Sequence[Sequence[Any]]
) -> str:
    """Compare the numbers of the whole table with the text layer of the page."""
    texts = [cell["text"] for cell in cells]
    rows = heading_rows(cells)
    if any(_crowded(cell["text"]) for cell in cells if cell["start_row_offset_idx"] not in rows):
        return SEVERAL
    left, top, right, bottom = box
    inside = Counter(
        number
        for word, x0, y0, x1, y1 in words
        if left <= (x0 + x1) / 2 <= right and top <= (y0 + y1) / 2 <= bottom
        for number in _digits(word)
    )
    if inside - Counter(number for text in texts for number in _digits(text)):
        return "number of the page is missing"
    return ""


def _read_table(
    document: dict[str, Any],
    page: int,
    table: dict[str, Any],
    words: Sequence[Sequence[Any]],
    before: _Part | None,
) -> tuple[list[Reading], _Part]:
    cells = table["data"]["table_cells"]
    width = document["pages"][str(page)]["size"]["width"]
    rows = heading_rows(cells)
    headings, body = split_grid(cells, rows)
    labels = [cell for cell in body if cell.first_column == 0]
    amounts = [cell for cell in body if cell.first_column > 0 and value(cell.text)]
    columns = sorted({cell.first_column for cell in amounts})
    right = {_start(cell): cell["bbox"]["r"] for cell in cells if cell.get("bbox")}
    ends = {
        column: median([right.get(_place(c), 0.0) for c in amounts if c.first_column == column])
        for column in columns
    }
    edges = [end / width for end in ends.values()]
    if (
        not headings
        and before
        and len(before.edges) == len(edges)
        and all(abs(a - b) <= SAME_COLUMN for a, b in zip(before.edges, edges, strict=True))
    ):
        pairs = zip(before.headings, columns, strict=True)
        headings = [Placed(text, -1, -1, column, column) for text, column in pairs if text]
    known = {key(str(word[0])) for word in words}
    # A raised footnote number belongs to the word before it in the text layer.
    known |= {re.sub(r"\d{1,2}$", "", word) for word in known}
    whole = _table_problem(cells, _box(document, page, table), words)
    found: list[tuple[int, Link, str]] = []
    for cell in amounts:
        linked, _ = links([*headings, *labels, cell], strict=False)
        if not linked:
            number = value(cell.text) or ""
            found.append((cell.first_column, Link(number, "", ""), "no clear label"))
            continue
        link = linked[0]._replace(column=without_note(linked[0].column))
        problem = whole
        if not link.column:
            problem = "no heading"
        elif not is_period(link.column):
            problem = "unknown form of heading"
        elif _UNREADABLE.search(link.row + link.column):
            problem = "unreadable letter"
        elif any(key(part) not in known for part in link.row.split() if _has_letter(part)):
            problem = "label is not in the text of the page"
        elif place := _place_problem(cells, rows, ends, cell):
            problem = place
        found.append((cell.first_column, link, problem))
    # No number may disappear without a trace, also if it has no label or place.
    used = {_place(cell) for cell in amounts}
    lost = [
        value(cell.text) or ""
        for cell in map(placed, cells)
        if value(cell.text) and not _YEAR.fullmatch(cell.text.strip()) and _place(cell) not in used
    ]
    # The last number of a column belongs to the part that continues on the next page.
    last = {column: link.column for column, link, _ in found}
    names = [last[column] for column in columns]
    twice = {name for name, count in Counter(names).items() if name and count > 1}
    readings = [
        Reading(link, problem or "same heading twice" * (link.column in twice))
        for _, link, problem in found
    ]
    readings += [Reading(Link(number, "", ""), "no clear label") for number in lost]
    readings += [
        Reading(Link(number, "", ""), SEVERAL)
        for cell in cells
        if whole == SEVERAL and _crowded(cell["text"])
        for number in numbers([cell["text"]]).elements()
    ]
    return readings, _Part(page, edges, names)


def read_page(
    document: dict[str, Any], page: int, words: dict[int, list[list[Any]]]
) -> list[Reading]:
    """Read the numbers of one page. Earlier pages of the document supply its headings.

    The words come from the text layer that PDFium reads, with their place on the page.
    """
    before: _Part | None = None
    readings: list[Reading] = []
    for number in sorted(int(each) for each in document["pages"]):
        if number > page:
            break
        if before and before.page < number - 1:
            before = None
        readings = []
        for table in tables_on(document, number):
            found, before = _read_table(document, number, table, words[number], before)
            readings += found
    return readings
