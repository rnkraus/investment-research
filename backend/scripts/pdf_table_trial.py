"""Compare how table tools link OCR numbers to their row and column.

All methods get the same stored OCR text, so only the table structure differs. The run
reads the reviewed pages from the running app and needs separate approval. Nothing is
indexed. The console shows counts only. Details stay in the ignored local-docs folder.
"""

import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from statistics import median
from typing import Any, NamedTuple
from unicodedata import normalize

from scripts import compare_pdf_parsers as trial
from scripts.pdf_ocr_trial import LOCAL, inside, numbers

IMAGES = {
    "img2table": "investment-research-pdf-comparison:b2-img2table",
    "rapidtable": "investment-research-pdf-comparison:b2-rapidtable",
}
LONGEST_SIDE = 2_000
OCR_FILES = {
    "first": "pdf-ocr-archive.json",
    "second": "pdf-ocr-archive-second.json",
    "third": "pdf-ocr-archive-third.json",
}
# Letters of a label may differ by OCR errors. Digits must match.
MIN_LIKENESS = 0.85


class Placed(NamedTuple):
    """Text in one grid cell. The last row and column are included."""

    text: str
    first_row: int
    last_row: int
    first_column: int
    last_column: int


class Link(NamedTuple):
    value: str
    row: str
    column: str


def key(text: str) -> str:
    """Compare labels without spaces, punctuation and case. A delta names a column."""
    text = normalize("NFKC", text).lower().replace("\u2206", "\u03b4")
    return re.sub(r"[^a-z0-9%\u03b4]", "", text)


def value(text: str) -> str | None:
    """Return the number of a cell that holds one number and nothing else."""
    found = list(numbers([text]).elements())
    if len(found) == 1 and not re.search(r"[^\W\d_]", text):
        return found[0]
    return None


def place(tables: list[list[list[Any]]], lines: list[list[Any]]) -> list[list[Placed]]:
    """Put each OCR line into the smallest cell that holds its center."""
    grids = []
    for cells in tables:
        content: dict[int, list[list[Any]]] = defaultdict(list)
        for line in lines:
            around = [i for i, cell in enumerate(cells) if inside(line, [cell[:4]])]
            if around:
                area = {
                    i: (cells[i][2] - cells[i][0]) * (cells[i][3] - cells[i][1]) for i in around
                }
                content[min(around, key=area.__getitem__)].append(line)
        grids.append(
            [
                Placed(" ".join(line[0] for line in reading_order(found)), *cells[i][4:])
                for i, found in content.items()
            ]
        )
    return grids


def rows_of(lines: list[list[Any]]) -> list[list[list[Any]]]:
    """Group lines whose centers lie at about the same height."""
    rows: list[list[list[Any]]] = []
    limit = 0.5 * median([line[4] - line[2] for line in lines]) if lines else 0
    for line in sorted(lines, key=lambda each: each[2] + each[4]):
        middle = (line[2] + line[4]) / 2
        if rows and middle - (rows[-1][0][2] + rows[-1][0][4]) / 2 < limit:
            rows[-1].append(line)
        else:
            rows.append([line])
    return rows


def reading_order(lines: list[list[Any]]) -> list[list[Any]]:
    return [line for row in rows_of(lines) for line in sorted(row, key=lambda each: each[1])]


