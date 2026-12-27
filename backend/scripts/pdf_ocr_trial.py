"""Compare local OCR tools by the exact numbers they read from the same page images.

The default checks synthetic pages. --archive reads the pages of a local reference file from
the running app and needs separate approval. Nothing is indexed. The console shows counts
only. The numbers themselves stay in the ignored local-docs folder.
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
from scripts.pdf_extractor_trial import FIXTURES

IMAGE = "investment-research-pdf-comparison:b2-ocr"
ENGINES = ("rapidocr", "tesseract")
LOCAL = Path(__file__).resolve().parents[2] / "local-docs"
REFERENCE = LOCAL / "pdf-ocr-reference.json"
_NUMBER = re.compile(
    r"(?P<open>\()?(?P<minus>(?<!\w)[-\u2010-\u2015\u2212])?[$\u20ac]?"
    r"(?P<digits>\d+(?:[.,]\d+)*)(?P<percent>%)?(?P<close>\))?"
)


class Page(NamedTuple):
    name: str
    original: bytes
    kind: str
    number: int
    texts: list[str]
    # A complete transcription also allows counting numbers that are not on the page.
    complete: bool


def numbers(texts: list[str]) -> Counter[str]:
    """Keep sign, separators and percent. Accounting brackets mean a negative value."""
    found: Counter[str] = Counter()
    for text in texts:
        for match in _NUMBER.finditer(text):
            negative = match["minus"] or (match["open"] and match["close"])
            found["-" * bool(negative) + match["digits"] + (match["percent"] or "")] += 1
    return found


def inside(line: list[Any], regions: list[list[float]]) -> bool:
    _, left, top, right, bottom = line
    x, y = (left + right) / 2, (top + bottom) / 2
    return any(r[0] <= x <= r[2] and r[1] <= y <= r[3] for r in regions)


def read(image: str, page: Page, engine: str) -> dict[str, Any]:
    request = json.dumps({"page": page.number, "type": page.kind, "engine": engine}).encode()
    answer: dict[str, Any] = json.loads(
        trial.isolated(image, request + b"\n" + page.original, "ocr")
    )
    return answer


def score(page: Page, answer: dict[str, Any]) -> dict[str, Any]:
    lines = answer["lines"]
    if page.complete:
        lines = [line for line in lines if inside(line, answer["regions"])]
    expected = numbers(page.texts)
    actual = numbers([line[0] for line in lines])
    return {
        "page": page.name,
        "numbers": expected.total(),
        "found": (expected & actual).total(),
        "missing": sorted((expected - actual).elements()),
        "wrong": sorted((actual - expected).elements()) if page.complete else None,
        "seconds": answer["seconds"],
        "peak_mib": answer["peak_mib"],
    }


def synthetic() -> list[Page]:
    surfaces = json.loads((FIXTURES / "visual-v1.json").read_bytes())["surfaces"]
    pages = []
    for surface in surfaces:
        file, number = surface["file"], surface.get("page", 1)
        texts = [region[0] for region in surface["regions"].values()]
        kind = "pdf" if file.endswith(".pdf") else "jpeg"
        original = (FIXTURES / file).read_bytes()
        pages.append(Page(f"{file} {number}", original, kind, number, texts, False))
    return pages


def archive() -> list[Page]:
    """Load only the reviewed pages. PDF numbers are those of the image survey."""
    reference = json.loads(REFERENCE.read_bytes())["pages"]
    docs, _, files = trial.inputs()
    pdfs = [doc for doc in docs if doc.blocks[0].document_version_id in files]
    pages = []
    for entry in reference:
        doc = pdfs[entry["pdf"] - 1]
        original = trial.original(doc, *files[doc.blocks[0].document_version_id])
        name = f"PDF {entry['pdf']} page {entry['page']}"
        pages.append(Page(name, original, "pdf", entry["page"], entry["texts"], True))
    return pages


def compare(image: str, pages: list[Page]) -> dict[str, dict[str, Any]]:
    result = {}
    for engine in ENGINES:
        rows, failed = [], []
        for page in pages:
            try:
                rows.append(score(page, read(image, page, engine)))
            except subprocess.SubprocessError as error:
                failed.append(f"{page.name}: {type(error).__name__}")
        result[engine] = {"pages": rows, "failed": failed}
    return result


def summary(result: dict[str, Any]) -> dict[str, Any]:
    """Count without repeating document content."""
    rows = [
        row
        | {
            "missing": len(row["missing"]),
            "wrong": None if row["wrong"] is None else len(row["wrong"]),
        }
        for row in result["pages"]
    ]
    return {
        "numbers": sum(row["numbers"] for row in rows),
        "found": sum(row["found"] for row in rows),
        "wrong": sum(row["wrong"] or 0 for row in rows),
        "slowest_seconds": max((row["seconds"] for row in rows), default=None),
        "peak_mib": max((row["peak_mib"] for row in rows), default=None),
        "failed": result["failed"],
        "pages": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--archive", action="store_true")
    args = parser.parse_args()
    image = trial.image_id(IMAGE)
    result = compare(image, archive() if args.archive else synthetic())
    details = LOCAL / f"pdf-ocr-{'archive' if args.archive else 'synthetic'}.json"
    details.parent.mkdir(exist_ok=True)
    details.write_text(json.dumps(result, ensure_ascii=False, indent=1))
    details.chmod(0o600)
    print(json.dumps({engine: summary(each) for engine, each in result.items()}, indent=1))
    if any(each["failed"] for each in result.values()):
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit(f"OCR comparison stopped ({type(error).__name__}). No retry.")
