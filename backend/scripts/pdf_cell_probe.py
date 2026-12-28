"""Collect words, drawn lines and table cells of one page. Runs offline in the test image.

The trial on the host links the numbers. PyMuPDF serves as a benchmark only: its license
does not fit the application.
"""

import ctypes
import json
import sys
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from contextlib import redirect_stdout
from importlib import import_module
from io import BytesIO
from itertools import pairwise
from time import perf_counter
from typing import Any

from investment_research.infrastructure.parsing.pdfium import open_pdf, read_page
from investment_research.infrastructure.parsing.pdfium_text import PageText, highlight
from scripts.pdf_ocr_probe import peak_mib

MAX_CHARACTERS = 200_000
MAX_FORM_DEPTH = 5
# A drawn line may be a very thin rectangle. Both limits are in points.
MAX_THICKNESS = 3.0
MIN_LENGTH = 5.0
SAME_EDGE = 1.0
GRID = 1_000_000
METHODS = ("pdfplumber-lines", "pdfplumber-text", "pymupdf-lines", "pymupdf-text")

type Box = tuple[float, float, float, float]
type Matrix = tuple[float, float, float, float, float, float]
IDENTITY: Matrix = (1, 0, 0, 1, 0, 0)


def words_of(page: PageText) -> list[list[Any]]:
    """Split the page text at whitespace. Skip a word without exactly one place."""
    words = []
    start = None
    for i, char in enumerate(f"{page.text}\n"):
        if not char.isspace():
            start = i if start is None else start
        elif start is not None:
            regions = highlight(page, start, i)
            if len(regions) == 1:
                words.append([page.text[start:i], *regions[0]])
            start = None
    return words


def combine(inner: Matrix, outer: Matrix) -> Matrix:
    a, b, c, d, e, f = inner
    g, h, i, j, k, m = outer
    return (
        a * g + b * i,
        a * h + b * j,
        c * g + d * i,
        c * h + d * j,
        e * g + f * i + k,
        e * h + f * j + m,
    )


def matrix_of(raw: Any, item: Any) -> Matrix:
    found = raw.FS_MATRIX()
    if not raw.FPDFPageObj_GetMatrix(item, ctypes.byref(found)):
        return IDENTITY
    return (found.a, found.b, found.c, found.d, found.e, found.f)


def paths(raw: Any, page: Any) -> Iterator[tuple[Any, Matrix]]:
    """Yield visible paths, also inside nested forms."""
    count = raw.FPDFPage_CountObjects(page)
    waiting = [(raw.FPDFPage_GetObject(page, i), IDENTITY, 0) for i in range(count)]
    while waiting:
        item, outer, depth = waiting.pop()
        kind = raw.FPDFPageObj_GetType(item)
        if kind not in (raw.FPDF_PAGEOBJ_PATH, raw.FPDF_PAGEOBJ_FORM):
            continue
        matrix = combine(matrix_of(raw, item), outer)
        if kind == raw.FPDF_PAGEOBJ_FORM:
            if depth < MAX_FORM_DEPTH:
                waiting += [
                    (raw.FPDFFormObj_GetObject(item, i), matrix, depth + 1)
                    for i in range(raw.FPDFFormObj_CountObjects(item))
                ]
            continue
        fill, stroke = ctypes.c_int(), ctypes.c_int()
        raw.FPDFPath_GetDrawMode(item, ctypes.byref(fill), ctypes.byref(stroke))
        if fill.value or stroke.value:
            yield item, matrix


def horizontal_lines(raw: Any, page: Any) -> list[Box]:
    """Return thin, wide shapes as fractions of the displayed page."""
    found: list[Box] = []

    def add(points: list[tuple[float, float]]) -> None:
        if len(points) < 2:
            return
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        if max(ys) - min(ys) > MAX_THICKNESS or max(xs) - min(xs) < MIN_LENGTH:
            return
        corners = []
        for x, y in ((min(xs), max(ys)), (max(xs), min(ys))):
            across, down = ctypes.c_int(), ctypes.c_int()
            if not raw.FPDF_PageToDevice(
                page, 0, 0, GRID, GRID, 0, x, y, ctypes.byref(across), ctypes.byref(down)
            ):
                return
            corners.append((across.value / GRID, down.value / GRID))
        (left, top), (right, bottom) = corners
        found.append((left, top, right, bottom))

    for item, (a, b, c, d, e, f) in paths(raw, page):
        points: list[tuple[float, float]] = []
        for i in range(raw.FPDFPath_CountSegments(item)):
            segment = raw.FPDFPath_GetPathSegment(item, i)
            x, y = ctypes.c_float(), ctypes.c_float()
            if not raw.FPDFPathSegment_GetPoint(segment, ctypes.byref(x), ctypes.byref(y)):
                continue
            if raw.FPDFPathSegment_GetType(segment) == raw.FPDF_SEGMENT_MOVETO:
                add(points)
                points = []
            points.append((a * x.value + c * y.value + e, b * x.value + d * y.value + f))
        add(points)
    return found


