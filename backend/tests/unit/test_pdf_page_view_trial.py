"""Offline check of the page view report. No Docker, PDFium or archive required."""

import subprocess
from pathlib import Path

import pytest

from investment_research.modules.processing.page_view import (
    PNG_SIGNATURE,
    PageRegion,
    PageView,
    PageViewRequest,
)
from scripts import compare_pdf_parsers
from scripts import pdf_page_view_trial as trial

IMAGE = PNG_SIGNATURE + b"\x00\x00\x00\rIHDR" + (b"\x00\x00\x00\x01" * 2)


def answer(*regions: PageRegion) -> bytes:
    view = PageView(
        page_number=1,
        width=1,
        height=1,
        passage="LOCATED" if regions else "NOT_FOUND",
        regions=regions,
        image_png=IMAGE,
    )
    return view.model_dump_json().encode()


def test_report_counts_failures_and_misplaced_marks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Reference box of "605.5" on the 960 by 540 slide.
    right = PageRegion(left=326 / 960, top=224 / 540, right=382 / 960, bottom=245 / 540)
    wrong = PageRegion(left=0, top=0, right=0.05, bottom=0.05)
    answers = iter((answer(right), answer(wrong), answer(), None))
    bodies = []

    def isolated(image: str, body: bytes, mode: str) -> bytes:
        assert (image, mode) == ("image", "view")
        bodies.append(body)
        result = next(answers)
        if result is None:
            raise subprocess.CalledProcessError(134, "docker")
        return result

    monkeypatch.setattr(compare_pdf_parsers, "isolated", isolated)
    checks = [
        trial.Check(name, b"%PDF", 1, "<b>605.5", "LOCATED", "1:cash-2")
        for name in ("good", "misplaced", "missing", "crash")
    ]
    output = tmp_path / "review.html"
    result = trial.report("image", checks, output)
    assert result["outcomes"] == {"LOCATED": 2, "NOT_FOUND": 1, "FAILED": 1}
    assert result["problems"] == [
        "misplaced: LOCATED",
        "missing: NOT_FOUND",
        "crash: CalledProcessError",
    ]
    metadata, _, content = bodies[0].partition(b"\n")
    request = PageViewRequest.model_validate_json(metadata)
    assert content == b"<b>605.5%PDF"
    assert (request.passage_bytes, request.original_bytes) == (8, 4)
    page = output.read_text()
    assert "<b>605.5" not in page
    assert page.count("<i style=") == 2


def test_synthetic_checks_cover_every_outcome() -> None:
    checks = trial.synthetic()
    assert {c.expected for c in checks} == {"LOCATED", "AMBIGUOUS", "NOT_FOUND"}
    assert all(c.original.startswith(b"%PDF") for c in checks)
