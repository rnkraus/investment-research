"""Read one page image with one OCR tool. Runs offline in the OCR test image."""

import csv
import io
import json
import subprocess
import sys
from collections.abc import Sequence
from contextlib import redirect_stdout
from importlib import import_module
from pathlib import Path
from resource import RUSAGE_CHILDREN, getrusage
from time import perf_counter
from typing import Any, NamedTuple

from investment_research.infrastructure.parsing.rapidocr import read_image
from investment_research.modules.processing.image_text import OcrRequest
from scripts.pdf_image_probe import inspect, unread


class Line(NamedTuple):
    """Recognized text with its box as fractions of the displayed page."""

    text: str
    left: float
    top: float
    right: float
    bottom: float
    # The tool's own confidence from 0 to 1. The adapter of RapidOCR does not report it.
    confidence: float | None
    # Outlines of the separate signs in pixels, only for lines with a digit.
    shapes: Sequence[Sequence[int]] = ()


def tesseract_lines(table: str, width: int, height: int) -> list[Line]:
    """Read the word rows of Tesseract's TSV output."""
    lines = []
    for row in csv.DictReader(io.StringIO(table), delimiter="\t", quoting=csv.QUOTE_NONE):
        text = (row["text"] or "").strip()
        if row["level"] != "5" or not text:
            continue
        left, top = int(row["left"]), int(row["top"])
        right, bottom = left + int(row["width"]), top + int(row["height"])
        confidence = float(row["conf"]) / 100
        lines.append(
            Line(text, left / width, top / height, right / width, bottom / height, confidence)
        )
    return lines


def tesseract(image: bytes, width: int, height: int) -> list[Line]:
    # Mode 11 finds scattered text, which fits slides better than one text column.
    command = ["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "11", "tsv"]
    done = subprocess.run(command, input=image, capture_output=True, timeout=35, check=True)
    return tesseract_lines(done.stdout.decode(), width, height)


def rapidocr(image: bytes, width: int, height: int) -> list[Line]:
    """Use the adapter of the application, so that the trial tests it."""
    page = read_image(image, OcrRequest(width=width, height=height, image_bytes=len(image)))
    return [
        Line(
            line.text,
            line.box.left,
            line.box.top,
            line.box.right,
            line.box.bottom,
            None,
            line.signs,
        )
        for line in page.lines
    ]


ENGINES = {"rapidocr": rapidocr, "tesseract": tesseract}


def peak_mib() -> int:
    """Return the largest single process. Tesseract runs as a child."""
    own = Path("/proc/self/status").read_text().split("VmHWM:")[1].split()[0]
    return round(max(int(own), getrusage(RUSAGE_CHILDREN).ru_maxrss) / 1024)


def recognize(max_bytes: int) -> None:
    """Read the whole page and report the image regions without native text."""
    request = json.loads(sys.stdin.buffer.readline(1_000))
    data = sys.stdin.buffer.read(max_bytes + 1)
    if not 0 < len(data) <= max_bytes:
        raise ValueError("invalid OCR request")
    module: Any = import_module("pymupdf")
    index = request["page"] - 1
    with module.open(stream=data, filetype=request["type"]) as document:
        page = document[index]
        scale = request["longest_side"] / max(page.rect.width, page.rect.height)
        pixmap = page.get_pixmap(matrix=module.Matrix(scale, scale), alpha=False)
        width, height, image = pixmap.width, pixmap.height, pixmap.tobytes("png")
        # Repeated logos can only be recognized with all pages.
        regions = unread([inspect(module, each) for each in document])[index][1]
    started = perf_counter()
    # Libraries may log to the output pipe.
    with redirect_stdout(sys.stderr):
        lines = ENGINES[request["engine"]](image, width, height)
    seconds = round(perf_counter() - started, 2)
    print(
        json.dumps(
            {
                "lines": lines,
                "regions": regions,
                "aspect": width / height,
                "seconds": seconds,
                "peak_mib": peak_mib(),
            }
        )
    )
