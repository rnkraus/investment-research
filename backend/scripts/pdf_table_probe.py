"""Find the cell grid of table images with one tool. Runs offline in a table test image.

The tools return positions only. The trial on the host places the stored OCR text.
"""

import json
import sys
from collections.abc import Callable, Sequence
from contextlib import redirect_stdout
from importlib import import_module
from importlib.util import find_spec
from time import perf_counter
from typing import Any, NamedTuple

from scripts.pdf_ocr_probe import peak_mib

# Checked by the Dockerfile against the hash that RapidTable publishes.
MODEL = "/opt/models/slanet-plus.onnx"


class Cell(NamedTuple):
    """One cell. Last row and column are included, so a plain cell starts where it ends."""

    left: float
    top: float
    right: float
    bottom: float
    first_row: int
    last_row: int
    first_column: int
    last_column: int


def merged(rows: Sequence[Sequence[Sequence[int]]]) -> list[Cell]:
    """Join grid positions with the same box, which is how img2table repeats a merged cell."""
    found: dict[tuple[int, ...], list[tuple[int, int]]] = {}
    for row, boxes in enumerate(rows):
        for column, box in enumerate(boxes):
            found.setdefault(tuple(box), []).append((row, column))
    cells = []
    for (left, top, right, bottom), places in found.items():
        in_rows, in_columns = [p[0] for p in places], [p[1] for p in places]
        spans = min(in_rows), max(in_rows), min(in_columns), max(in_columns)
        cells.append(Cell(left, top, right, bottom, *spans))
    return cells


def img2table(image: Any) -> list[list[Cell]]:
    png = import_module("cv2").imencode(".png", image)[1].tobytes()
    document = import_module("img2table.document").Image(src=png)
    # The tables have no vertical lines.
    tables = document.extract_tables(borderless_tables=True)
    return [
        merged(
            [
                [(cell.bbox.x1, cell.bbox.y1, cell.bbox.x2, cell.bbox.y2) for cell in row]
                for row in table.content.values()
            ]
        )
        for table in tables
    ]


def paired(boxes: Sequence[Sequence[float]], places: Sequence[Sequence[int]]) -> list[Cell]:
    """Combine RapidTable boxes, given as two or four corners, with their grid positions."""
    if len(boxes) != len(places):
        # The tool drops empty boxes, so the remaining ones have no safe position.
        raise ValueError("boxes and grid positions differ")
    cells = []
    for box, (first_row, last_row, first_column, last_column) in zip(boxes, places, strict=True):
        xs, ys = [float(x) for x in box[0::2]], [float(y) for y in box[1::2]]
        spans = int(first_row), int(last_row), int(first_column), int(last_column)
        cells.append(Cell(min(xs), min(ys), max(xs), max(ys), *spans))
    return cells


def rapidtable(image: Any) -> list[list[Cell]]:
    module = import_module("rapid_table")
    settings = module.RapidTableInput(
        model_type=module.ModelType.SLANETPLUS,
        model_dir_or_path=MODEL,
        engine_cfg={"intra_op_num_threads": 1, "inter_op_num_threads": 1},
        use_ocr=False,
    )
    result = module.RapidTable(settings)(image)
    return [
        paired(boxes, places)
        for boxes, places in zip(result.cell_bboxes, result.logic_points, strict=True)
    ]


TOOLS: dict[str, Callable[[Any], list[list[Cell]]]] = {
    "img2table": img2table,
    "rapidtable": rapidtable,
}


def on_page(cell: Cell, region: Sequence[float], width: int, height: int) -> Cell:
    """Convert crop pixels to fractions of the page."""
    left, top, right, bottom = region
    across, down = (right - left) / width, (bottom - top) / height
    return cell._replace(
        left=left + cell.left * across,
        top=top + cell.top * down,
        right=left + cell.right * across,
        bottom=top + cell.bottom * down,
    )


def find_tables(max_bytes: int) -> None:
    """Emit the cells found inside the requested image regions of one page."""
    request = json.loads(sys.stdin.buffer.readline(10_000))
    data = sys.stdin.buffer.read(max_bytes + 1)
    if not 0 < len(data) <= max_bytes:
        raise ValueError("invalid table request")
    pdf: Any = import_module("pymupdf")
    numpy: Any = import_module("numpy")
    with pdf.open(stream=data, filetype="pdf") as document:
        page = document[request["page"] - 1]
        scale = request["longest_side"] / max(page.rect.width, page.rect.height)
        pixmap = page.get_pixmap(matrix=pdf.Matrix(scale, scale), alpha=False)
        width, height = pixmap.width, pixmap.height
        rgb = numpy.frombuffer(pixmap.samples, dtype="uint8").reshape(height, width, 3)
        # OpenCV expects blue first.
        pixels = rgb[:, :, ::-1].copy()
    started = perf_counter()
    tables = []
    # Libraries may log to the output pipe.
    with redirect_stdout(sys.stderr):
        for region in request["regions"]:
            left, right = round(region[0] * width), round(region[2] * width)
            top, bottom = round(region[1] * height), round(region[3] * height)
            crop = pixels[top:bottom, left:right].copy()
            exact = (left / width, top / height, right / width, bottom / height)
            for cells in TOOLS[request["tool"]](crop):
                size = right - left, bottom - top
                tables.append([on_page(cell, exact, *size) for cell in cells])
    seconds = round(perf_counter() - started, 2)
    print(json.dumps({"tables": tables, "seconds": seconds, "peak_mib": peak_mib()}))


def self_check() -> None:
    """Find a drawn table. The image build runs this, so a changed interface stops it."""
    cv2: Any = import_module("cv2")
    image = import_module("numpy").full((300, 600, 3), 255, dtype="uint8")
    for row in range(3):
        for column in range(3):
            left, top = 20 + column * 180, 20 + row * 80
            cv2.rectangle(image, (left, top), (left + 180, top + 80), (0, 0, 0), 2)
            cv2.putText(image, f"{row}{column}", (left + 60, top + 50), 0, 1, (0, 0, 0), 2)
    tool = "rapidtable" if find_spec("rapid_table") else "img2table"
    if sum(len(cells) for cells in TOOLS[tool](image)) < 2:
        raise RuntimeError(f"{tool} found no table")


if __name__ == "__main__":
    self_check()
