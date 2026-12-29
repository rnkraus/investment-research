"""The adapters accept exactly one library version. The manifest must install that one."""

import tomllib
from pathlib import Path

from investment_research.infrastructure.parsing.pdfium import PDFIUM_LIBRARY_VERSION
from investment_research.infrastructure.parsing.rapidocr import RAPIDOCR_VERSION

MANIFEST = tomllib.loads(
    (Path(__file__).resolve().parents[2] / "pyproject.toml").read_text(encoding="utf-8")
)


def test_native_libraries_match_the_versions_of_their_adapters() -> None:
    assert f"pypdfium2=={PDFIUM_LIBRARY_VERSION}" in MANIFEST["project"]["dependencies"]
    assert f"rapidocr=={RAPIDOCR_VERSION}" in MANIFEST["dependency-groups"]["ocr"]


def test_ocr_libraries_stay_out_of_every_other_process() -> None:
    names = {"rapidocr", "onnxruntime", "opencv-python-headless", "numpy", "pillow"}
    others = MANIFEST["project"]["dependencies"] + MANIFEST["dependency-groups"]["dev"]

    assert not [item for item in others if item.split("=")[0].split(">")[0] in names]
    # uv installs only these groups without an explicit request.
    assert MANIFEST["tool"]["uv"].get("default-groups", ["dev"]) == ["dev"]
