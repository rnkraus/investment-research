"""Check how Docling reads the text tables whose content is already known.

Docling runs in the test image of eval/docling, isolated and without network access. The
run needs no app and no paid model. The console shows counts only. Details stay in the
ignored local-docs folder.
"""

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from scripts import compare_pdf_parsers
from scripts import pdf_text_table_trial as text_trial
from scripts.pdf_ocr_trial import LOCAL, numbers
from scripts.pdf_table_trial import Link, Placed, links

IMAGE = "docling-local:2.159.1"
MODELS = "/opt/app-root/src/.cache/docling/models"
PROBE = Path(__file__).with_name("pdf_docling_probe.py")
EXAMPLE = Path(__file__).resolve().parents[2] / "fixtures" / "p3_1b" / "quarterly.pdf"
# The probe stops itself earlier, because a killed client would leave the container running.
TIMEOUT = 600
MAX_OUTPUT = 64 * 1024**2


def name_of(page: dict[str, Any]) -> str:
    return f"{page['file']} page {page['page']}"


def save(path: Path, content: Any) -> None:
    """Replace the file in one step, so that a stopped run keeps the answers before."""
    draft = path.with_suffix(".part")
    draft.unlink(missing_ok=True)
    draft.touch(0o600)
    draft.write_text(json.dumps(content, ensure_ascii=False))
    draft.replace(path)


def contained(image: str, data: bytes, first: int, last: int) -> dict[str, Any]:
    """Convert pages in a new container that has neither network nor credentials."""
    command = [
        "docker",
        "run",
        "--rm",
        "-i",
        "--init",
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=1001:0",
        "--log-driver=none",
        # Docling loads two neural models, so the limits of the PDF parser do not fit.
        "--cpus=4",
        "--memory=8g",
        "--memory-swap=8g",
        "--pids-limit=256",
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=256m",
        "--env=HOME=/tmp",
        "--env=HF_HUB_OFFLINE=1",
        f"--mount=type=bind,source={PROBE.resolve()},target=/probe.py,readonly",
        "--entrypoint=/opt/app-root/bin/python",
        image,
        "-I",
        "-B",
        "/probe.py",
        MODELS,
    ]
    completed = subprocess.run(
        command,
        input=json.dumps({"first": first, "last": last}).encode() + b"\n" + data,
        capture_output=True,
        timeout=TIMEOUT,
        check=True,
    )
    if len(completed.stdout) > MAX_OUTPUT:
        raise ValueError("oversized Docling output")
    return dict(json.loads(completed.stdout))


def self_check(image: str) -> None:
    """Convert a synthetic page first. Only here may the console show the tool's messages."""
    try:
        answer = contained(image, EXAMPLE.read_bytes(), 1, 1)
    except subprocess.CalledProcessError as error:
        print(error.stderr.decode(errors="replace")[-3_000:], file=sys.stderr)
        raise
    if not answer["document"]["texts"] or not answer["html"]["1"]:
        raise ValueError("the synthetic page has no text")


def convert(image: str, page: dict[str, Any]) -> dict[str, Any]:
    """Convert the page and those before it, where a continued table has its heading."""
    first = max(1, page["page"] - text_trial.EARLIER_PAGES)
    data = (text_trial.ORIGINALS / page["file"]).read_bytes()
    return contained(image, data, first, page["page"])


def collect(
    image: str, store: Path, pages: list[dict[str, Any]]
) -> tuple[dict[str, Any], list[str]]:
    """Keep each answer at once. Another start only converts the pages without one."""
    answers = json.loads(store.read_bytes()) if store.exists() else {}
    failed = []
    missing = [page for page in pages if name_of(page) not in answers]
    for number, page in enumerate(missing, 1):
        name = name_of(page)
        try:
            answers[name] = convert(image, page)
        except (subprocess.SubprocessError, ValueError) as error:
            code = getattr(error, "returncode", "")
            failed.append(f"{name}: {type(error).__name__} {code}".strip())
        else:
            save(store, answers)
        print(f"{store.stem}: {number} of {len(missing)}", file=sys.stderr)
    return answers, failed


