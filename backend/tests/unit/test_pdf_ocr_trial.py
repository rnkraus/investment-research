"""Offline scoring rules of the OCR comparison. No Docker, OCR tool or archive required."""

import json
import subprocess
from typing import Any

import pytest

from scripts import compare_pdf_parsers
from scripts import pdf_ocr_trial as trial
from scripts.pdf_ocr_probe import has_raised_sign, tesseract_lines


def page(*texts: str, complete: bool = True) -> trial.Page:
    return trial.Page("page", b"%PDF", "pdf", 1, list(texts), complete)


def answer(*lines: tuple[str, float]) -> dict[str, Any]:
    return {
        "lines": [[text, 0.1, top, 0.2, top + 0.02, 0.9, []] for text, top in lines],
        "regions": [[0, 0, 1, 0.5]],
        "aspect": 2.0,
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


def test_a_space_before_percent_does_not_change_the_number() -> None:
    texts = ["15.0 %", "0.1\u00a0%", "(2.5 %)", "7.5 8.8 %", "% 3"]
    assert trial.numbers(texts) == {"15.0%": 1, "0.1%": 1, "-2.5%": 1, "7.5": 1, "8.8%": 1, "3": 1}
    assert trial.numbers(["15.0 %"]) == trial.numbers(["15.0%"])
    assert trial.numbers(["15.0 %"]) != trial.numbers(["15.0"])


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


def test_agreement_needs_the_same_number_at_the_same_place_without_a_raised_sign() -> None:
    first = answer(("8.4", 0.1), ("19\u00b18", 0.2), ("5.6", 0.3), ("$5001", 0.4))["lines"]
    second = answer(("8.4", 0.1), ("199,488", 0.2), ("5.6", 0.7), ("$5001 million", 0.4))["lines"]
    assert trial.agreed(first, second, 2.0) == {"8.4": 1, "5001": 1}
    # Both sizes may misread a footnote mark alike. One raised sign is enough to reject it.
    second[3][6] = [*DIGITS, RAISED]
    assert trial.agreed(first, second, 2.0) == {"8.4": 1}


def line(text: str, left: float, right: float, top: float = 0.3) -> list[Any]:
    return [text, left, top, right, top + 0.4, 0.9, []]


def test_parts_of_one_large_number_are_rejected_even_if_both_sizes_agree() -> None:
    parts = [line("$41", 0.05, 0.43), line("5B", 0.431, 0.71)]
    assert trial.agreed(parts, parts, 2.0) == {}
    # One size may read the whole number while the other one splits it.
    assert trial.agreed([line("$41.5B", 0.05, 0.71)], parts, 2.0) == {}


@pytest.mark.parametrize(
    "other",
    [
        line("$", 0.02, 0.099),
        line("7.8", 0.45, 0.6),
        line("7.8", 0.3, 0.5, top=0.71),
    ],
)
def test_neighbors_that_are_not_parts_keep_the_number(other: list[Any]) -> None:
    # A currency sign, a separate column and the next line.
    lines = [line("5B", 0.1, 0.3), other]
    assert trial.agreed(lines, lines, 2.0)["5"] == 1


DIGITS = [(0, 10, 10, 40), (12, 10, 22, 40), (24, 10, 34, 40)]
RAISED = (36, 6, 41, 24)


def test_raised_sign_is_found_after_digits_and_before_a_unit() -> None:
    assert has_raised_sign("5001", [*DIGITS, RAISED])
    small_letters = [(50, 19, 60, 40), (62, 19, 72, 40), (74, 19, 84, 40), (86, 19, 96, 40)]
    assert has_raised_sign("5001 mono", [*DIGITS, RAISED, *small_letters])
    assert has_raised_sign("71", [DIGITS[2], RAISED])


@pytest.mark.parametrize(
    ("text", "extra"),
    [
        ("500,", [(35, 36, 38, 46)]),
        ("500-", [(36, 24, 44, 27)]),
        ("500a", [(36, 19, 46, 40)]),
        ("+500", [(-12, 12, -2, 30)]),
        ("500%", [(38, 10, 56, 40), (36, 10, 44, 24), (50, 26, 58, 40)]),
        # Brackets are taller and lower than digits.
        ("(500)", [(-10, 6, -2, 49), (36, 6, 44, 49)]),
        # Low contrast can break one digit into an upper and a lower part.
        ("5005", [(36, 10, 46, 24), (36, 26, 46, 40)]),
    ],
)
def test_other_signs_are_not_raised(text: str, extra: list[tuple[int, int, int, int]]) -> None:
    assert not has_raised_sign(text, [*DIGITS, *extra])
    assert not has_raised_sign(text, [])


def test_tesseract_table_keeps_words_only() -> None:
    table = (
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num"
        "\tleft\ttop\twidth\theight\tconf\ttext\n"
        "1\t1\t0\t0\t0\t0\t0\t0\t200\t100\t-1\t\n"
        '5\t1\t1\t1\t1\t1\t20\t10\t40\t20\t90\t"8.2\n'
    )
    assert tesseract_lines(table, 200, 100) == [('"8.2', 0.1, 0.1, 0.3, 0.3, 0.9, ())]


def test_both_tools_get_the_same_page_and_the_summary_has_no_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = []

    def isolated(image: str, body: bytes, mode: str) -> bytes:
        assert (image, mode) == ("image", "ocr")
        request, _, original = body.partition(b"\n")
        asked = json.loads(request)
        engine = asked["engine"]
        seen.append((engine, asked["longest_side"], original))
        if engine == "tesseract":
            raise subprocess.CalledProcessError(1, "docker")
        return json.dumps(answer(("84", 0.1))).encode()

    monkeypatch.setattr(compare_pdf_parsers, "isolated", isolated)
    result = trial.compare("image", [page("8.4")])
    assert seen == [
        ("rapidocr", 2_000, b"%PDF"),
        ("rapidocr", 1_500, b"%PDF"),
        ("tesseract", 2_000, b"%PDF"),
    ]
    # The local details keep the evidence for each misread number.
    assert result["rapidocr"]["pages"][0]["lines"] == answer(("84", 0.1))["lines"]
    checked = result["rapidocr-checked"]["pages"][0]
    assert (checked["accepted"], checked["seconds"]) == (["84"], 3.0)
    assert result["tesseract"]["failed"] == ["page: CalledProcessError"]
    counts = trial.summary(result["rapidocr"])
    assert "84" not in json.dumps(counts)
    assert (counts["numbers"], counts["found"], counts["wrong"]) == (1, 0, 1)
    assert (counts["pages"][0]["missing"], counts["pages"][0]["wrong"]) == (1, 1)


def test_new_pages_skip_tesseract_and_count_invented_numbers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def isolated(image: str, body: bytes, mode: str) -> bytes:
        assert json.loads(body.partition(b"\n")[0])["engine"] == "rapidocr"
        return json.dumps(answer(("7", 0.1))).encode()

    monkeypatch.setattr(compare_pdf_parsers, "isolated", isolated)
    result = trial.compare("image", [page()], tesseract=False)
    assert set(result) == {"rapidocr", "rapidocr-1500", "rapidocr-checked"}
    counts = trial.summary(result["rapidocr-checked"])
    assert (counts["numbers"], counts["found"], counts["wrong"]) == (0, 0, 1)


def test_synthetic_pages_cover_scans_and_image_exhibits() -> None:
    pages = trial.synthetic()
    assert len(pages) == 7
    assert {each.kind for each in pages} == {"pdf", "jpeg"}
    assert trial.numbers([text for each in pages for text in each.texts])["-12.5%"] >= 1
