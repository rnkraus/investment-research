"""Check how Docling reads the text tables whose content is already known.

Docling runs in the test image of eval/docling, isolated and without network access. The
run needs no app and no paid model. The console shows counts only. Details stay in the
ignored local-docs folder.
"""

import json
import subprocess
import sys
from collections import Counter
from functools import cache
from pathlib import Path
from typing import Any

from investment_research.modules.processing.table_positions import Link, numbers
from scripts import compare_pdf_parsers
from scripts import pdf_text_table_trial as text_trial
from scripts.pdf_docling_tables import (
    Reading,
    marked_rows,
    placed,
    read_page,
    split_grid,
    tables_on,
    without_note,
)
from scripts.pdf_ocr_trial import LOCAL
from scripts.pdf_table_trial import closest, links

IMAGE = "docling-local:2.159.1"
MODELS = "/opt/app-root/src/.cache/docling/models"
PROBE = Path(__file__).with_name("pdf_docling_probe.py")
EXAMPLE = Path(__file__).resolve().parents[2] / "fixtures" / "p3_1b" / "quarterly.pdf"
# The probe stops itself earlier, because a killed client would leave the container running.
TIMEOUT = 600
MAX_OUTPUT = 64 * 1024**2
CHECKED = (
    "values",
    "unlabeled",
    "safe_right",
    "safe_wrong",
    "doubtful_right",
    "doubtful_wrong",
    "missing",
)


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


@cache
def ready_image() -> str:
    """Find the image and try it once. Stored answers need neither the image nor Docker."""
    try:
        image = compare_pdf_parsers.image_id(IMAGE)
    except subprocess.CalledProcessError:
        sys.exit(f"Image {IMAGE} not found. Is Docker running? See eval/visual-evidence.md.")
    self_check(image)
    return image


def convert(image: str, page: dict[str, Any]) -> dict[str, Any]:
    """Convert the page and those before it, where a continued table has its heading."""
    first = max(1, page["page"] - text_trial.EARLIER_PAGES)
    data = (text_trial.ORIGINALS / page["file"]).read_bytes()
    return contained(image, data, first, page["page"])


