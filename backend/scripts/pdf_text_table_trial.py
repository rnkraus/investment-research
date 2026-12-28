"""Compare how three methods link the numbers of text tables to row and column.

Every method gets the same PDFium words. The run reads local originals in an isolated test
container. It needs no app, network or model. The console shows counts only. Details stay
in the ignored local-docs folder.
"""

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any, NamedTuple

from scripts import compare_pdf_parsers as trial
from scripts.pdf_ocr_trial import LOCAL, numbers
from scripts.pdf_table_rule import read_tables
from scripts.pdf_table_trial import Link, Placed, closest, key, links, place, value

IMAGE = "investment-research-pdf-comparison:b2-cells"
ORIGINALS = LOCAL / "company documents"
FILES = {"dev": "pdf-text-table-reference-dev.json", "test": "pdf-text-table-reference.json"}
# Native text has no recognition errors, but fonts may lose single letters.
MIN_LIKENESS = 0.95
COUNTS = ("values", "correct", "misplaced", "unexpected", "no_heading", "unclear", "row_correct")


class Expected(NamedTuple):
    value: str
    row: str
    # Several headings can be right, for example "Change" with or without the period.
    columns: frozenset[str]


def expected(tables: list[dict[str, Any]]) -> list[Expected]:
    found = []
    for table in tables:
        columns = [[each] if isinstance(each, str) else each for each in table["columns"]]
        for label, *values in table["rows"]:
            for text, names in zip(values, columns, strict=True):
                if text:
                    allowed = frozenset(key(name) for name in names)
                    found.append(Expected(next(iter(numbers([text]))), key(label), allowed))
    return found


def with_label_column(grid: list[Placed]) -> list[Placed]:
    """Join everything left of the numbers, where tools often split labels.

    Without this step, the comparison would reject rows that a tool found correctly. One
    grid may hold several tables, so a row without numbers follows the next row with some.
    """
    rows: dict[int, list[Placed]] = {}
    for cell in sorted(grid, key=lambda each: (each.first_row, each.first_column)):
        if re.search(r"\w", cell.text):
            rows.setdefault(cell.first_row, []).append(cell)
    result = []
    first = 1
    for cells in reversed(rows.values()):
        amounts = [i for i, cell in enumerate(cells) if value(cell.text)]
        if amounts and amounts[0] > 0:
            # A heading may start above the currency sign, in a column before the number.
            first = cells[amounts[0] - 1].last_column + 1
        labels = [cell for cell in cells if cell.first_column < first]
        if labels:
            text = " ".join(cell.text for cell in labels)
            last_row = max(cell.last_row for cell in labels)
            result.append(Placed(text, labels[0].first_row, last_row, 0, 0))
        result += [cell for cell in cells if cell.first_column >= first]
    return sorted(result, key=lambda each: (each.first_row, each.first_column))


def read_grids(grids: list[list[Placed]]) -> tuple[list[Link], int]:
    """Read tool cells. Keep numbers of tables without any heading row."""
    found: list[Link] = []
    unclear = 0
    for grid in grids:
        linked, incomplete = links(with_label_column(grid), strict=False)
        found += linked
        unclear += incomplete
    return found, unclear


def score(tables: list[dict[str, Any]], found: list[Link], unclear: int) -> dict[str, Any]:
    """Compare links with the reference. A row without a label must not be linked at all."""
    truth = expected(tables)
    named = [each for each in truth if each.row]
    rows = {each.row for each in named}
    columns = {name for each in named for name in each.columns if name}
    actual = [
        Link(
            each.value,
            closest(each.row, rows, MIN_LIKENESS),
            closest(each.column, columns, MIN_LIKENESS) if each.column else "",
        )
        for each in found
    ]
    left = named[:]
    wrong = []
    for link in actual:
        match = next(
            (each for each in left if each[:2] == link[:2] and link.column in each.columns), None
        )
        if match:
            left.remove(match)
        else:
            wrong.append(link)
    missing = left[:]
    # Without a heading, the application would withhold the number.
    bare = [
        link
        for link in wrong
        if not link.column and any(each[:2] == link[:2] and "" not in each.columns for each in left)
    ]
    rest = Counter(each.value for each in left) + Counter(
        each.value for each in truth if not each.row
    )
    misplaced, unexpected = [], []
    for link in wrong:
        if link in bare:
            continue
        if rest[link.value]:
            rest[link.value] -= 1
            misplaced.append(link)
        else:
            unexpected.append(link)
    by_row = Counter(each[:2] for each in named) & Counter(link[:2] for link in actual)
    return {
        "values": len(named),
        "correct": len(named) - len(missing),
        "misplaced": len(misplaced),
        "unexpected": len(unexpected),
        "no_heading": len(bare),
        "unclear": unclear,
        "row_correct": by_row.total(),
        "misplaced_links": misplaced,
        "unexpected_links": unexpected,
        "missing": [[each.value, each.row, sorted(each.columns)] for each in missing],
    }


def evaluate(
    pages: list[dict[str, Any]], answers: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for page, answer in zip(pages, answers, strict=True):
        found = {"position": read_tables(answer["words"], answer["lines"], answer["aspect"])}
        for method, tables in answer["tables"].items():
            found[method] = read_grids(place(tables, answer["words"]))
        for method, (linked, unclear) in found.items():
            row = score(page["tables"], linked, unclear)
            name = f"{page['file']} page {page['page']}"
            result.setdefault(method, {})[name] = row | {"seconds": answer["seconds"][method]}
    return result


def summary(result: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Count without repeating document content."""
    shown = {}
    for method, pages in result.items():
        total = {name: sum(row[name] for row in pages.values()) for name in COUNTS}
        slowest = max(row["seconds"] for row in pages.values())
        each = {name: [row[count] for count in COUNTS[1:]] for name, row in pages.items()}
        shown[method] = total | {"pages": len(pages), "seconds": slowest, "per_page": each}
    return shown


def collect(pages: list[dict[str, Any]], store: Path) -> list[dict[str, Any]]:
    """Read each page once in its own container and keep the answers for later scoring."""
    image = trial.image_id(IMAGE)
    answers = []
    for page in pages:
        data = (ORIGINALS / page["file"]).read_bytes()
        body = json.dumps({"page": page["page"]}).encode() + b"\n" + data
        answers.append(json.loads(trial.isolated(image, body, "cells")))
    with store.open("x") as file:
        json.dump(answers, file, ensure_ascii=False)
    store.chmod(0o600)
    return answers


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample", choices=FILES)
    sample = parser.parse_args().sample
    pages = json.loads((LOCAL / FILES[sample]).read_bytes())["pages"]
    store = LOCAL / f"pdf-text-table-pages-{sample}.json"
    answers = json.loads(store.read_bytes()) if store.exists() else collect(pages, store)
    result = evaluate(pages, answers)
    details = LOCAL / f"pdf-text-table-result-{sample}.json"
    details.write_text(json.dumps(result, ensure_ascii=False, indent=1))
    details.chmod(0o600)
    failed = [
        f"{page['file']}: {method} {error}"
        for page, answer in zip(pages, answers, strict=True)
        for method, error in answer["failed"].items()
    ]
    memory = max(answer["peak_mib"] for answer in answers)
    print(json.dumps(summary(result) | {"failed": failed, "peak_mib": memory}, indent=1))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f"Text table comparison stopped ({type(error).__name__}). No retry.")