def edges(values: Sequence[float]) -> list[float]:
    """Join positions that differ by less than one point."""
    kept: list[float] = []
    for value in sorted(values):
        if not kept or value - kept[-1] > SAME_EDGE:
            kept.append(value)
    return kept


def gridded(boxes: Sequence[Box], frame: Box) -> list[list[float]]:
    """Derive row and column spans from cell boxes. Return them as page fractions."""
    tops, lefts = edges([box[1] for box in boxes]), edges([box[0] for box in boxes])

    def span(starts: list[float], first: float, last: float) -> tuple[int, int]:
        begin = bisect_right(starts, first + SAME_EDGE) - 1
        return begin, max(begin, bisect_right(starts, last - SAME_EDGE) - 1)

    width, height = frame[2] - frame[0], frame[3] - frame[1]
    return [
        [
            (left - frame[0]) / width,
            (top - frame[1]) / height,
            (right - frame[0]) / width,
            (bottom - frame[1]) / height,
            *span(tops, top, bottom),
            *span(lefts, left, right),
        ]
        for left, top, right, bottom in boxes
    ]


def pdfplumber_tables(page: Any, strategy: str) -> list[list[list[float]]]:
    settings = {"vertical_strategy": strategy, "horizontal_strategy": strategy}
    return [
        gridded([tuple(cell) for cell in table.cells], tuple(page.cropbox))
        for table in page.find_tables(table_settings=settings)
        if table.cells
    ]


def pymupdf_tables(page: Any, strategy: str) -> list[list[list[float]]]:
    tables = []
    for table in page.find_tables(strategy=strategy).tables:
        boxes = [tuple(cell) for cell in table.cells if cell]
        if table.header and table.header.external:
            # The tool may find the heading above the drawn table.
            boxes += [tuple(cell) for cell in table.header.cells if cell]
        if boxes:
            tables.append(gridded(boxes, tuple(page.rect)))
    return tables


def collect(data: bytes, number: int) -> dict[str, Any]:
    with open_pdf(data, max_pages=250) as (raw, pdf):
        page = pdf[number - 1]
        try:
            width, height = page.get_size()
            started = perf_counter()
            words = words_of(read_page(raw, page, max_characters=MAX_CHARACTERS))
            lines = horizontal_lines(raw, page)
            seconds = {"position": round(perf_counter() - started, 2)}
        finally:
            page.close()
    tables: dict[str, Any] = {}
    failed: dict[str, str] = {}
    plumber = import_module("pdfplumber").open(BytesIO(data), pages=[number])
    document = import_module("pymupdf").open(stream=data, filetype="pdf")
    # Libraries may print hints to the output pipe.
    with plumber, document, redirect_stdout(sys.stderr):
        for method in METHODS:
            library, _, strategy = method.partition("-")
            started = perf_counter()
            try:
                if library == "pdfplumber":
                    tables[method] = pdfplumber_tables(plumber.pages[0], strategy)
                else:
                    tables[method] = pymupdf_tables(document[number - 1], strategy)
            except Exception as error:
                failed[method] = type(error).__name__
            seconds[method] = round(perf_counter() - started, 2)
    return {
        "words": words,
        "lines": lines,
        "aspect": width / height,
        "tables": tables,
        "failed": failed,
        "seconds": seconds,
    }


def find_cells(max_bytes: int) -> None:
    """Emit the content of the one requested page to a private pipe."""
    number = json.loads(sys.stdin.buffer.readline(1_000))["page"]
    data = sys.stdin.buffer.read(max_bytes + 1)
    if not 0 < len(data) <= max_bytes:
        raise ValueError("invalid cell request")
    print(json.dumps(collect(data, number) | {"peak_mib": peak_mib()}))


def self_check() -> None:
    """Read a drawn table. The image build runs this, so a changed interface stops it."""
    pdf: Any = import_module("pymupdf").open()
    page = pdf.new_page()
    rows = [("Item", "2026", "2025"), ("Revenue", "10", "20"), ("Cost", "3", "4")]
    across, down = (100, 200, 300, 400), (100, 120, 140, 160)
    for y in down:
        page.draw_line((across[0], y), (across[-1], y))
    for x in across:
        page.draw_line((x, down[0]), (x, down[-1]))
    for row, (top, _) in zip(rows, pairwise(down), strict=True):
        for text, left in zip(row, across[:-1], strict=True):
            page.insert_text((left + 10, top + 14), text)
    found = collect(pdf.tobytes(), 1)
    if (
        [word[0] for word in found["words"]] != [text for row in rows for text in row]
        or len(found["lines"]) != len(down)
        or found["failed"]
        or any(len(found["tables"][f"{tool}-lines"]) != 1 for tool in ("pdfplumber", "pymupdf"))
        or any(len(found["tables"][f"{tool}-lines"][0]) != 9 for tool in ("pdfplumber", "pymupdf"))
    ):
        raise RuntimeError("the page was not read as drawn")


if __name__ == "__main__":
    self_check()
