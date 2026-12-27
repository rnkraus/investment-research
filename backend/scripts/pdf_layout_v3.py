"""B.2.2n. Offline PDFium text and block trial. No archive, provider or index access."""

import argparse
import json
import re
import sys
from hashlib import sha256

from investment_research.infrastructure.parsing.media import block_ranges
from scripts.pdf_diagnostics import read
from scripts.pdf_layout_trial import OUTPUT, Capture, validate_pages
from scripts.pdf_parser_audit import CAPTURE, RECORDS
from scripts.pdf_text_probe import Result

__all__ = ["block_ranges", "refine", "restore_paragraphs"]

_SPACE = re.compile(r"\s+")


def _gaps(text: str) -> dict[int, str]:
    """Index whitespace by the number of visible characters before it."""
    gaps = {}
    visible = cursor = 0
    for match in _SPACE.finditer(text):
        visible += match.start() - cursor
        cursor = match.end()
        gaps[visible] = match.group()
    return gaps


def restore_paragraphs(raised: str, layout: str) -> str:
    """Keep the v2 word and hyphen repairs, but only the blank lines PDFium itself reported."""
    original = _gaps(raised)
    pieces = []
    visible = cursor = 0
    for match in _SPACE.finditer(layout):
        visible += match.start() - cursor
        pieces.append(layout[cursor : match.start()])
        cursor = match.end()
        space = match.group()
        if space.count("\n") > 1 and original.get(visible, "").count("\n") < 2:
            space = "\n"
        pieces.append(space)
    return "".join([*pieces, layout[cursor:]])


def refine(raised: Result, layout: Result) -> Result:
    pages = tuple(
        new.model_copy(update={"text": restore_paragraphs(old.text, new.text)})
        for old, new in zip(raised.document.pages, layout.document.pages, strict=True)
    )
    result = layout.model_copy(
        update={"document": layout.document.model_copy(update={"pages": pages})}
    )
    validate_pages(raised, result)
    return result


def check(layout_digest: str) -> dict[str, int]:
    data = read(OUTPUT)
    if sha256(data).hexdigest() != layout_digest:
        raise ValueError("changed layout")
    capture = Capture.model_validate_json(data)
    base = read(CAPTURE)
    if sha256(base).hexdigest() != capture.base:
        raise ValueError("different capture")
    counts = {"pdfs": 0, "pages": 0, "blocks": 0, "largest_block": 0}
    for record in RECORDS.validate_json(base):
        if not record.outputs:
            continue
        result = refine(
            record.outputs["pdfium"], capture.results.pop(record.archived[0].document_version_id)
        )
        counts["pdfs"] += 1
        for page in result.document.pages:
            ranges = block_ranges(page.text)
            joined = "".join(page.text[a:b] for a, b in ranges)
            if "".join(joined.split()) != "".join(page.text.split()):
                raise ValueError("incomplete blocks")
            counts["pages"] += 1
            counts["blocks"] += len(ranges)
            counts["largest_block"] = max([counts["largest_block"], *(b - a for a, b in ranges)])
    if capture.results:
        raise ValueError("unpaired layout")
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("layout_digest")
    try:
        print(json.dumps(check(parser.parse_args().layout_digest), indent=2))
    except Exception as error:
        sys.exit(f"Layout check stopped ({type(error).__name__}).")
