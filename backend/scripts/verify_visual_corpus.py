"""Replay B.1 on pinned synthetic inputs. Never open an archive or follow image URLs."""

import json
import re
from collections import Counter
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from selectolax.lexbor import LexborHTMLParser

from investment_research.infrastructure.parsing.pypdf import PypdfDocumentParser
from investment_research.infrastructure.parsing.sec_html import extract_html
from investment_research.modules.processing.contracts import ParserLimits

ROOT = Path(__file__).resolve().parents[2] / "fixtures/p3_1b"
MANIFEST_SHA256 = "c8a31d02cd95d8820ba0fe09800a7bed08c62232e19979ff4eb2e34b83d3905d"


class Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True, strict=True)


class Case(Record):
    id: str = Field(min_length=1)
    question: str = Field(min_length=1)
    value: str | None
    context: tuple[str, ...] = Field(min_length=1)
    layer: Literal["native", "image", "overlap", "unavailable"]


class Surface(Record):
    file: str
    page: int | None = Field(default=None, ge=1)
    kind: Literal["parallel_charts", "footnote", "scan", "mixed", "rotated", "exhibit"]
    regions: dict[str, tuple[str, int, int, int, int]]
    cases: tuple[Case, ...] = Field(min_length=1)


class Corpus(Record):
    id: Literal["p3.1b-visual-v1"]
    classification: Literal["public_synthetic"]
    language: Literal["en"]
    sha256: dict[str, str]
    exhibit: str
    image_order: tuple[str, ...]
    decorative: tuple[str, ...]
    display_size: tuple[int, int]
    surfaces: tuple[Surface, ...]


def checked_bytes(root: Path, name: str, expected: str) -> bytes:
    path = root / name
    if path.name != name or path.is_symlink() or path.stat().st_size > 128_000:
        raise ValueError("Invalid visual fixture path or size")
    data = path.read_bytes()
    if sha256(data).hexdigest() != expected:
        raise ValueError("Visual fixture checksum mismatch")
    return data


def check_regions(surface: Surface, size: tuple[int, int]) -> None:
    width, height = size
    for text, x, y, w, h in surface.regions.values():
        if not (text.strip() and 0 <= x < x + w <= width and 0 <= y < y + h <= height):
            raise ValueError("Invalid reference region")
    used: set[str] = set()
    for case in surface.cases:
        if (case.value is None) != (case.layer == "unavailable"):
            raise ValueError("Only abstention cases can omit the value")
        anchors = case.context if case.value is None else (*case.context, case.value)
        if len(set(anchors)) != len(anchors) or not set(anchors) <= surface.regions.keys():
            raise ValueError("Repeated or missing region in case")
        used.update(anchors)
    if used != surface.regions.keys():
        raise ValueError("Unreferenced region")


def check_text_layer(surface: Surface, text: str) -> int:
    """Check literal availability only. A matching number cannot prove its series."""
    expected_counts: Counter[str] = Counter()
    for case in surface.cases:
        if case.value is None:
            continue
        value = surface.regions[case.value][0]
        expected_counts[value] += int(case.layer in ("native", "overlap"))
    for value, count in expected_counts.items():
        # A longer amount or a changed sign must not pass as a literal match.
        pattern = rf"(?<![\w.+\u2212-]){re.escape(value)}(?!\w|\.\d)"
        if len(re.findall(pattern, text)) != count:
            raise ValueError("Text value count changed")
    if surface.kind == "scan" and text.strip():
        raise ValueError("Unexpected scan text")
    if surface.kind == "footnote" and "$500 1 million" not in text:
        raise ValueError("Footnote separation changed")
    return expected_counts.total()


def verify(root: Path = ROOT) -> dict[str, object]:
    corpus = Corpus.model_validate_json(checked_bytes(root, "visual-v1.json", MANIFEST_SHA256))
    files = {name: checked_bytes(root, name, digest) for name, digest in corpus.sha256.items()}
    pdf = PypdfDocumentParser()
    pages: dict[tuple[str, int | None], str] = {}
    pdfs = {name for name in files if name.endswith(".pdf")}
    for name in sorted(pdfs):
        parsed = pdf.parse(
            BytesIO(files[name]), limits=ParserLimits(max_pages=4, max_extracted_characters=3000)
        )
        for page in parsed.pages:
            pages[name, page.page_number] = page.text

    html = files[corpus.exhibit]
    refs = tuple(node.attributes.get("src") for node in LexborHTMLParser(html).css("img"))
    if refs != corpus.image_order or files.keys() != pdfs | {corpus.exhibit, *corpus.image_order}:
        raise ValueError("Exhibit asset inventory mismatch")
    result = extract_html(html)
    if result.status != "SUCCESS_WITH_WARNINGS" or dict(result.diagnostics.warnings) != {
        "image_omitted": len(refs)
    }:
        raise ValueError("SEC text-only baseline changed")
    exhibit_text = "\n".join(b.text for b in result.blocks)
    images = set(corpus.image_order) - set(corpus.decorative)
    for image in images:
        pages[image, None] = exhibit_text

    case_ids: set[str] = set()
    layers: Counter[str] = Counter()
    available = 0
    for surface in corpus.surfaces:
        check_regions(surface, corpus.display_size)
        key = surface.file, surface.page
        if key not in pages or (surface.kind == "exhibit") != (surface.page is None):
            raise ValueError("Unknown or repeated surface")
        available += check_text_layer(surface, pages.pop(key))
        for case in surface.cases:
            if case.id in case_ids:
                raise ValueError("Repeated case")
            case_ids.add(case.id)
            layers[case.layer] += 1
    if pages:
        raise ValueError("Missing surface")
    return {
        "corpus": corpus.id,
        "pdf_parser": pdf.parser_version,
        "html_parser": result.version,
        "pdf_pages": len(corpus.surfaces) - len(images),
        "exhibit_images": len(images),
        "image_references": len(refs),
        "regions": sum(len(s.regions) for s in corpus.surfaces),
        "cases": len(case_ids),
        "layers": dict(layers),
        "values_in_text": available,
    }


if __name__ == "__main__":
    print(json.dumps(verify(), indent=2))
