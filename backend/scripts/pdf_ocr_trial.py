"""Compare local OCR tools by the exact numbers they read from the same page images.

The default checks synthetic pages. --archive reads the pages of a local reference file from
the running app and needs separate approval. --sample uses the pages of a later image
survey sample, without the rejected Tesseract. Nothing is indexed. The console shows counts
only. The recognized text stays in the ignored local-docs folder.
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
from scripts.pdf_image_survey import SAMPLES
from scripts.pdf_ocr_probe import has_raised_sign

IMAGE = "investment-research-pdf-comparison:b2-ocr"
# Tool and longest image side in pixels. A second size shows which numbers are unstable.
RUNS = {
    "rapidocr": ("rapidocr", 2_000),
    "rapidocr-1500": ("rapidocr", 1_500),
    "tesseract": ("tesseract", 2_000),
}
# Numbers closer than this share of the line height may be parts of one number.
MAX_SPLIT_GAP = 0.1
LOCAL = Path(__file__).resolve().parents[2] / "local-docs"
_NUMBER = re.compile(
    r"(?P<open>\()?(?P<minus>(?<!\w)[-\u2010-\u2015\u2212])?[$\u20ac]?"
    r"(?P<digits>\d+(?:[.,]\d+)*)(?:\s?(?P<percent>%))?(?P<close>\))?"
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
    """Keep sign, separators and percent, also after a space. Brackets mean a negative value."""
    found: Counter[str] = Counter()
    for text in texts:
        for match in _NUMBER.finditer(text):
            negative = match["minus"] or (match["open"] and match["close"])
            found["-" * bool(negative) + match["digits"] + (match["percent"] or "")] += 1
    return found


def inside(line: list[Any], regions: list[list[float]]) -> bool:
    left, top, right, bottom = line[1:5]
    x, y = (left + right) / 2, (top + bottom) / 2
    return any(r[0] <= x <= r[2] and r[1] <= y <= r[3] for r in regions)


def is_split(line: list[Any], lines: list[list[Any]], aspect: float) -> bool:
    """Tell whether a number almost touches another one, like "$41" and "5B" for "$41.5B"."""
    for other in lines:
        if other is line:
            continue
        before, after = sorted((line, other), key=lambda each: each[1])
        if not re.search(r"\d[.,]?\s*$", before[0]) or not re.match(r"\s*[.,]?\d", after[0]):
            continue
        height = min(before[4] - before[2], after[4] - after[2])
        shared = min(before[4], after[4]) - max(before[2], after[2])
        # Boxes are fractions of the page width and height.
        gap = (after[1] - before[3]) * aspect
        if shared >= 0.6 * height and gap < MAX_SPLIT_GAP * height:
            return True
    return False


def agreed(first: list[list[Any]], second: list[list[Any]], aspect: float) -> Counter[str]:
    """Keep whole numbers read alike at the same place in both sizes, without raised signs."""
    first = [line for line in first if not is_split(line, first, aspect)]
    second = [line for line in second if not is_split(line, second, aspect)]
    kept: Counter[str] = Counter()
    for line in first:
        same = [o for o in second if inside(line, [o[1:5]]) or inside(o, [line[1:5]])]
        # A footnote mark may be joined to the number before it.
        if not any(has_raised_sign(each[0], each[6]) for each in (line, *same)):
            kept += numbers([line[0]]) & numbers([o[0] for o in same])
    return kept


def read(image: str, page: Page, engine: str, longest_side: int) -> dict[str, Any]:
    request = json.dumps(
        {
            "page": page.number,
            "type": page.kind,
            "engine": engine,
            "longest_side": longest_side,
        }
    ).encode()
    answer: dict[str, Any] = json.loads(
        trial.isolated(image, request + b"\n" + page.original, "ocr")
    )
    return answer


def relevant(page: Page, answer: dict[str, Any]) -> list[list[Any]]:
    lines: list[list[Any]] = answer["lines"]
    if page.complete:
        return [line for line in lines if inside(line, answer["regions"])]
    return lines


def score(page: Page, answer: dict[str, Any], actual: Counter[str] | None = None) -> dict[str, Any]:
    expected = numbers(page.texts)
    if actual is None:
        actual = numbers([line[0] for line in relevant(page, answer)])
    return {
        "page": page.name,
        "numbers": expected.total(),
        "found": (expected & actual).total(),
        "missing": sorted((expected - actual).elements()),
        "accepted": sorted(actual.elements()),
        "wrong": sorted((actual - expected).elements()) if page.complete else None,
        "seconds": answer["seconds"],
        "peak_mib": answer["peak_mib"],
        "regions": answer["regions"],
        "aspect": answer["aspect"],
        "lines": answer["lines"],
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


def archive(reference_file: str) -> list[Page]:
    """Load only the reviewed pages. PDF numbers are those of the image survey."""
    reference = json.loads((LOCAL / reference_file).read_bytes())["pages"]
    docs, _, files = trial.inputs()
    pdfs = [doc for doc in docs if doc.blocks[0].document_version_id in files]
    pages = []
    for entry in reference:
        doc = pdfs[entry["pdf"] - 1]
        original = trial.original(doc, *files[doc.blocks[0].document_version_id])
        name = f"PDF {entry['pdf']} page {entry['page']}"
        pages.append(Page(name, original, "pdf", entry["page"], entry["texts"], True))
    return pages


def compare(image: str, pages: list[Page], *, tesseract: bool = True) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for run, (engine, longest_side) in RUNS.items():
        if engine == "tesseract" and not tesseract:
            continue
        rows, failed = [], []
        for page in pages:
            try:
                rows.append(score(page, read(image, page, engine, longest_side)))
            except subprocess.SubprocessError as error:
                failed.append(f"{page.name}: {type(error).__name__}")
        result[run] = {"pages": rows, "failed": failed}
    # Combine the stored answers of both sizes. This needs no further OCR run.
    small = {row["page"]: row for row in result["rapidocr-1500"]["pages"]}
    checked = []
    for page in pages:
        row = next((r for r in result["rapidocr"]["pages"] if r["page"] == page.name), None)
        other = small.get(page.name)
        if row and other:
            kept = agreed(relevant(page, row), relevant(page, other), row["aspect"])
            both = row | {
                "seconds": round(row["seconds"] + other["seconds"], 2),
                "peak_mib": max(row["peak_mib"], other["peak_mib"]),
            }
            checked.append(score(page, both, kept))
    result["rapidocr-checked"] = {
        "pages": checked,
        "failed": result["rapidocr"]["failed"] + result["rapidocr-1500"]["failed"],
    }
    return result


DETAILS = ("accepted", "regions", "aspect", "lines")


def summary(result: dict[str, Any]) -> dict[str, Any]:
    """Count without repeating document content."""
    rows = [
        {key: value for key, value in row.items() if key not in DETAILS}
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
    parser.add_argument("--sample", choices=SAMPLES, default="first")
    args = parser.parse_args()
    if args.sample != "first" and not args.archive:
        parser.error("--sample needs --archive")
    suffix = "" if args.sample == "first" else f"-{args.sample}"
    image = trial.image_id(IMAGE)
    pages = archive(f"pdf-ocr-reference{suffix}.json") if args.archive else synthetic()
    result = compare(image, pages, tesseract=args.sample == "first")
    details = LOCAL / f"pdf-ocr-{f'archive{suffix}' if args.archive else 'synthetic'}.json"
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
