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

from scripts.pdf_image_probe import inspect, unread


class Line(NamedTuple):
    """Recognized text with its box as fractions of the displayed page."""

    text: str
    left: float
    top: float
    right: float
    bottom: float
    # The tool's own confidence from 0 to 1.
    confidence: float
    # Outlines of the separate signs in pixels, only for lines with a digit.
    shapes: Sequence[Sequence[int]] = ()


def has_raised_sign(text: str, shapes: Sequence[Sequence[int]]) -> bool:
    """Find a small sign above the baseline of the signs before it.

    Shapes are (left, top, right, bottom) in pixels.
    """
    for shape in shapes:
        left, top, right, bottom = shape
        height, slack = bottom - top, 0.3 * (right - left)
        others = [s for s in shapes if s is not shape and s[3] - s[1] >= 0.7 * height]
        # Parts of a percent sign or of a broken digit lie above each other.
        if any(min(right, s[2]) - max(left, s[0]) > slack for s in shapes if s is not shape):
            continue
        before = sorted((s for s in others if s[2] <= left + slack), key=lambda s: s[2])[-2:]
        # A bracket is taller than the digits after it.
        if not before or (len(before) == 1 and text.startswith(("(", "["))):
            continue
        if all(
            0.4 * (s[3] - s[1]) <= height < 0.8 * (s[3] - s[1])
            and bottom < s[3] - 0.2 * (s[3] - s[1])
            and top <= s[1] + 0.25 * (s[3] - s[1])
            for s in before
        ):
            return True
    return False


def shapes(gray: Any, line: Line) -> list[tuple[int, int, int, int]]:
    """Return the separate signs of one line."""
    cv2: Any = import_module("cv2")
    height, width = gray.shape
    crop = gray[
        max(0, int(line.top * height)) : int(line.bottom * height) + 1,
        max(0, int(line.left * width)) : int(line.right * width) + 1,
    ]
    _, ink = cv2.threshold(crop, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    # Light text on a dark background.
    if ink.mean() > 127:
        ink = 255 - ink
    _, _, stats, _ = cv2.connectedComponentsWithStats(ink)
    return [(int(x), int(y), int(x + w), int(y + h)) for x, y, w, h, _ in stats[1:]]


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
    engine = import_module("rapidocr").RapidOCR(
        params={
            "Global.log_level": "critical",
            "EngineConfig.onnxruntime.intra_op_num_threads": 1,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
    )
    result = engine(image)
    if result.boxes is None or result.txts is None or result.scores is None:
        return []
    cv2: Any = import_module("cv2")
    pixels = import_module("numpy").frombuffer(image, dtype="uint8")
    gray = cv2.imdecode(pixels, cv2.IMREAD_GRAYSCALE)
    lines = []
    for box, text, confidence in zip(result.boxes, result.txts, result.scores, strict=True):
        xs, ys = [float(p[0]) / width for p in box], [float(p[1]) / height for p in box]
        line = Line(text, min(xs), min(ys), max(xs), max(ys), float(confidence))
        if any(sign.isdigit() for sign in text):
            line = line._replace(shapes=shapes(gray, line))
        lines.append(line)
    return lines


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
