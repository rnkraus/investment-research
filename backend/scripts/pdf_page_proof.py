"""Check PDFium positions against MuPDF and draw them on the page. Runs in the test image."""

import base64
import json
import re
import sys
from collections import Counter
from importlib import import_module
from typing import Any, NamedTuple

from scripts.pdfium_extractor import Region, extract_page, highlight, occurrences

LONGEST_SIDE = 1400
MAX_IMAGES = 24
MAX_DETAILS = 5
_DASHES = str.maketrans(dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2212\ufffe\xad", "-"))


def numeric_words(text: str) -> Counter[str]:
    return Counter(w for w in text.translate(_DASHES).split() if re.search(r"\d", w))


class Word(NamedTuple):
    """One MuPDF word with its box as fractions of the displayed page."""

    text: str
    box: tuple[float, float, float, float]
    sideways: bool = False


def agrees(region: Region, word: Word) -> bool:
    """Require the PDFium center inside the other library's word box and a similar length."""
    left, top, right, bottom = word.box
    x, y = (region.left + region.right) / 2, (region.top + region.bottom) / 2
    length, ours = right - left, region.right - region.left
    if word.sideways:
        length, ours = bottom - top, region.bottom - region.top
    return left <= x <= right and top <= y <= bottom and 0.7 * length <= ours <= 1.3 * length


def compare(result: Any, words: list[Word]) -> list[tuple[Word, list[Region], bool]]:
    """Compare numeric words that occur exactly once in both extractions."""
    ours = numeric_words(result.text)
    theirs = Counter(word.text.translate(_DASHES) for word in words)
    text = result.text.translate(_DASHES)
    outcomes = []
    for word in words:
        key = word.text.translate(_DASHES)
        if ours[key] != 1 or theirs[key] != 1:
            continue
        (span,) = [m.span() for m in re.finditer(r"(?<!\S)" + re.escape(key) + r"(?!\S)", text)]
        regions = highlight(result, *span)
        outcomes.append((word, regions, len(regions) == 1 and agrees(regions[0], word)))
    return outcomes


def draw(module: Any, page: Any, regions: list[Region]) -> bytes:
    """Mark regions on an in-memory copy. MuPDF renders, so PDFium does not check itself."""
    size = page.rect
    for r in regions:
        box = module.Rect(
            r.left * size.width, r.top * size.height, r.right * size.width, r.bottom * size.height
        )
        page.draw_rect(box * page.derotation_matrix, color=(1, 0, 0), width=0.7)
    scale = LONGEST_SIDE / max(size.width, size.height)
    pixmap = page.get_pixmap(matrix=module.Matrix(scale, scale), alpha=False)
    # Slides with photographs would exceed the output limit as PNG.
    return bytes(pixmap.tobytes("jpeg", jpg_quality=80))


def prove(max_bytes: int) -> None:
    """Emit counts, page numbers and requested images. Emit no page text."""
    request = json.loads(sys.stdin.buffer.readline(256_000))
    data = sys.stdin.buffer.read(max_bytes + 1)
    if not 0 < len(data) <= max_bytes:
        raise ValueError("invalid proof request")
    wanted = {int(page): tokens for page, tokens in request["pages"].items()}
    samples = int(request["samples"])
    raw = import_module("pypdfium2.raw")
    module = import_module("pymupdf")
    checked: Counter[str] = Counter()
    misses: Counter[str] = Counter()
    pages: Counter[str] = Counter()
    images: dict[int, str] = {}
    details: list[list[object]] = []
    with (
        import_module("pypdfium2").PdfDocument(data) as pdf,
        module.open(stream=data, filetype="pdf") as other,
    ):
        if len(pdf) != len(other):
            raise ValueError("page counts differ")
        for index in range(len(pdf)):
            native = pdf[index]
            text = native.get_textpage()
            try:
                result = extract_page(raw, native, text)
            finally:
                text.close()
                native.close()
            page = other[index]
            size = page.rect
            words = []
            for word in page.get_text("words"):
                if re.search(r"\d", word[4]):
                    box = module.Rect(word[:4]) * page.rotation_matrix
                    words.append(
                        Word(
                            word[4],
                            (
                                box.x0 / size.width,
                                box.y0 / size.height,
                                box.x1 / size.width,
                                box.y1 / size.height,
                            ),
                            len(word[4]) > 1 and box.height > box.width,
                        )
                    )
            cropped = page.cropbox != page.mediabox
            kind = "rotated" if page.rotation else "cropped" if cropped else "plain"
            outcomes = compare(result, words)
            pages[kind] += 1
            checked[kind] += len(outcomes)
            missed = [(word, regions) for word, regions, good in outcomes if not good]
            misses[kind] += len(missed)
            # Geometry only. Never report the word itself.
            details += [
                [index + 1, kind, [list(r) for r in regions[:3]], list(word.box)]
                for word, regions in missed[: MAX_DETAILS - len(details)]
            ]
            tokens = wanted.get(index + 1)
            if tokens is None and (kind == "plain" or samples < 1 or not outcomes):
                continue
            if tokens is None:
                samples -= 1
                spans = [m.span() for m in re.finditer(r"\S*\d\S*", result.text)]
            else:
                spans = [span for token in tokens for span in occurrences(result.text, token)]
            if len(images) == MAX_IMAGES:
                raise ValueError("too many images")
            regions = [region for span in spans for region in highlight(result, *span)]
            images[index + 1] = base64.b64encode(draw(module, page, regions)).decode()
    print(
        json.dumps(
            {
                "pages": pages,
                "checked": checked,
                "misses": misses,
                "images": images,
                "details": details,
            }
        )
    )
