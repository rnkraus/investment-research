"""No Docker, real archive, database or native PDFium required."""

import json
import subprocess
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import pytest
from pydantic import ValidationError

from investment_research.modules.processing.contracts import ParsedDocument, ParsedPage
from scripts import compare_pdf_parsers as trial
from scripts import pdf_text_probe as probe
from scripts import pdf_weighted_or
from tests.unit.test_compare_pdf_chunking import question, report


def parsed(*pages: str) -> probe.Result:
    return probe.Result(
        document=ParsedDocument(
            pages=tuple(ParsedPage(page_number=i, text=page) for i, page in enumerate(pages, 1))
        ),
        cpu_ms=2,
        separators=0,
        unaligned_pages=0,
    )


def test_rebuild_keeps_physical_pages_offsets_and_independent_runs() -> None:
    doc = report()
    current = trial.rebuild(doc, parsed("  500 MW\n\n capacity", ""))
    preview = trial.rebuild(doc, parsed("", "500 MW"))
    assert [b.start_character for b in current.blocks] == [2, 11]
    assert [b.ordinal for b in current.blocks] == [0, 1]
    assert current.blocks[0].processing_run_id != preview.blocks[0].processing_run_id
    assert trial.available([current], [question("500 MW")]) == {"1A01.1"}
    assert not trial.available([current], [question("500 MW", "capacity")])
    assert not trial.available([preview], [question("500 MW")])
    with pytest.raises(ValueError, match="empty"):
        trial.rebuild(doc, parsed(""))


def test_reject_invalid_probe_results() -> None:
    with pytest.raises(ValidationError):
        parsed("x" * (probe.LIMITS.max_extracted_characters + 1))
    with pytest.raises(ValidationError):
        parsed(*(["x"] * 251))


def test_unaligned_or_rotated_digits_are_preserved() -> None:
    text = SimpleNamespace(get_text_range=lambda: "$5001\r\nnext", count_chars=lambda: 0)
    assert probe.corrected_page(None, text, 0) == ("$5001\r\nnext", 0, 1)
    assert probe.corrected_page(None, text, 90) == ("$5001\r\nnext", 0, 0)


def test_one_original_on_stdin_only_and_no_docker_logs() -> None:
    with patch.object(subprocess, "run") as launch:
        launch.return_value.stdout = parsed("result").model_dump_json().encode()
        trial.parse("image", b"private-original", "pypdf")
    args = launch.call_args.args[0]
    assert {
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--log-driver=none",
        "--pull=never",
        "--user=65532:65532",
    } <= set(args)
    assert "private-original" not in repr(args)
    assert launch.call_args.kwargs["input"] == b"private-original"
    assert launch.call_args.kwargs["stderr"] == subprocess.DEVNULL


def test_local_download_verifies_checksum_and_rejects_redirects() -> None:
    with patch.object(trial, "HTTPConnection") as factory:
        response = factory.return_value.getresponse.return_value.__enter__.return_value
        response.status = 302
        with pytest.raises(ValueError, match="unavailable"):
            trial.original(report(), "0" * 64, 4)
        response.read.assert_not_called()
        response.status = 200
        response.headers.get_content_type.return_value = "application/pdf"
        response.read.return_value = b"data"
        with pytest.raises(ValueError, match="wrong original"):
            trial.original(report(), "0" * 64, 4)
        factory.assert_called_with("127.0.0.1", 3000, timeout=45)


def test_paired_trial_shares_bytes_and_returns_no_text(monkeypatch: pytest.MonkeyPatch) -> None:
    doc = report()
    version = doc.blocks[0].document_version_id
    monkeypatch.setattr(trial, "inputs", lambda: ([doc], [question("500 MW")], {version: ("a", 1)}))
    monkeypatch.setattr(pdf_weighted_or, "prepare", lambda qs: (["sql"], []))
    monkeypatch.setattr(pdf_weighted_or, "rankings", lambda chunks, sql: [([0], 1.0)])
    original = Mock(return_value=b"private")
    monkeypatch.setattr(trial, "original", original)

    def parse(image: str, data: bytes, engine: str) -> probe.Result:
        assert data == b"private"
        return parsed("Capacity 500 MW" if engine == "pypdf" else "Capacity 5001 MW")

    monkeypatch.setattr(trial, "parse", parse)
    results = trial.run("image")
    original.assert_called_once()
    assert results["extraction_lost"] == results["lost_at_10"] == ["1A01.1"]
    assert results["available"] == [1, 0]
    assert "Capacity" not in json.dumps(results)


def test_pdf_nulls_use_real_lexical_normalization_after_splitting() -> None:
    result = parsed("\x00\n\nRevenue\x00grew.")
    (block,) = trial.rebuild(report(), result).blocks
    assert (block.ordinal, block.start_character, block.end_character) == (0, 3, 16)
    assert block.text == "Revenue grew."
    assert probe.Result.model_validate_json(result.model_dump_json(), strict=True) == result


@pytest.mark.parametrize(("raised", "expected"), [(False, "$5001"), (True, "$500 1")])
def test_pdfium_digit_rule_preserves_paragraph_breaks(raised: bool, expected: str) -> None:
    value = "$5001\r\n\r\nNext"
    text = SimpleNamespace(get_text_range=lambda: value, count_chars=lambda: len(value))

    def origin(_: object, i: int, x: Any, y: Any) -> bool:
        import ctypes

        ctypes.cast(x, ctypes.POINTER(ctypes.c_double))[0] = i * 5
        ctypes.cast(y, ctypes.POINTER(ctypes.c_double))[0] = 4 if raised and i == 4 else 0
        return True

    raw = SimpleNamespace(
        FPDFText_GetUnicode=lambda t, i: ord(value[i]),
        FPDFText_GetFontSize=lambda t, i: 7 if i == 4 else 12,
        FPDFText_GetCharOrigin=origin,
    )
    assert probe.corrected_page(raw, text, 0) == (expected + "\r\n\r\nNext", int(raised), 0)
