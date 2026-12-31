"""Measure images without readable text on each PDF page. Runs in the test image."""

import base64
import json
import sys
from collections import Counter
from importlib import import_module
from typing import Any, NamedTuple

from scripts.pdf_page_proof import draw
from scripts.pdfium_extractor import Region

# Fewer words than this inside an image, or on a page, count as no readable text.
FEW_WORDS = 5
MIN_AREA = 0.05
MIN_PIXELS = 50
# The same image on several pages is a logo or a background.
REPEATED_PAGES = 3
MIN_DRAWINGS = 200


class Picture(NamedTuple):
    """One placed image. The box holds fractions of the displayed page."""

    box: Region
    digest: str
    pixels: int
    words: int

    @property
    def area(self) -> float:
        return (self.box.right - self.box.left) * (self.box.bottom - self.box.top)


class Sheet(NamedTuple):
    """Facts about one page. They contain no page text."""

    landscape: bool
    words: int
    drawings: int
    pictures: list[Picture]


def unread(sheets: list[Sheet]) -> list[tuple[str, list[Region]]]:
    """Classify each page and return the images that may hold unread text.

    A photograph looks the same here as a chart. Only a review can separate them.
    """
    pages = Counter(digest for sheet in sheets for digest in {p.digest for p in sheet.pictures})
    result = []
    for sheet in sheets:
        found = [
            p
            for p in sheet.pictures
            if p.words < FEW_WORDS and p.pixels >= MIN_PIXELS and pages[p.digest] < REPEATED_PAGES
        ]
        # Some exports cut one chart into strips, so add up the parts.
        if sum(p.area for p in found) >= MIN_AREA:
            kind = "only_image" if sheet.words < FEW_WORDS else "image_beside_text"
        elif sheet.words < FEW_WORDS and sheet.drawings >= MIN_DRAWINGS:
            kind, found = "text_as_shapes", []
        else:
            kind, found = "readable", []
        result.append((kind, [p.box for p in found]))
    return result


def inspect(module: Any, page: Any) -> Sheet:
    size = page.rect

    def displayed(box: Any) -> Region:
        rect = module.Rect(box) * page.rotation_matrix & size
        if rect.is_empty:
            return Region(0, 0, 0, 0)
        return Region(
            rect.x0 / size.width,
            rect.y0 / size.height,
            rect.x1 / size.width,
            rect.y1 / size.height,
        )

    words = [displayed(word[:4]) for word in page.get_text("words")]
    centers = [((w.left + w.right) / 2, (w.top + w.bottom) / 2) for w in words]
    pictures = []
    for info in page.get_image_info(hashes=True):
        box = displayed(info["bbox"])
        inside = sum(box.left <= x <= box.right and box.top <= y <= box.bottom for x, y in centers)
        pictures.append(
            Picture(box, info["digest"].hex(), min(info["width"], info["height"]), inside)
        )
    # Outlined text matters only where the page has no text. Drawings are slow to read.
    drawings = len(page.get_cdrawings()) if len(words) < FEW_WORDS else 0
    return Sheet(size.width > size.height, len(words), drawings, pictures)


def survey(max_bytes: int, max_pages: int) -> None:
    """Emit page kinds, and an image only for each requested page."""
    wanted = set(json.loads(sys.stdin.buffer.readline(10_000))["render"])
    data = sys.stdin.buffer.read(max_bytes + 1)
    if not 0 < len(data) <= max_bytes:
        raise ValueError("invalid survey request")
    module = import_module("pymupdf")
    with module.open(stream=data, filetype="pdf") as pdf:
        if not 0 < len(pdf) <= max_pages or pdf.needs_pass:
            raise ValueError("unsupported PDF")
        sheets = [inspect(module, page) for page in pdf]
        kinds = unread(sheets)
        images = {
            number: base64.b64encode(draw(module, pdf[number - 1], kinds[number - 1][1])).decode()
            for number in wanted
        }
    print(
        json.dumps(
            {
                "landscape": sum(sheet.landscape for sheet in sheets),
                "kinds": [kind for kind, _ in kinds],
                "images": images,
            }
        )
    )
