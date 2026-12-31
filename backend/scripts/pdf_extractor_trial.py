"""ADR-0027 gate 3. Compare the single-pass PDFium extractor with the saved layout v3 text.

The default checks public synthetic PDFs only. The archive capture needs separate approval.
"""

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path
from statistics import median
from typing import Any, Literal
from uuid import UUID

from pydantic import Field

from scripts import compare_pdf_parsers as trial
from scripts import pdf_layout_trial, pdf_layout_v3
from scripts import pdf_parser_audit as review
from scripts.compare_pdf_hybrid import check_destination
from scripts.pdf_diagnostics import publish, read
from scripts.pdf_financial_fixtures import CASES, financial_pdf
from scripts.pdf_hybrid_replay import Frozen
from scripts.pdf_text_probe import Result

IMAGE = "investment-research-pdf-comparison:b2-pdfium-5161"
OUTPUT = review.ROOT / "layout-v3-native-5161.json"
FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "p3_1b"

_ROW = "BT /F 12 Tf 40 700 Td (Loan repayment) Tj 360 0 Td "
# Footnote markers drawn after the row. Only a superscript at its label may move.
MARKERS = {
    "displaced": (
        _ROW + "((0.11)) Tj ET BT /F 7 Tf 127 704 Td ((3)) Tj ET",
        "Loan repayment(3) (0.11)",
    ),
    "negative_column": (
        _ROW + "((0.11)) Tj 80 0 Td ((3)) Tj ET",
        "Loan repayment (0.11) (3)",
    ),
    "negative_drawn_late": (
        # PDFium sorts text on one baseline, so this amount is read in displayed order.
        _ROW + "((0.11)) Tj ET BT /F 12 Tf 300 700 Td ((3)) Tj ET",
        "Loan repayment (3) (0.11)",
    ),
}


class Capture(Frozen):
    layout: str = Field(pattern=r"^[a-f0-9]{64}$")
    profile: Literal["pdfium-5.16.1-layout-v3"]
    results: dict[UUID, Result]


def classify(expected: str, actual: str) -> str:
    if expected == actual:
        return "identical"
    # Word boundaries match. Only the kind or amount of whitespace differs.
    if expected.split() == actual.split():
        same_breaks = expected.count("\n\n") == actual.count("\n\n")
        return "whitespace_only" if same_breaks else "paragraph_breaks"
    return "different"


def without_markers(text: str) -> str:
    return re.sub(r"\(\d{1,2}\)|\s", "", text)


def compare(raised: Result, expected: Result, native: Result) -> tuple[Counter[str], list[int]]:
    """Reject changed numbers or characters. Return outcomes and the pages to review."""
    moved = {
        new.page_number
        for old, new in zip(expected.document.pages, native.document.pages, strict=True)
        if native.changes.get("marker")
        and old.text.split() != new.text.split()
        and sorted("".join(old.text.split())) == sorted("".join(new.text.split()))
        and without_markers(old.text) == without_markers(new.text)
    }
    # A moved footnote marker is the only accepted change in the order of characters.
    unmoved = tuple(
        old if old.page_number in moved else new
        for old, new in zip(raised.document.pages, native.document.pages, strict=True)
    )
    document = native.document.model_copy(update={"pages": unmoved})
    pdf_layout_trial.validate_pages(raised, native.model_copy(update={"document": document}))
    outcomes: Counter[str] = Counter()
    review_pages = []
    for old, new in zip(expected.document.pages, native.document.pages, strict=True):
        outcome = "marker" if new.page_number in moved else classify(old.text, new.text)
        outcomes[outcome] += 1
        if outcome in ("different", "paragraph_breaks", "marker"):
            review_pages.append(new.page_number)
    return outcomes, review_pages


def placement(region: list[Any], matches: list[list[list[float]]]) -> bool:
    """Require one single-line match centered in the reference box and similar in width."""
    _, left, top, width, height = region
    for lines in matches:
        if len(lines) != 1:
            continue
        x1, y1, x2, y2 = (v * size for v, size in zip(lines[0], (960, 540, 960, 540), strict=True))
        if (
            left <= (x1 + x2) / 2 <= left + width
            and top <= (y1 + y2) / 2 <= top + height
            and 0.7 * width <= x2 - x1 <= 1.3 * width
        ):
            return True
    return False


