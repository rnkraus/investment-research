"""B.2.2k. Check one PDFium layout pass against the frozen B.2.2b capture."""

import argparse
import json
import subprocess
import sys
from collections import Counter
from hashlib import sha256
from statistics import median
from typing import Literal
from uuid import UUID

from pydantic import Field

from scripts import compare_pdf_parsers as trial
from scripts import pdf_comparison_corpus as corpus
from scripts import pdf_parser_audit as review
from scripts.compare_pdf_hybrid import check_destination
from scripts.pdf_diagnostics import publish, read
from scripts.pdf_hybrid_replay import Frozen
from scripts.pdf_text_probe import Result

IMAGE = "investment-research-pdf-comparison:b2-layout"
OUTPUT = review.ROOT / "layout-v2.json"


class Capture(Frozen):
    base: str = Field(pattern=r"^[a-f0-9]{64}$")
    profile: Literal["pdfium-layout-v2"]
    results: dict[UUID, Result]


def validate_pages(old: Result, new: Result) -> None:
    if new.separators != old.separators or new.unaligned_pages != old.unaligned_pages:
        raise ValueError("changed digit processing")
    for a, b in zip(old.document.pages, new.document.pages, strict=True):
        if (
            a.page_number != b.page_number
            or trial.NUMBER.findall(a.text) != trial.NUMBER.findall(b.text)
            or "".join(a.text.split()).replace("\ufffe", "-")
            != "".join(b.text.split()).replace("\ufffe", "-")
        ):
            raise ValueError("unexpected page change")


def boundaries(text: str) -> tuple[str, set[int]]:
    """Return each whitespace boundary as an offset in the compact text."""
    starts = set()
    offset = 0
    words = text.split()
    for word in words:
        if offset:
            starts.add(offset)
        offset += len(word)
    return "".join(words), starts


def compare_spacing(old: str, new: str, reference: str) -> Counter[str]:
    """Check edits against unique pypdf contexts. Agreement is not ground truth."""
    counts: Counter[str] = Counter()
    before, original = boundaries(old)
    after, current = boundaries(new)
    if original == current:
        return counts
    compact, spaces = boundaries(reference)
    for i in original ^ current:
        change = "added" if i in current else "removed"
        if before[i - 1] == "\ufffe":
            change = "hyphen"
        window = after[max(0, i - 12) : i + 12]
        start = compact.find(window)
        if len(window) != 24 or start < 0 or compact.find(window, start + 1) >= 0:
            outcome = "unresolved"
        elif (start + 12 in spaces) == (i in current):
            outcome = "agree"
        else:
            outcome = "disagree"
        counts[f"{change}_{outcome}"] += 1
    return counts


def load(digest: str) -> tuple[list[review.Record], list[corpus.Question]]:
    data = read(OUTPUT)
    if sha256(data).hexdigest() != digest:
        raise ValueError("changed layout")
    capture = Capture.model_validate_json(data)
    records, questions = review.load(capture.base)
    for record in records:
        if record.outputs:
            new = capture.results.pop(record.archived[0].document_version_id)
            validate_pages(record.outputs["pdfium"], new)
            record.outputs["layout"] = new
    if capture.results:
        raise ValueError("unpaired layout")
    return records, questions


def capture(base: str) -> str:
    check_destination(OUTPUT)
    records, _ = review.load(base)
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
                results[key] = trial.parse(image, trial.original(doc, *files[key]), "layout")
            except Exception:
                print(f"Stopped on PDF {len(results) + 1}", file=sys.stderr)
                raise
            if len(results) % 20 == 0:
                print(f"Processed {len(results)} PDFs", file=sys.stderr, flush=True)
    data = (
        Capture(base=base, profile="pdfium-layout-v2", results=results).model_dump_json().encode()
    )
    publish(OUTPUT, data)
    return sha256(data).hexdigest()


def findings(records: list[review.Record], questions: list[corpus.Question]) -> dict[str, object]:
    changes: Counter[str] = Counter()
    spacing: Counter[str] = Counter()
    cpu = []
    arms: dict[str, list[corpus.Document]] = {engine: [] for engine in (*trial.ENGINES, "layout")}
    for record in records:
        doc = record.source()
        for engine, docs in arms.items():
            docs.append(
                trial.rebuild(doc, record.outputs[engine], engine) if record.outputs else doc
            )
        if record.outputs:
            current = record.outputs["layout"]
            cpu.append(current.cpu_ms)
            for kind in ("gap", "tight", "hyphen", "paragraph", "drift"):
                changes[kind] += current.changes.get(kind, 0)
            changes["unaligned"] += current.unaligned_pages
            changes["pages"] += current.document.page_count
            changes["raised"] += current.separators
            for old, new, reference in zip(
                record.outputs["pdfium"].document.pages,
                current.document.pages,
                record.outputs["pypdf"].document.pages,
                strict=True,
            ):
                changes["edited_pages"] += old.text != new.text
                changes["remaining_placeholders"] += new.text.count("\ufffe")
                if old.text != new.text:
                    spacing.update(compare_spacing(old.text, new.text, reference.text))
    baseline, old_hits, layout = (trial.available(arm, questions) for arm in arms.values())
    return {
        "pdfs": len(cpu),
        "median_cpu_ms": round(median(cpu), 2),
        "changes": changes,
        "pypdf_spacing_check": spacing,
        "available": [len(baseline), len(old_hits), len(layout)],
        "regressions": sorted(old_hits - layout),
        "recovered": sorted(layout - old_hits),
        "missing_vs_pypdf": sorted(baseline - layout),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("digest")
    parser.add_argument("--capture", action="store_true")
    args = parser.parse_args()
    digest = capture(args.digest) if args.capture else args.digest
    print(json.dumps({"digest": digest}), flush=True)
    print(json.dumps(findings(*load(digest)), indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        code = (
            f" exit {error.returncode}" if isinstance(error, subprocess.CalledProcessError) else ""
        )
        sys.exit(f"Layout comparison stopped ({type(error).__name__}{code}). No retry.")