def by_position(lines: list[list[Any]]) -> list[list[Placed]]:
    """Baseline without a table tool: same height is a row, close centers a column."""
    lines = [line for line in lines if re.search(r"\w", line[0])]
    found = [line for line in lines if value(line[0])]
    if not found:
        return []
    # A joined "$" of the next column makes boxes overlap, so compare their centers.
    apart = median([line[3] - line[1] for line in found])
    columns: list[list[list[Any]]] = []
    for line in sorted(found, key=lambda each: each[1] + each[3]):
        last = columns[-1][-1] if columns else None
        if last and (line[1] + line[3] - last[1] - last[3]) / 2 < 0.5 * apart:
            columns[-1].append(line)
        else:
            columns.append([line])
    middles = [median([(line[1] + line[3]) / 2 for line in column]) for column in columns]
    edge = min(line[1] for line in columns[0])
    grid = []
    for number, row in enumerate(rows_of(lines)):
        labels = [line for line in row if (line[1] + line[3]) / 2 < edge]
        if labels:
            text = " ".join(line[0] for line in reading_order(labels))
            grid.append(Placed(text, number, number, 0, 0))
        others = [line for line in row if line not in labels]
        if others and not labels:
            # A heading may span columns. Each column takes the closest heading.
            nearest = [
                min(others, key=lambda line: abs((line[1] + line[3]) / 2 - middle))
                for middle in middles
            ]
            grid += [Placed(line[0], number, number, i, i) for i, line in enumerate(nearest, 1)]
            continue
        for line in others:
            middle = (line[1] + line[3]) / 2
            column = min(range(len(middles)), key=lambda i: abs(middles[i] - middle)) + 1
            grid.append(Placed(line[0], number, number, column, column))
    return [grid]


def links(grid: list[Placed], *, strict: bool = True) -> tuple[list[Link], int]:
    """Read row label and column headings of each number. Count numbers without both.

    With strict=False, a number may span grid columns, and a number without any heading
    keeps an empty column, because a continued table has no heading on its page.

    A heading row has text but no label in the first column. Only the closest group of
    heading rows above a number belongs to it.
    """
    cells = [cell for cell in grid if re.search(r"\w", cell.text)]
    labeled = {
        row
        for cell in cells
        if cell.first_column == 0
        for row in range(cell.first_row, cell.last_row + 1)
    }
    filled = {row for cell in cells for row in range(cell.first_row, cell.last_row + 1)}
    found, incomplete = [], 0
    for cell in cells:
        number = value(cell.text)
        if number is None or cell.first_column == 0:
            continue
        if cell.first_row not in labeled:
            # A year below a date is part of a heading, not a value.
            continue
        label = " ".join(
            each.text
            for each in sorted(cells, key=lambda each: each.first_row)
            if each.first_column == 0 and each.first_row <= cell.first_row <= each.last_row
        )
        headings: list[int] = []
        for row in sorted((r for r in filled if r < cell.first_row), reverse=True):
            if row not in labeled:
                headings.append(row)
            elif headings:
                break
        heading = " ".join(
            each.text
            for each in sorted(cells, key=lambda each: (each.first_row, each.first_column))
            if any(each.first_row <= row <= each.last_row for row in headings)
            and each.first_column <= cell.last_column
            and cell.first_column <= each.last_column
        )
        narrow = cell.first_column == cell.last_column or not strict
        plain = cell.first_row == cell.last_row and narrow
        if plain and re.search(r"[^\W\d_]", label) and (heading or not strict):
            found.append(Link(number, label, heading))
        else:
            incomplete += 1
    return found, incomplete


def closest(text: str, known: set[str], least: float = MIN_LIKENESS) -> str:
    """Forgive OCR errors in letters. An unknown label stays as it is and counts as wrong."""
    text = key(text)
    if text in known or not known:
        return text
    likeness = {
        each: SequenceMatcher(None, text, each, autojunk=False).ratio()
        for each in known
        if re.sub(r"\D", "", each) == re.sub(r"\D", "", text)
    }
    best = max(likeness, key=likeness.__getitem__, default=text)
    return best if likeness.get(best, 0) >= least else text


def expected(tables: list[dict[str, Any]]) -> Counter[Link]:
    result: Counter[Link] = Counter()
    for table in tables:
        for label, *values in table["rows"]:
            for text, column in zip(values, table["columns"], strict=True):
                if text:
                    result[Link(next(iter(numbers([text]))), key(label), key(column))] += 1
    return result


