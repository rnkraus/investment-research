"""Offline checks for the native PDF comparison and its independent references."""

import json

import pytest
from pypdf import PdfReader
from pypdf.generic import IndirectObject, StreamObject

from scripts import compare_pdf_text as trial
from scripts.pdf_financial_fixtures import CASES, financial_pdf
from scripts.verify_visual_corpus import ROOT


def test_financial_controls_have_indirect_streams() -> None:
    for operations, _ in CASES.values():
        page = PdfReader(financial_pdf(operations), strict=True).pages[0]
        assert isinstance(page.raw_get("/Contents"), IndirectObject)
        stream = page["/Contents"]
        assert isinstance(stream, StreamObject)
        assert stream.get_data() == operations.encode("ascii")


def test_baseline_uses_the_scan_by_kind_and_counts_only_pdf_targets() -> None:
    manifest = json.loads((ROOT / "visual-v1.json").read_bytes())
    surfaces = [s for s in manifest["surfaces"] if "page" in s]
    pages = []
    for name in dict.fromkeys(s["file"] for s in surfaces):
        pages.extend(trial.pypdf((ROOT / name).read_bytes()))
    report = trial.score(surfaces, pages, {})
    assert report["scan_empty"] is True
    assert report["merged_target"] is False
    assert report["visible_values"] == 8
    assert report["native_regions"] is None
    assert sum(len(s["regions"]) for s in surfaces if s["kind"] not in ("scan", "mixed")) == 23


def test_value_count_excludes_fused_digits_sign_changes_and_reused_hits() -> None:
    assert trial.value_matches("$5001 -12.5% 638.8", ["$500", "12.5%", "638.8", "638.8"]) == 1
    assert trial.value_matches("$500 1 million", ["$500"]) == 1


def test_geometry_needs_same_words_and_half_overlap_without_reuse() -> None:
    words = (trial.Word("Q1", (0, 0, 10, 10)), trial.Word("FY27", (10, 0, 20, 10)))
    match = ["Q1 FY27", 0, 0, 40, 10]
    assert len(trial.location_misses(words, {"a": match, "b": match})) == 1
    assert trial.location_misses(words, {"a": ["Q1 FY27", 0, 0, 41, 10]}) == {"a": 0.488}
    assert trial.location_misses(words, {"a": ["Q2 FY27", 0, 0, 20, 10]}) == {"a": None}


def test_repeated_values_are_assigned_to_their_own_chart() -> None:
    regions = {"left": ["638.8", 10, 0, 40, 10], "right": ["638.8", 150, 0, 40, 10]}
    left = trial.Word("638.8", (10, 0, 50, 10))
    right = trial.Word("638.8", (150, 0, 190, 10))
    assert trial.location_misses((right, left), regions) == {}
    assert trial.location_misses((left, left), regions) == {"right": 0.0}


def test_pdfium_maps_bottom_left_to_the_display_after_rotation() -> None:
    assert trial.display_box((10, 20, 30, 40), 0, 540) == (10, 500, 30, 520)
    assert trial.display_box((10, 20, 30, 40), 90, 540) == (20, 10, 40, 30)
    with pytest.raises(ValueError):
        trial.display_box((10, 20, 30, 40), 180, 540)
