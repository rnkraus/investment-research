"""Synthetic geometry controls. No native libraries, providers or archive access."""

from collections import Counter
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pytest

from scripts import pdf_layout_trial as trial
from scripts import pdf_parser_audit as review
from scripts.pdf_layout_trial import compare_spacing, validate_pages
from scripts.pdfium_layout import Box, refine, spacing
from tests.unit.test_compare_pdf_parsers import parsed
from tests.unit.test_pdf_parser_audit import record


def box(x: float, y: float = 0) -> Box:
    return Box(x, y, x + 5, y + 10)


def test_relative_gap_breaks_fused_words_and_keeps_uniform_tracking_and_numbers() -> None:
    def lookup(i: int) -> Box:
        return box(5 * i + (1.6 if i >= 3 else 0))

    counts: Counter[str] = Counter()
    for before, after in [
        ("Netloss", "Net loss"),
        ("Net(loss)", "Net (loss)"),
        ("-$500", "-$500"),
        ("10.25%", "10.25%"),
    ]:
        assert spacing(before, lookup, bool, bool, counts, []) == after
    assert counts == {"gap": 2}
    assert spacing("ITEM", lambda i: box(7 * i), bool, bool, counts, []) == "ITEM"


def test_only_generated_space_at_touching_boxes_can_be_removed() -> None:
    boxes = {0: box(0), 2: box(5)}
    assert spacing("a b", boxes.get, lambda i: False, bool, Counter(), []) == "a b"
    assert spacing("a b", boxes.get, lambda i: True, bool, Counter(), []) == "ab"
    boxes[2] = box(7)
    assert spacing("a b", boxes.get, bool, bool, Counter(), []) == "a b"


def test_hyphen_requires_both_native_flag_and_line_step() -> None:
    boxes = {0: box(40, 20), 2: box(5)}
    value = "a\ufffeb"
    assert spacing(value, boxes.get, bool, bool, Counter(), []) == "a-\nb"
    assert spacing(value, boxes.get, bool, lambda i: False, Counter(), []) == value
    assert spacing("a\ufffe2", boxes.get, bool, bool, Counter(), []) == "a\ufffe2"
    boxes[2] = box(55, 20)
    assert spacing(value, boxes.get, bool, bool, Counter(), []) == value


def test_paragraph_requires_sentence_and_vertical_space_and_preserves_raised_digit() -> None:
    boxes = {1: box(40, 20), 4: box(5)}
    assert spacing("A.\r\nB 501", boxes.get, bool, bool, Counter(), [8]) == "A.\r\n\nB 50 1"
    boxes[4] = box(5, 10)
    assert spacing("A.\r\nB", boxes.get, bool, bool, Counter(), []) == "A.\r\nB"


def test_index_drift_preserves_existing_raised_digit_rule() -> None:
    raw = SimpleNamespace(FPDFText_GetUnicode=lambda t, i: 0)
    counts: Counter[str] = Counter()
    assert refine(raw, None, "$5001", counts, [4]) == "$500 1"
    assert counts == {"drift": 1}


def test_replay_rejects_number_changes_and_nonspacing_edits() -> None:
    validate_pages(parsed("Netloss"), parsed("Net loss"))
    for altered in ("5001", "50 01", "500"):
        with pytest.raises(ValueError):
            validate_pages(parsed("500 1"), parsed(altered))
    with pytest.raises(ValueError):
        validate_pages(parsed("Net"), parsed("New"))


def test_spacing_comparison_requires_unique_reference_context() -> None:
    left, right = "experimental", "measurements"
    fused, spaced = left + right, left + " " + right
    assert compare_spacing(fused, spaced, spaced) == {"added_agree": 1}
    assert compare_spacing(fused, spaced, fused) == {"added_disagree": 1}
    assert compare_spacing(fused, spaced, fused + spaced) == {"added_unresolved": 1}
    assert compare_spacing(spaced, fused, fused) == {"removed_agree": 1}
    assert compare_spacing(left + "\ufffe" + right, left + "-\n" + right, left + "- " + right) == {
        "hyphen_agree": 1
    }


def test_layout_replay_requires_capture_digest_and_paired_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = record("Net loss", "Netloss", [])
    version = source.archived[0].document_version_id
    data = trial.Capture(
        base="a" * 64, profile="pdfium-layout-v2", results={version: parsed("Net loss")}
    )
    monkeypatch.setattr(trial, "read", lambda path: data.model_dump_json().encode())
    monkeypatch.setattr(review, "load", lambda digest: ([source], []))
    digest = sha256(data.model_dump_json().encode()).hexdigest()
    records, _ = trial.load(digest)
    assert records[0].outputs["layout"] == data.results[version]
    data.results[uuid4()] = parsed("Extra")
    with pytest.raises(ValueError, match="changed layout"):
        trial.load(digest)
    with pytest.raises(ValueError, match="unpaired layout"):
        trial.load(sha256(data.model_dump_json().encode()).hexdigest())