def score(tables: list[dict[str, Any]], grids: list[list[Placed]]) -> dict[str, Any]:
    """Separate wrong places from numbers that OCR already read wrongly."""
    truth = expected(tables)
    rows, columns = {link.row for link in truth}, {link.column for link in truth}
    actual: Counter[Link] = Counter()
    incomplete = 0
    for grid in grids:
        found, unclear = links(grid)
        incomplete += unclear
        for link in found:
            place = Link(link.value, closest(link.row, rows), closest(link.column, columns))
            actual[place] += 1
    correct = truth & actual
    left = Counter(link.value for link in (truth - correct).elements())
    wrong = sorted((actual - correct).elements())
    misplaced = []
    for link in wrong:
        if left[link.value]:
            left[link.value] -= 1
            misplaced.append(link)
    return {
        "values": truth.total(),
        "correct": correct.total(),
        "misplaced": len(misplaced),
        "misread": len(wrong) - len(misplaced),
        "incomplete": incomplete,
        "wrong_links": wrong,
        "missing_links": sorted((truth - correct).elements()),
        "grids": grids,
    }


def stored_lines(page: dict[str, Any]) -> tuple[list[list[Any]], list[list[float]]]:
    """Read the text of the earlier OCR run at 2,000 pixels."""
    rows = json.loads((LOCAL / OCR_FILES[page["sample"]]).read_bytes())["rapidocr"]["pages"]
    name = f"PDF {page['pdf']} page {page['page']}"
    row = next(each for each in rows if each["page"] == name)
    return [line for line in row["lines"] if inside(line, row["regions"])], row["regions"]


def find(image: str, tool: str, page: int, regions: list[list[float]], data: bytes) -> Any:
    request = {"tool": tool, "page": page, "regions": regions, "longest_side": LONGEST_SIDE}
    return json.loads(trial.isolated(image, json.dumps(request).encode() + b"\n" + data, "table"))


def compare(
    images: dict[str, str], pages: list[dict[str, Any]], originals: list[bytes]
) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {
        method: {"pages": [], "failed": []} for method in ("position", *images)
    }
    for page, original in zip(pages, originals, strict=True):
        name = {"page": f"PDF {page['pdf']} page {page['page']}"}
        lines, regions = stored_lines(page)
        row = score(page["tables"], by_position(lines))
        result["position"]["pages"].append(name | row)
        for tool, image in images.items():
            try:
                answer = find(image, tool, page["page"], regions, original)
            except subprocess.SubprocessError as error:
                result[tool]["failed"].append(f"{name['page']}: {type(error).__name__}")
                continue
            row = score(page["tables"], place(answer["tables"], lines))
            cost = {"seconds": answer["seconds"], "peak_mib": answer["peak_mib"]}
            result[tool]["pages"].append(name | row | cost | {"tables": answer["tables"]})
    return result


COUNTS = ("values", "correct", "misplaced", "misread", "incomplete")


def summary(result: dict[str, Any]) -> dict[str, Any]:
    """Count without repeating document content."""
    rows = result["pages"]
    total = {name: sum(row[name] for row in rows) for name in COUNTS}
    cost = {
        name: max((row[name] for row in rows if name in row), default=None)
        for name in ("seconds", "peak_mib")
    }
    shown = [{name: row[name] for name in ("page", *COUNTS)} for row in rows]
    return total | cost | {"failed": result["failed"], "pages": shown}


def main() -> None:
    images = {tool: trial.image_id(tag) for tool, tag in IMAGES.items()}
    pages = json.loads((LOCAL / "pdf-table-reference.json").read_bytes())["pages"]
    docs, _, files = trial.inputs()
    pdfs = [doc for doc in docs if doc.blocks[0].document_version_id in files]
    originals = []
    for page in pages:
        doc = pdfs[page["pdf"] - 1]
        originals.append(trial.original(doc, *files[doc.blocks[0].document_version_id]))
    result = compare(images, pages, originals)
    details = LOCAL / "pdf-table-archive.json"
    details.write_text(json.dumps(result, ensure_ascii=False, indent=1))
    details.chmod(0o600)
    print(json.dumps({method: summary(each) for method, each in result.items()}, indent=1))
    if any(each["failed"] for each in result.values()):
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit(f"Table comparison stopped ({type(error).__name__}). No retry.")
