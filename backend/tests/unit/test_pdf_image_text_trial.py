"""Counting rules of the image text check. No Docker or archive required."""

import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from investment_research.modules.processing.image_text import OcrLine, OcrPage, read_image_text
from investment_research.modules.processing.page_images import ImageSurvey, PageImage, UnreadPage
from investment_research.modules.processing.page_view import PNG_SIGNATURE, PageRegion
from scripts import compare_pdf_parsers, pdf_image_survey
from scripts import pdf_image_text_trial as trial
from scripts.pdf_extractor_trial import FIXTURES

EVERYTHING = PageRegion(left=0, top=0, right=1, bottom=1)


def stored_line(text: str, left: float, row: int) -> list[Any]:
    return [text, left, 0.1 * row, left + 0.01 * len(text), 0.1 * row + 0.05, 0.9, []]


TABLE = [
    stored_line("2026", 0.5, 1),
    stored_line("Revenue", 0.1, 2),
    stored_line("1,234", 0.5, 2),
    stored_line("Costs", 0.1, 3),
    stored_line("900", 0.51, 3),
]


def test_stored_readings_are_counted_against_the_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    small = [line if line[0] != "900" else ["980", *line[1:]] for line in TABLE]
    row = {"page": "PDF 1 page 2", "regions": [[0, 0, 1, 1]], "aspect": 2.0}
    readings = {
        "rapidocr": {"pages": [row | {"lines": TABLE}]},
        "rapidocr-1500": {"pages": [row | {"lines": small}]},
    }
    entry = {"pdf": 1, "page": 2}
    tables = [{"columns": ["2026"], "rows": [["Revenue", "1,234"], ["Costs", "900"]]}]
    for name, content in {
        "ocr": readings,
        "text": {"pages": [entry | {"texts": ["2026 1,234 900"]}]},
        "pdf-table-reference": {"pages": [entry | {"sample": "first", "tables": tables}]},
    }.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(content))
    monkeypatch.setattr(trial, "LOCAL", tmp_path)
    monkeypatch.setattr(trial, "OCR_FILES", {"first": "ocr.json"})
    monkeypatch.setattr(trial, "REFERENCES", {"first": "text.json"})
    result = trial.stored()
    assert result["text"] == {"first": Counter(numbers=3, correct=2, wrong=0, gaps=1)}
    assert result["all tables"] == Counter(values=2, correct=1, unlinked=1)


def test_tools_read_the_synthetic_files_from_start_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    steps = []

    def isolated(image: str, data: bytes, step: str) -> bytes:
        steps.append(step)
        metadata, _, body = data.partition(b"\n")
        request = json.loads(metadata)
        result: ImageSurvey | PageImage | OcrPage
        if step == "survey":
            # Only the scan is reported. The missing chart must show up as a problem.
            scan = body == (FIXTURES / "scan.pdf").read_bytes()
            page = UnreadPage(page_number=1, regions=(EVERYTHING,))
            result = ImageSurvey(page_count=2, pages=(page,) if scan else ())
        elif step == "render":
            size = (4).to_bytes(4, "big") * 2
            result = PageImage(
                page_number=1,
                longest_side=request["longest_side"],
                width=4,
                height=4,
                image_png=PNG_SIGNATURE + b"\x00\x00\x00\rIHDR" + size,
            )
        else:
            result = OcrPage(width=4, height=4, lines=(OcrLine(text="Q3 FY2027", box=EVERYTHING),))
        return result.model_dump_json().encode()

    monkeypatch.setattr(compare_pdf_parsers, "isolated", isolated)
    result = trial.synthetic("image")
    assert result["problems"] == ["operations: unexpected pages"]
    assert result["scan page 1"]["correct"] == 2
    assert "wrong" not in result["scan page 1"]
    assert steps == ["survey", "survey", "survey", "render", "read", "render", "read"]


def test_archive_reports_pages_found_by_one_tool_only(monkeypatch: pytest.MonkeyPatch) -> None:
    version = UUID(int=1)
    doc = SimpleNamespace(blocks=[SimpleNamespace(document_version_id=version)])
    monkeypatch.setattr(compare_pdf_parsers, "inputs", lambda: ([doc], None, {version: ("sum", 4)}))
    monkeypatch.setattr(compare_pdf_parsers, "original", lambda *_: b"%PDF")
    kinds = ["only_image", "readable", "image_beside_text", "text_as_shapes"]
    monkeypatch.setattr(pdf_image_survey, "ask", lambda *_: {"kinds": kinds})
    pages = tuple(UnreadPage(page_number=n, regions=(EVERYTHING,)) for n in (1, 2))
    survey = ImageSurvey(page_count=4, pages=pages).model_dump_json().encode()
    monkeypatch.setattr(compare_pdf_parsers, "isolated", lambda *_: survey)
    assert trial.archive("image") == {
        "pages": Counter(pdfs=1, both=1, only_pymupdf=1, only_pdfium=1),
        "different": ["PDF 1: pages [2, 3]"],
        "problems": [],
    }


def test_stored_lines_outside_the_page_are_clipped() -> None:
    row = {"lines": [["7", -0.1, 0.1, 0.2, 1.1, 0.9, []]]}
    page = trial.reading(row)
    assert (page.width, page.height) == (2_000, 1_125)
    assert read_image_text(page, page, [EVERYTHING]).text == "7"