def synthetic(image: str) -> dict[str, Any]:
    manifest = json.loads((FIXTURES / "visual-v1.json").read_bytes())
    missed = []
    checked = 0
    for name in ("quarterly.pdf", "operations.pdf"):
        data = (FIXTURES / name).read_bytes()
        if sha256(data).hexdigest() != manifest["sha256"][name]:
            raise ValueError("changed fixture")
        regions = [
            (surface["page"], key, region)
            for surface in manifest["surfaces"]
            if surface["file"] == name and surface["kind"] != "mixed"
            for key, region in surface["regions"].items()
        ]
        request = json.dumps([(page, region[0]) for page, _, region in regions]).encode()
        lines = trial.isolated(image, request + b"\n" + data, "locate").splitlines()
        for (page, key, region), line in zip(regions, lines, strict=True):
            checked += 1
            if not placement(region, json.loads(line)):
                missed.append(f"{name}:{page}:{key}")
    controls = {}
    moves = {}
    for name, (operations, expected) in (CASES | MARKERS).items():
        result = trial.parse(image, financial_pdf(operations).getvalue(), "v3")
        actual = result.document.pages[0].text
        if " ".join(actual.split()) != expected:
            controls[name] = actual
        if name in MARKERS:
            moves[name] = result.changes.get("marker", 0)
    return {
        "regions_checked": checked,
        "regions_missed": missed,
        "financial_controls": len(CASES) + len(MARKERS),
        "financial_misses": controls,
        # Correct text alone does not show whether the extractor rule was used.
        "marker_moves": moves,
        "marker_moves_correct": moves == {name: int(name == "displaced") for name in MARKERS},
    }


def findings(records: list[review.Record], results: dict[UUID, Result]) -> dict[str, Any]:
    outcomes: Counter[str] = Counter()
    changes: Counter[str] = Counter()
    pages: dict[int, list[int]] = {}
    cpu = []
    for position, record in enumerate(records, 1):
        if not record.outputs:
            continue
        native = results[record.archived[0].document_version_id]
        raised = record.outputs["pdfium"]
        expected = pdf_layout_v3.refine(raised, record.outputs["layout"])
        counts, unclear = compare(raised, expected, native)
        outcomes.update(counts)
        changes.update(native.changes)
        cpu.append(native.cpu_ms)
        if unclear:
            pages[position] = unclear
    return {
        "pdfs": len(cpu),
        "pages": sum(outcomes.values()),
        "outcomes": outcomes,
        "changes": changes,
        "median_cpu_ms": round(median(cpu), 2),
        "maximum_cpu_ms": round(max(cpu), 2),
        "review_pages": pages,
    }


def capture(layout: str) -> str:
    check_destination(OUTPUT)
    records, _ = pdf_layout_trial.load(layout)
    docs, questions, files = trial.inputs()
    review.verify_cohort(docs, questions)
    image = trial.image_id(IMAGE)
    results = {}
    for record, doc in zip(records, docs, strict=True):
        key = doc.blocks[0].document_version_id
        if key != record.archived[0].document_version_id or (key in files) != bool(record.outputs):
            raise ValueError("unexpected version")
        if key in files:
            try:
                results[key] = trial.parse(image, trial.original(doc, *files[key]), "v3")
            except Exception:
                print(f"Stopped on PDF {len(results) + 1}", file=sys.stderr)
                raise
    data = Capture(layout=layout, profile="pdfium-5.16.1-layout-v3", results=results)
    payload = data.model_dump_json().encode()
    publish(OUTPUT, payload)
    return sha256(payload).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("layout_digest", nargs="?")
    parser.add_argument("--capture", action="store_true")
    args = parser.parse_args()
    if args.layout_digest is None:
        if args.capture:
            parser.error("--capture requires the B.2.2k layout digest")
        print(json.dumps(synthetic(trial.image_id(IMAGE)), indent=2))
        return
    if args.capture:
        print(json.dumps({"digest": capture(args.layout_digest)}), flush=True)
    saved = Capture.model_validate_json(read(OUTPUT))
    if saved.layout != args.layout_digest:
        raise ValueError("different layout")
    records, _ = pdf_layout_trial.load(args.layout_digest)
    print(json.dumps(findings(records, saved.results), indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        code = (
            f" exit {error.returncode}" if isinstance(error, subprocess.CalledProcessError) else ""
        )
        sys.exit(f"Extractor check stopped ({type(error).__name__}{code}). No retry.")
