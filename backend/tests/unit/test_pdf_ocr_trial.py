"""Offline scoring rules of the OCR comparison. No Docker, OCR tool or archive required."""

import json
import subprocess
from typing import Any

import pytest

from scripts import compare_pdf_parsers
from scripts import pdf_ocr_trial as trial
from scripts.pdf_ocr_probe import tesseract_lines


def page(*texts: str, complete: bool = True) -> trial.Page:
    return trial.Page("page", b"%PDF", "pdf", 1, list(texts), complete)


def answer(*lines: tuple[str, float]) -> dict[str, Any]:
    return {
        "lines": [[text, 0.1, top, 0.2, top + 0.02] for text, top in lines],
        "regions": [[0, 0, 1, 0.5]],
        "seconds": 1.5,
        "peak_mib": 300,
    }


def test_numbers_keep_sign_separator_and_percent() -> None:
    texts = ["(67,227) $476,550 \u221212.5% 12.5% -0.05 pp", "Q2 6-inch (2 of 4)"]
    assert trial.numbers(texts) == {
        "-67,227": 1,
        "476,550": 1,
        "-12.5%": 1,
        "12.5%": 1,
        "-0.05": 1,
        "2": 2,
        "6": 1,
        "4": 1,
    }


def test_a_lost_sign_or_point_is_missing_and_wrong() -> None:
    result = trial.score(page("(67,227) 8.4"), answer(("67,227", 0.1), ("84", 0.2)))
    assert (result["numbers"], result["found"]) == (2, 0)
    assert result["missing"] == ["-67,227", "8.4"]
    assert result["wrong"] == ["67,227", "84"]


def test_repeated_numbers_count_once_each_and_native_text_is_ignored() -> None:
    result = trial.score(page("5.6 5.6"), answer(("5.6", 0.1), ("5.6", 0.8), ("99", 0.8)))
    assert (result["found"], result["missing"], result["wrong"]) == (1, ["5.6"], [])


def test_incomplete_references_do_not_call_other_numbers_wrong() -> None:
    result = trial.score(page("5.6", complete=False), answer(("5.6", 0.8), ("99", 0.8)))
    assert (result["found"], result["wrong"]) == (1, None)


def test_tesseract_table_keeps_words_only() -> None:
    table = (
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num"
        "\tleft\ttop\twidth\theight\tconf\ttext\n"
        "1\t1\t0\t0\t0\t0\t0\t0\t200\t100\t-1\t\n"
        '5\t1\t1\t1\t1\t1\t20\t10\t40\t20\t90\t"8.2\n'
    )
    assert tesseract_lines(table, 200, 100) == [('"8.2', 0.1, 0.1, 0.3, 0.3)]


def test_both_tools_get_the_same_page_and_the_summary_has_no_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = []

    def isolated(image: str, body: bytes, mode: str) -> bytes:
        assert (image, mode) == ("image", "ocr")
        request, _, original = body.partition(b"\n")
        engine = json.loads(request)["engine"]
        seen.append((engine, original))
        if engine == "tesseract":
            raise subprocess.CalledProcessError(1, "docker")
        return json.dumps(answer(("84", 0.1))).encode()

    monkeypatch.setattr(compare_pdf_parsers, "isolated", isolated)
    result = trial.compare("image", [page("8.4")])
    assert seen == [("rapidocr", b"%PDF"), ("tesseract", b"%PDF")]
    assert result["tesseract"]["failed"] == ["page: CalledProcessError"]
    counts = trial.summary(result["rapidocr"])
    assert (counts["numbers"], counts["found"], counts["wrong"]) == (1, 0, 1)
    assert (counts["pages"][0]["missing"], counts["pages"][0]["wrong"]) == (1, 1)


def test_synthetic_pages_cover_scans_and_image_exhibits() -> None:
    pages = trial.synthetic()
    assert len(pages) == 7
    assert {each.kind for each in pages} == {"pdf", "jpeg"}
    assert trial.numbers([text for each in pages for text in each.texts])["-12.5%"] >= 1
