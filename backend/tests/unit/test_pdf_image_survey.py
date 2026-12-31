"""Offline rules of the image survey. No Docker, PDF library or archive required."""

import json
from pathlib import Path

import pytest

from scripts import compare_pdf_parsers
from scripts import pdf_image_survey as survey
from scripts.pdf_image_probe import Picture, Sheet, unread
from scripts.pdfium_extractor import Region


def picture(
    digest: str = "chart",
    *,
    width: float = 0.5,
    height: float = 0.5,
    pixels: int = 400,
    words: int = 0,
) -> Picture:
    return Picture(Region(0, 0, width, height), digest, pixels, words)


def sheet(*pictures: Picture, words: int = 50, drawings: int = 0) -> Sheet:
    return Sheet(True, words, drawings, list(pictures))


def kinds(*sheets: Sheet) -> list[str]:
    return [kind for kind, _ in unread(list(sheets))]


def test_pages_are_classified_by_their_unread_images() -> None:
    assert kinds(
        sheet(picture()),
        sheet(picture("scan"), words=0),
        sheet(words=0, drawings=500),
        sheet(words=0),
        sheet(),
    ) == ["image_beside_text", "only_image", "text_as_shapes", "readable", "readable"]


def test_backgrounds_icons_and_repeated_logos_are_ignored() -> None:
    background = picture("background", width=1, height=1, words=50)
    icon = picture("icon", width=0.1, height=0.1)
    thin = picture("line", pixels=3)
    assert kinds(sheet(background), sheet(icon), sheet(thin)) == ["readable"] * 3
    assert kinds(*[sheet(picture("logo"))] * 3) == ["readable"] * 3
    assert kinds(*[sheet(picture("logo"))] * 2) == ["image_beside_text"] * 2


def test_strips_of_one_chart_are_added_up() -> None:
    strips = [picture(f"strip-{i}", width=0.5, height=0.02) for i in range(6)]
    ((kind, regions),) = unread([sheet(*strips)])
    assert (kind, len(regions)) == ("image_beside_text", 6)


def test_sample_is_even_and_limited_to_presentations() -> None:
    outcomes = [
        survey.Outcome(1, True, ["only_image"] * 10),
        survey.Outcome(2, False, ["only_image"] * 10),
        survey.Outcome(3, True, ["readable"] + ["image_beside_text"] * 10),
    ]
    assert survey.sample(outcomes, 4) == {1: [1, 6], 3: [2, 7]}
    assert survey.sample(outcomes[1:2]) == {}
    assert sum(map(len, survey.sample(outcomes, 100).values())) == 20


def test_later_samples_have_only_new_pages() -> None:
    outcomes = [survey.Outcome(1, True, ["only_image"] * 6)]
    first = survey.sample(outcomes, 3)
    assert first == {1: [1, 3, 5]}
    assert survey.sample(outcomes, 3, skip=first) == {1: [2, 4, 6]}
    assert survey.sample(outcomes, 3, skip={1: [1, 2, 3, 4, 5, 6]}) == {}
    assert survey.nth_sample(outcomes, "first", 2) == {1: [1, 4]}
    assert survey.nth_sample(outcomes, "second", 2) == {1: [2, 5]}
    assert survey.nth_sample(outcomes, "third", 2) == {1: [3, 6]}


def test_synthetic_run_reports_unexpected_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def isolated(image: str, body: bytes, mode: str) -> bytes:
        assert (image, mode) == ("image", "images")
        request, _, original = body.partition(b"\n")
        assert original.startswith(b"%PDF")
        pages = json.loads(request)["render"]
        return json.dumps(
            {
                "landscape": 1,
                "kinds": ["only_image"] + ["readable"] * (len(pages) - 1),
                "images": {str(n): "AAAA" for n in pages},
            }
        ).encode()

    monkeypatch.setattr(compare_pdf_parsers, "isolated", isolated)
    monkeypatch.setattr(survey, "FOLDER", tmp_path)
    result = survey.synthetic("image")
    assert [p.split(":")[0] for p in result["problems"]] == ["quarterly", "operations"]
    review = tmp_path / "pdf-image-survey-synthetic.html"
    assert review.read_text().count("<img src=") == 5
    assert review.stat().st_mode & 0o777 == 0o600


def test_totals_separate_presentations_and_keep_failures_out() -> None:
    row = survey.outcome(7, {"landscape": 3, "kinds": ["readable", "only_image", "readable"]})
    assert row.presentation
    assert not survey.outcome(8, {"landscape": 1, "kinds": ["readable"] * 2}).presentation
    assert survey.totals([row]) == {
        "pdfs": 1,
        "pages": 3,
        "unread_pages": {"only_image": 1, "image_beside_text": 0, "text_as_shapes": 0},
        "pdfs_with_unread_pages": 1,
    }