def tables_on(document: dict[str, Any], number: int) -> list[list[dict[str, Any]]]:
    return [
        table["data"]["table_cells"]
        for table in document["tables"]
        if any(place["page_no"] == number for place in table["prov"])
    ]


def placed(cell: dict[str, Any]) -> Placed:
    """Docling excludes the last row and column of a cell, the shared grid includes them."""
    return Placed(
        cell["text"],
        cell["start_row_offset_idx"],
        cell["end_row_offset_idx"] - 1,
        cell["start_col_offset_idx"],
        cell["end_col_offset_idx"] - 1,
    )


def with_own_headings(cells: list[dict[str, Any]]) -> list[Placed]:
    """Take only the rows as headings that Docling marked as such."""
    marked = {
        row
        for cell in cells
        if cell["column_header"]
        for row in range(cell["start_row_offset_idx"], cell["end_row_offset_idx"])
    }
    grid = [placed(cell) for cell in cells]
    body = text_trial.with_label_column([cell for cell in grid if cell.first_row not in marked])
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
        if cell.first_row in marked and cell.last_column > 0
    ]
    return headings + [cell for cell in body if cell.first_row in labeled]


def read_own_headings(tables: list[list[dict[str, Any]]]) -> tuple[list[Link], int]:
    found: list[Link] = []
    unclear = 0
    for cells in tables:
        linked, incomplete = links(with_own_headings(cells), strict=False)
        found += linked
        unclear += incomplete
    return found, unclear


def evaluate(pages: list[dict[str, Any]], answers: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Score the same cells twice: with Docling's headings and as for the other tools."""
    result: dict[str, dict[str, Any]] = {"own headings": {}, "shared reading": {}}
    for page in pages:
        name = name_of(page)
        if name not in answers:
            continue
        answer = answers[name]
        tables = tables_on(answer["document"], page["page"])
        in_cells = numbers([cell["text"] for cells in tables for cell in cells])
        known = Counter(each.value for each in text_trial.expected(page["tables"]) if each.row)
        extra = {"in_cells": (known & in_cells).total(), "seconds": answer["seconds"]["convert"]}
        found = {
            "own headings": read_own_headings(tables),
            "shared reading": text_trial.read_grids(
                [[placed(cell) for cell in cells] for cells in tables]
            ),
        }
        for method, (linked, unclear) in found.items():
            result[method][name] = text_trial.score(page["tables"], linked, unclear) | extra
    return result


def summary(result: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Count without repeating document content."""
    shown = {}
    for method, pages in result.items():
        counts = (*text_trial.COUNTS, "in_cells")
        shown[method] = {name: sum(row[name] for row in pages.values()) for name in counts}
    return shown


def main() -> None:
    try:
        image = compare_pdf_parsers.image_id(IMAGE)
    except subprocess.CalledProcessError:
        sys.exit(f"Image {IMAGE} not found. Is Docker running? See eval/visual-evidence.md.")
    self_check(image)
    shown: dict[str, Any] = {}
    failed: list[str] = []
    used: list[dict[str, Any]] = []
    for sample, reference in text_trial.FILES.items():
        pages = json.loads((LOCAL / reference).read_bytes())["pages"]
        answers, errors = collect(image, LOCAL / f"pdf-docling-{sample}.json", pages)
        result = evaluate(pages, answers)
        save(LOCAL / f"pdf-docling-result-{sample}.json", result)
        shown[sample] = {"pages": len(pages)} | summary(result)
        failed += errors
        used += answers.values()
    cost = {
        "seconds": round(sum(sum(each["seconds"].values()) for each in used)),
        "slowest": max((each["seconds"]["convert"] for each in used), default=None),
        "peak_mib": max((each["peak_mib"] for each in used), default=None),
    }
    # Answers of an earlier image would mix versions, so list every combination.
    versions = sorted({json.dumps(each["versions"], sort_keys=True) for each in used})
    shown |= cost | {"versions": [json.loads(each) for each in versions], "failed": failed}
    print(json.dumps(shown, indent=1))
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f"Docling comparison stopped ({type(error).__name__}).")
