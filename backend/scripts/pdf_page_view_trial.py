"""Check page images and marked passages of the production renderer with the real PDFium.

The default checks synthetic PDFs only. --archive samples stored pypdf passages from the
local app and needs separate approval. Both write one local HTML page for a visual review.
"""

import argparse
import json
import subprocess
import sys
from base64 import b64encode
from collections import Counter
from html import escape
from pathlib import Path
from typing import Any, NamedTuple

from investment_research.modules.processing.page_view import PageView, PageViewRequest
from investment_research.modules.research.citable_units import citable_source_ranges
from scripts import compare_pdf_parsers as trial
from scripts.pdf_extractor_trial import FIXTURES, IMAGE, placement
from scripts.pdf_failure_fixtures import CASES

FOLDER = Path(__file__).resolve().parents[2] / "local-docs"
SAMPLE = 24


class Check(NamedTuple):
    name: str
    original: bytes
    page: int
    passage: str
    expected: str | None = None
    region: str | None = None


def synthetic() -> list[Check]:
    files = {n: (FIXTURES / f"{n}.pdf").read_bytes() for n in ("quarterly", "scan")}
    revenue = "Revenue $500"
    return [
        Check("chart value", files["quarterly"], 1, "605.5", "LOCATED", "1:cash-2"),
        Check("repeated value", files["quarterly"], 1, "638.8", "AMBIGUOUS"),
        Check("part of a value", files["quarterly"], 1, "605", "NOT_FOUND"),
        Check(
            "footnote",
            files["quarterly"],
            2,
            "Subject to power delivery and customer acceptance.",
            "LOCATED",
            "2:note",
        ),
        Check("scan without text", files["scan"], 1, revenue, "NOT_FOUND"),
        Check("plain", CASES["valid"].build(), 1, revenue, "LOCATED"),
        Check("joined by another parser", CASES["valid"].build(), 1, "Revenue$500", "LOCATED"),
        Check("rotated", CASES["rotated"].build(), 1, revenue, "LOCATED"),
        Check("outside the crop box", CASES["cropped"].build(), 1, revenue, "NOT_FOUND"),
    ]


def archive() -> list[Check]:
    """Take one longer numeric passage from evenly spaced PDFs, before seeing any result."""
    docs, _, files = trial.inputs()
    pdfs = [d for d in docs if d.blocks[0].document_version_id in files]
    checks = []
    for position in range(0, len(pdfs), max(1, len(pdfs) // SAMPLE)):
        doc = pdfs[position]
        passages = [
            (block.page_number, block.text[start:end])
            for block in doc.blocks
            for start, end in citable_source_ranges(block.text, pdf=True)
            if end - start >= 100 and any(char.isdigit() for char in block.text[start:end])
        ]
        if not passages:
            continue
        page, passage = passages[len(passages) // 2]
        if page is None:
            raise ValueError("missing page")
        data = trial.original(doc, *files[doc.blocks[0].document_version_id])
        checks.append(Check(f"PDF {position + 1}", data, page, passage))
    return checks


def view(image: str, check: Check) -> PageView:
    passage = check.passage.encode()
    request = PageViewRequest(
        page_number=check.page,
        max_pdf_pages=250,
        passage_bytes=len(passage),
        original_bytes=len(check.original),
    )
    body = request.model_dump_json().encode() + b"\n" + passage + check.original
    return PageView.model_validate_json(trial.isolated(image, body, "view"))


def placed(check: Check, result: PageView) -> bool:
    """Compare with the reference box of the synthetic slide, which is independent of PDFium."""
    if check.region is None:
        return True
    page, key = check.region.split(":")
    surfaces = json.loads((FIXTURES / "visual-v1.json").read_bytes())["surfaces"]
    (surface,) = [s for s in surfaces if s["file"] == "quarterly.pdf" and s["page"] == int(page)]
    lines = [[r.left, r.top, r.right, r.bottom] for r in result.regions]
    return placement(surface["regions"][key], [lines])


def section(check: Check, result: PageView) -> str:
    """Place the marks the way the source viewer would, over an unchanged page image."""
    marks = "".join(
        f'<i style="left:{r.left:.4%};top:{r.top:.4%};width:{r.right - r.left:.4%};'
        f'height:{r.bottom - r.top:.4%}"></i>'
        for r in result.regions
    )
    source = b64encode(result.image_png).decode()
    return (
        f"<h2>{escape(check.name)}, page {check.page}: {result.passage}</h2>"
        f"<p>{escape(check.passage)}</p>"
        f'<div><img src="data:image/png;base64,{source}">{marks}</div>'
    )


def report(image: str, checks: list[Check], output: Path) -> dict[str, Any]:
    outcomes: Counter[str] = Counter()
    problems = []
    sizes = []
    sections = []
    for check in checks:
        try:
            result = view(image, check)
        except subprocess.SubprocessError as error:
            outcomes["FAILED"] += 1
            problems.append(f"{check.name}: {type(error).__name__}")
            continue
        outcomes[result.passage] += 1
        sizes.append(len(result.image_png))
        sections.append(section(check, result))
        if check.expected not in (None, result.passage) or not placed(check, result):
            problems.append(f"{check.name}: {result.passage}")
    output.write_text(
        "<!doctype html><meta charset=utf-8><title>Page view check</title><style>"
        "div{position:relative;max-width:900px;border:1px solid}img{display:block;width:100%}"
        "i{position:absolute;background:#ffd40066;outline:1px solid #b45309}</style>"
        + "".join(sections)
    )
    output.chmod(0o600)
    return {
        "checked": len(checks),
        "outcomes": outcomes,
        "problems": problems,
        "largest_image_kib": round(max(sizes, default=0) / 1024),
        "review": output.name,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--archive", action="store_true")
    args = parser.parse_args()
    image = trial.image_id(IMAGE)
    name = "archive" if args.archive else "synthetic"
    checks = archive() if args.archive else synthetic()
    result = report(image, checks, FOLDER / f"pdf-page-view-{name}.html")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit(f"Page view check stopped ({type(error).__name__}). No retry.")
