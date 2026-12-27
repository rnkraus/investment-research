"""Count presentation pages whose images hold no readable text, before choosing an OCR tool.

The default checks synthetic PDFs. --archive reads the originals of the local app and needs
separate approval. It prints counts only. Sampled pages go to one local HTML page for review.
A later --sample has only pages outside the earlier ones, to test rules on new pages.
"""

import argparse
import json
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable
from html import escape
from pathlib import Path
from typing import Any, NamedTuple

from scripts import compare_pdf_parsers as trial
from scripts.pdf_extractor_trial import FIXTURES, IMAGE

FOLDER = Path(__file__).resolve().parents[2] / "local-docs"
SAMPLE = 30
SAMPLES = ("first", "second", "third")
UNREAD = ("only_image", "image_beside_text", "text_as_shapes")
EXPECTED = {
    "quarterly": ["readable", "readable"],
    "operations": ["image_beside_text", "readable"],
    "scan": ["only_image"],
}


class Outcome(NamedTuple):
    position: int
    presentation: bool
    kinds: list[str]


def ask(image: str, original: bytes, pages: list[int]) -> dict[str, Any]:
    request = json.dumps({"render": pages}).encode() + b"\n"
    answer: dict[str, Any] = json.loads(trial.isolated(image, request + original, "images"))
    return answer


def outcome(position: int, answer: dict[str, Any]) -> Outcome:
    """Treat a PDF with mostly landscape pages as a presentation."""
    kinds = answer["kinds"]
    return Outcome(position, 2 * answer["landscape"] > len(kinds), kinds)


def totals(outcomes: Iterable[Outcome]) -> dict[str, Any]:
    rows = list(outcomes)
    pages = Counter(kind for row in rows for kind in row.kinds)
    return {
        "pdfs": len(rows),
        "pages": sum(pages.values()),
        "unread_pages": {kind: pages[kind] for kind in UNREAD},
        "pdfs_with_unread_pages": sum(any(k in UNREAD for k in row.kinds) for row in rows),
    }


def sample(
    outcomes: list[Outcome], limit: int = SAMPLE, *, skip: dict[int, list[int]] | None = None
) -> dict[int, list[int]]:
    """Spread the review evenly over all unread presentation pages, before seeing any."""
    pages = [
        (row.position, number)
        for row in outcomes
        if row.presentation
        for number, kind in enumerate(row.kinds, 1)
        if kind in UNREAD and number not in (skip or {}).get(row.position, [])
    ]
    count = min(limit, len(pages))
    chosen: dict[int, list[int]] = {}
    for index in range(count):
        position, number = pages[index * len(pages) // count]
        chosen.setdefault(position, []).append(number)
    return chosen


def nth_sample(outcomes: list[Outcome], name: str, limit: int = SAMPLE) -> dict[int, list[int]]:
    """Repeat the earlier samples to leave out their pages."""
    seen: dict[int, list[int]] = {}
    for _ in range(SAMPLES.index(name)):
        for position, numbers in sample(outcomes, limit, skip=seen).items():
            seen[position] = seen.get(position, []) + numbers
    return sample(outcomes, limit, skip=seen)


def write(output: Path, sections: list[str]) -> None:
    output.write_text(
        "<!doctype html><meta charset=utf-8><title>Image survey</title>"
        "<style>img{display:block;max-width:900px;width:100%;border:1px solid}</style>"
        "<p>Red boxes are images without readable text. Note for each page: text or numbers "
        "that matter, only a photo or logo, or already written beside the image.</p>"
        + "".join(sections)
    )
    output.chmod(0o600)


def section(name: str, number: int, kind: str, picture: str) -> str:
    return (
        f"<h2>{escape(name)}, page {number}: {escape(kind)}</h2>"
        f'<img src="data:image/jpeg;base64,{escape(picture)}">'
    )


def synthetic(image: str) -> dict[str, Any]:
    problems = []
    sections = []
    for name, expected in EXPECTED.items():
        original = (FIXTURES / f"{name}.pdf").read_bytes()
        answer = ask(image, original, list(range(1, len(expected) + 1)))
        if answer["kinds"] != expected:
            problems.append(f"{name}: {answer['kinds']}")
        sections += [
            section(name, int(number), answer["kinds"][int(number) - 1], picture)
            for number, picture in answer["images"].items()
        ]
    write(FOLDER / "pdf-image-survey-synthetic.html", sections)
    return {"checked": len(EXPECTED), "problems": problems}


def archive(image: str, sample_name: str = "first") -> dict[str, Any]:
    docs, _, files = trial.inputs()
    pdfs = [d for d in docs if d.blocks[0].document_version_id in files]
    outcomes = []
    failed = []
    for position, doc in enumerate(pdfs, 1):
        original = trial.original(doc, *files[doc.blocks[0].document_version_id])
        try:
            outcomes.append(outcome(position, ask(image, original, [])))
        except subprocess.SubprocessError as error:
            failed.append(f"PDF {position}: {type(error).__name__}")
    sections = []
    for position, numbers in nth_sample(outcomes, sample_name).items():
        doc = pdfs[position - 1]
        original = trial.original(doc, *files[doc.blocks[0].document_version_id])
        try:
            answer = ask(image, original, numbers)
        except subprocess.SubprocessError, ValueError:
            failed.append(f"PDF {position}: no review image")
            continue
        sections += [
            section(f"PDF {position}", n, answer["kinds"][n - 1], answer["images"][str(n)])
            for n in numbers
        ]
    suffix = "" if sample_name == "first" else f"-{sample_name}"
    write(FOLDER / f"pdf-image-survey-archive{suffix}.html", sections)
    return {
        "presentations": totals(o for o in outcomes if o.presentation),
        "other_pdfs": totals(o for o in outcomes if not o.presentation),
        "problems": failed,
        "review_pages": len(sections),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--archive", action="store_true")
    parser.add_argument("--sample", choices=SAMPLES, default="first")
    args = parser.parse_args()
    if args.sample != "first" and not args.archive:
        parser.error("--sample needs --archive")
    image = trial.image_id(IMAGE)
    result = archive(image, args.sample) if args.archive else synthetic(image)
    print(json.dumps(result, indent=2))
    if result["problems"]:
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit(f"Image survey stopped ({type(error).__name__}). No retry.")
