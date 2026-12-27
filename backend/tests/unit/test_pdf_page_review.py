"""Check numeric review rules and position comparison without native parsers."""

from collections import Counter

import pytest

from scripts import pdf_page_proof as proof
from scripts import pdf_page_review as review
from scripts.pdfium_extractor import PageText, Region


@pytest.mark.parametrize(
    ("old", "new", "values"),
    [
        ("Loss (0.4) 12%", "Loss (0.4) 12 %", []),
        ("38.260.1", "60.1 38.2", []),
        ("Total 2233", "Total 23", ["23"]),
        ("Total 1,234", "Total 234", ["234"]),
        ("Change -3.4", "Change 3.4", ["3.4"]),
        ("Change (3.4)", "Change 3.4", ["3.4"]),
        ("Price $16.6", "Price 16.6", ["16.6"]),
        ("2025", "2025 %", ["2025"]),
        ("Range $195-$205", "Range $195\u2011$205", []),
    ],
)
def test_changed_values_signs_and_units_need_review(old: str, new: str, values: list[str]) -> None:
    assert review.numeric_review(old, new)[1] == values


def page(text: str, box: Region) -> PageText:
    return PageText(
        text, tuple(range(len(text))), dict.fromkeys(range(len(text)), box), 0, 0, Counter()
    )


def test_positions_compare_only_unique_words_and_reject_a_shift() -> None:
    result = page("$500", Region(0.1, 0.1, 0.2, 0.12))
    good = proof.Word("$500", (0.1, 0.09, 0.2, 0.13))

    def outcomes(*words: proof.Word) -> list[bool]:
        return [ok for _, _, ok in proof.compare(result, list(words))]

    assert outcomes(good) == [True]
    assert outcomes(good._replace(box=(0.3, 0.09, 0.4, 0.13))) == [False]
    assert outcomes(good._replace(box=(0.1, 0.09, 0.4, 0.13))) == [False]
    # Sideways text is measured along its reading direction.
    assert outcomes(good._replace(box=(0.1, 0.09, 0.4, 0.13), sideways=True)) == [False]
    assert outcomes(good._replace(box=(0.1, 0.1, 0.4, 0.12), sideways=True)) == [True]
    assert outcomes(good, good) == []
    assert outcomes(good._replace(text="$5")) == []
