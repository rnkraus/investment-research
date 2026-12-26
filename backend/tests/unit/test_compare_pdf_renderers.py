"""Checks for the offline renderer comparison. No native renderer or Docker required."""

from io import BytesIO
from pathlib import Path
from struct import unpack

import pytest

from scripts import compare_pdf_renderers as render
from scripts.verify_visual_corpus import MANIFEST_SHA256, ROOT, Corpus


def test_renderer_scope_matches_b1() -> None:
    assert render.MANIFEST == MANIFEST_SHA256
    manifest = Corpus.model_validate_json((ROOT / "visual-v1.json").read_bytes())
    pdfs = [s for s in manifest.surfaces if s.page is not None]
    assert len(pdfs) == 5
    assert sum(len(s.regions) for s in pdfs) == 34
    assert tuple(n * render.SCALE for n in manifest.display_size) == (render.WIDTH, render.HEIGHT)
    for name in {s.file for s in pdfs}:
        numbers = [s.page for s in pdfs if s.file == name]
        assert numbers == list(range(1, len(numbers) + 1))


@pytest.mark.parametrize(
    "data",
    [b"P5\n1920 1080\n255\n", b"P6\n1080 1920\n255\n", b"P6\n1920 1080\n255\nshort"],
)
def test_reject_grayscale_rotated_or_truncated_frames(data: bytes) -> None:
    with pytest.raises(ValueError, match="Poppler bitmap"):
        list(render.read_ppm(BytesIO(data)))


def test_crop_in_display_coordinates_and_blank_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(render, "WIDTH", 4)
    monkeypatch.setattr(render, "HEIGHT", 4)
    white = b"\xff" * 3
    black = bytes(3)
    rgb = white * 10 + black + white * 5
    (frame,) = render.read_ppm(BytesIO(b"P6\n4 4\n255\n" + rgb))
    empty = render.crop(frame, 0, 0, 1, 1)
    target = render.crop(frame, 1, 1, 1, 1)
    assert not render.has_contrast(empty)
    assert target == [black + white, white * 2]
    assert render.has_contrast(target)
    sheet = render.proof_sheet([empty, target])
    assert sheet.startswith(b"\x89PNG\r\n\x1a\n")
    assert unpack(">II", sheet[16:24]) == (2, 12)


def test_manifest_mismatch_stops_before_rendering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "visual-v1.json").write_text("{}")
    monkeypatch.setattr("sys.argv", ["render.py", "pypdfium2"])
    monkeypatch.setattr("signal.alarm", lambda _: None, raising=False)
    with pytest.raises(ValueError, match=r"Wrong B\.1 manifest"):
        render.main()
