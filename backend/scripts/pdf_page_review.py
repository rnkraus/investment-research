"""ADR-0027 gates 3 and 4. Compare every number with pypdf and check positions on real pages.

The default checks synthetic PDFs only. The archive review needs separate approval.
"""

import argparse
import base64
import json
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import UUID

from scripts import compare_pdf_parsers as trial
from scripts import pdf_extractor_trial as extractor
from scripts import pdf_layout_trial
from scripts.pdf_diagnostics import publish, read
from scripts.pdf_failure_fixtures import CASES
from scripts.pdf_parser_audit import Record
from scripts.pdf_text_probe import Result

IMAGE = "investment-research-pdf-comparison:b2-pdfium-5161"
FOLDER = Path(__file__).resolve().parents[2] / "local-docs" / "pdf-b22-pages-5161"
VALUE = re.compile(r"\d+(?:[.,]\d+)*")
_DASHES = str.maketrans(dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2212\ufffe\x00\xad", "-"))
type Form = tuple[str, str, str]


def forms(text: str) -> dict[str, Counter[Form]]:
    """Collect sign, currency and percent for each value from its immediate context."""
    text = text.translate(_DASHES)
    found: dict[str, Counter[Form]] = {}
    for match in VALUE.finditer(text):
        before = text[: match.start()].rstrip()[-2:]
        after = text[match.end() :].lstrip()[:2]
        sign = ""
        if (before.endswith("(") or before == "($") and after.startswith((")", "%)")):
            sign = "("
        elif text[match.start() - 1 : match.start()] == "-" or before == "-$":
            sign = "-"
        percent = after if after == ")%" else "%" if after.startswith("%") else ""
        form = (sign, "$" if before.endswith("$") else "", percent)
        found.setdefault(match.group(), Counter())[form] += 1
    return found


def numeric_review(old: str, new: str) -> tuple[Counter[str], list[str]]:
    """Return counts and the PDFium values that need a look at the rendered page.

    pypdf is not ground truth. It often merges columns, so part of a longer pypdf number
    counts as support, but only while both pages contain exactly the same digits.
    """
    counts: Counter[str] = Counter()
    review = []
    compact = "".join(old.translate(_DASHES).split())
    before = forms(old)
    same_digits = sorted(re.findall(r"\d", old)) == sorted(re.findall(r"\d", new))
    for value, after in forms(new).items():
        total = after.total()
        counts["values"] += total
        if value not in compact or (value not in before and not same_digits):
            counts["unsupported"] += total
            review.append(value)
        elif after == before.get(value):
            counts["same_form"] += total
        elif after.total() == before.get(value, Counter()).total():
            counts["different_form"] += total
            review.append(value)
        else:
            # The surrounding text was merged or repeated by one parser.
            counts["different_count"] += total
    return counts, review


def proof(image: str, data: bytes, pages: dict[int, list[str]], samples: int) -> dict[str, Any]:
    request = json.dumps({"pages": pages, "samples": samples}).encode()
    result: dict[str, Any] = json.loads(trial.isolated(image, request + b"\n" + data, "pages"))
    return result


def synthetic(image: str) -> dict[str, Any]:
    totals: dict[str, Counter[str]] = {"checked": Counter(), "misses": Counter()}
    details = []
    for name in ("valid", "rotated"):
        result = proof(image, CASES[name].build(), {1: ["$500"]}, 0)
        if list(result["images"]) != ["1"]:
            raise ValueError("missing image")
        for key, counts in totals.items():
            counts.update(result[key])
        details += result["details"]
    return {**totals, "details": details}


def pairs(record: Record, native: Result) -> dict[int, list[str]]:
    wanted = {}
    for old, new in zip(record.outputs["pypdf"].document.pages, native.document.pages, strict=True):
        _, review = numeric_review(old.text, new.text)
        if review:
            wanted[new.page_number] = review
    return wanted


def archive(image: str, layout: str) -> dict[str, Any]:
    if FOLDER.exists():
        raise ValueError("existing review folder")
    records, _ = pdf_layout_trial.load(layout)
    saved = extractor.Capture.model_validate_json(read(extractor.OUTPUT))
    if saved.layout != layout:
        raise ValueError("different layout")
    docs, _, files = trial.inputs()
    originals: dict[UUID, tuple[Any, tuple[str, int]]] = {
        d.blocks[0].document_version_id: (d, files[d.blocks[0].document_version_id])
        for d in docs
        if d.blocks[0].document_version_id in files
    }
    numbers: Counter[str] = Counter()
    jobs = []
    for position, record in enumerate(records, 1):
        if not record.outputs:
            continue
        version = record.archived[0].document_version_id
        native = saved.results[version]
        for old, new in zip(
            record.outputs["pypdf"].document.pages, native.document.pages, strict=True
        ):
            numbers.update(numeric_review(old.text, new.text)[0])
        jobs.append((position, version, pairs(record, native)))

    def run(job: tuple[int, UUID, dict[int, list[str]]]) -> tuple[int, dict[str, Any]]:
        position, version, wanted = job
        doc, (checksum, size) = originals[version]
        return position, proof(image, trial.original(doc, checksum, size), wanted, 1)

    totals: dict[str, Counter[str]] = {k: Counter() for k in ("pages", "checked", "misses")}
    missed = {}
    saved_images = 0
    with ThreadPoolExecutor(4) as pool:
        for position, result in pool.map(run, jobs):
            for key, counts in totals.items():
                counts.update(result[key])
            if sum(result["misses"].values()):
                missed[position] = {"misses": result["misses"], "details": result["details"]}
            for page, encoded in result["images"].items():
                publish(
                    FOLDER / f"{position:03}-{int(page):03}.jpg",
                    base64.b64decode(encoded, validate=True),
                )
                saved_images += 1
    return {
        "numbers": numbers,
        "numeric_review_pages": {p: sorted(wanted) for p, _, wanted in jobs if wanted},
        **totals,
        "missed_by_position": missed,
        "images": saved_images,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("layout_digest", nargs="?")
    args = parser.parse_args()
    image = trial.image_id(IMAGE)
    result = archive(image, args.layout_digest) if args.layout_digest else synthetic(image)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit(f"Page review stopped ({type(error).__name__}). No retry.")