def collect(store: Path, pages: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    """Keep each answer at once. Another start only converts the pages without one."""
    answers = json.loads(store.read_bytes()) if store.exists() else {}
    failed = []
    missing = [page for page in pages if name_of(page) not in answers]
    image = ready_image() if missing else ""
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


def read_own_headings(tables: list[list[dict[str, Any]]]) -> tuple[list[Link], int]:
    found: list[Link] = []
    unclear = 0
    for cells in tables:
        headings, body = split_grid(cells, marked_rows(cells))
        linked, incomplete = links(headings + body, strict=False)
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
        tables = [
            table["data"]["table_cells"] for table in tables_on(answer["document"], page["page"])
        ]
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


def words_of(sample: str, pages: list[dict[str, Any]]) -> list[dict[int, Any]]:
    """Return the words of each page and of those before it, as PDFium reads them."""
    found = []
    now, earlier = text_trial.read_sample(sample, pages), text_trial.read_earlier(sample, pages)
    for page, answer, previous in zip(pages, now, earlier, strict=True):
        numbers_before = [each["page"] for each in text_trial.pages_before(page)]
        words = {n: each["words"] for n, each in zip(numbers_before, previous, strict=True)}
        found.append(words | {page["page"]: answer["words"]})
    return found


def score_checked(tables: list[dict[str, Any]], readings: list[Reading]) -> dict[str, Any]:
    """Count whether the checks separate right and wrong numbers.

    A number without a clear label is always wrong here, because nothing says what it means.
    """
    numbers_on_page = text_trial.expected(tables)
    truth = [each for each in numbers_on_page if each.row]
    rows = {each.row for each in truth}
    columns = {name for each in truth for name in each.columns if name}
    counts = dict.fromkeys(CHECKED, 0) | {
        "values": len(truth),
        "unlabeled": len(numbers_on_page) - len(truth),
    }
    problems: dict[str, dict[str, int]] = {}
    undetected, wrong = [], Counter[str]()
    # The same number may stand twice on a page, so the safe reading has the first choice.
    for reading in sorted(readings, key=lambda each: bool(each.problem)):
        link = reading.link
        # The mark of a footnote is not part of a label, so a tool may leave it out.
        row = text_trial.recognized(without_note(link.row), rows)
        column = closest(link.column, columns, text_trial.MIN_LIKENESS) if link.column else ""
        match = next(
            (each for each in truth if each[:2] == (link.value, row) and column in each.columns),
            None,
        )
        outcome = "right" if match else "wrong"
        counts[f"{'doubtful' if reading.problem else 'safe'}_{outcome}"] += 1
        if reading.problem:
            problems.setdefault(reading.problem, {"right": 0, "wrong": 0})[outcome] += 1
        if match:
            truth.remove(match)
        else:
            wrong[link.value] += 1
            undetected += [link] * (not reading.problem)
    counts["missing"] = (Counter(each.value for each in truth) - wrong).total()
    return counts | {"problems": problems, "undetected": undetected}


def evaluate_checked(
    pages: list[dict[str, Any]],
    answers: dict[str, Any],
    words: list[dict[int, Any]],
    known: dict[str, list[Any]],
) -> dict[str, Any]:
    """Score the corrected reading, where a continued table takes its earlier heading."""
    result = {}
    for page, found in zip(pages, words, strict=True):
        name = name_of(page)
        if name not in answers:
            continue
        tables = [
            table
            | {
                "columns": [
                    [without_note(each) for each in ([names] if isinstance(names, str) else names)]
                    for names in table["columns"]
                ],
                "rows": [[without_note(label), *values] for label, *values in table["rows"]],
            }
            for table in text_trial.with_headings(page, known)
        ]
        readings = read_page(answers[name]["document"], page["page"], found)
        result[name] = score_checked(tables, readings)
    return result


def summary_checked(result: dict[str, Any]) -> dict[str, Any]:
    """Count without repeating document content."""
    shown: dict[str, Any] = {name: sum(row[name] for row in result.values()) for name in CHECKED}
    reasons = sorted({reason for row in result.values() for reason in row["problems"]})
    shown["pages_with_doubt"] = sum(bool(row["problems"]) for row in result.values())
    # Totals without a label are doubtful as well, but nobody can read them any better.
    shown["pages_to_read_again"] = sum(
        row["values"] > row["safe_right"] + row["safe_wrong"] for row in result.values()
    )
    shown["problems"] = {
        reason: {
            "right": sum(each["right"] for each in found),
            "wrong": sum(each["wrong"] for each in found),
            "pages": len(found),
        }
        for reason in reasons
        if (found := [r["problems"][reason] for r in result.values() if reason in r["problems"]])
    }
    return shown


def summary(result: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Count without repeating document content."""
    shown = {}
    for method, pages in result.items():
        counts = (*text_trial.COUNTS, "in_cells")
        shown[method] = {name: sum(row[name] for row in pages.values()) for name in counts}
    return shown


def main() -> None:
    shown: dict[str, Any] = {}
    failed: list[str] = []
    used: list[dict[str, Any]] = []
    known = json.loads((LOCAL / text_trial.HEADINGS).read_bytes())["columns"]
    for sample, reference in text_trial.FILES.items():
        pages = json.loads((LOCAL / reference).read_bytes())["pages"]
        answers, errors = collect(LOCAL / f"pdf-docling-{sample}.json", pages)
        result = evaluate(pages, answers)
        checked = evaluate_checked(pages, answers, words_of(sample, pages), known)
        save(LOCAL / f"pdf-docling-result-{sample}.json", result | {"checked": checked})
        shown[sample] = {"pages": len(pages)} | summary(result)
        shown[sample]["checked"] = summary_checked(checked)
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
