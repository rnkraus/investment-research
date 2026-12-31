"""Public synthetic B.1 controls for future renderers and OCR comparisons."""

from pathlib import Path
from shutil import copytree

import pytest

from scripts.verify_visual_corpus import (
    ROOT,
    Case,
    Surface,
    check_regions,
    check_text_layer,
    verify,
)


def test_visual_text_baseline() -> None:
    report = verify()
    assert report["pdf_pages"] == 5
    assert report["exhibit_images"] == 2
    assert report["image_references"] == 4
    assert report["cases"] == 16
    assert report["regions"] == 44
    assert report["layers"] == {"native": 7, "overlap": 2, "image": 6, "unavailable": 1}
    assert report["values_in_text"] == 9


@pytest.mark.parametrize("filename", ["visual-v1.json", "release.htm", "scan.pdf", "page-2.jpg"])
def test_changed_input_fails_before_parse(tmp_path: Path, filename: str) -> None:
    root = copytree(ROOT, tmp_path / "corpus")
    (root / filename).write_bytes(b"changed")
    with pytest.raises(ValueError, match="checksum"):
        verify(root)


def test_reference_must_fit_the_displayed_page_and_resolve_locally() -> None:
    case = Case(id="a", question="Rate?", value="rate", context=("period",), layer="native")
    page = Surface(
        file="sample.pdf",
        page=1,
        kind="mixed",
        regions={"rate": ("1.0%", 90, 0, 10, 5), "period": ("Q2", 0, 0, 8, 8)},
        cases=(case,),
    )
    check_regions(page, (100, 100))
    with pytest.raises(ValueError, match="Invalid reference region"):
        check_regions(page, (99, 100))
    with pytest.raises(ValueError, match="missing region"):
        check_regions(
            page.model_copy(update={"cases": (case.model_copy(update={"value": "off-page"}),)}),
            (100, 100),
        )


@pytest.mark.parametrize("second", ["", "-123.4", "123.45", "1123.4"])
def test_identical_values_require_separate_occurrences(second: str) -> None:
    page = Surface(
        file="sample.pdf",
        page=1,
        kind="parallel_charts",
        regions={
            "a": ("123.4", 1, 0, 10, 5),
            "b": ("123.4", 22, 0, 10, 5),
            "period": ("Q2", 0, 10, 8, 8),
        },
        cases=tuple(
            Case(
                id=key, question=f"Value of {key}?", value=key, context=("period",), layer="native"
            )
            for key in ("a", "b")
        ),
    )
    assert check_text_layer(page, "123.4 123.4") == 2
    with pytest.raises(ValueError, match="count"):
        check_text_layer(page, f"123.4 {second}")
