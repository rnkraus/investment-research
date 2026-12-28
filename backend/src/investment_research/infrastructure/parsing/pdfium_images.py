"""Find PDF images without readable text. Only an isolated parser child may call it.

The rules were used for every page of the OCR tests in eval/visual-evidence.md.
"""

import ctypes
import math
from collections import Counter
from collections.abc import Iterator
from hashlib import sha256
from typing import Any, NamedTuple

from investment_research.infrastructure.parsing.pdfium import open_pdf, read_page
from investment_research.infrastructure.parsing.pdfium_page import MAX_PAGE_CHARACTERS, render_page
from investment_research.infrastructure.parsing.pdfium_text import (
    PageText,
    Region,
    displayed_region,
)
from investment_research.modules.processing.page_images import (
    MAX_UNREAD_REGIONS,
    ImageSurvey,
    ImageSurveyRequest,
    PageImage,
    PageImageRequest,
    UnreadPage,
)
from investment_research.modules.processing.page_view import PageRegion
from investment_research.modules.processing.ports import (
    DocumentParserError,
    ParserLimitExceededError,
)

# Fewer words than this inside an image count as no readable text.
FEW_WORDS = 5
# Smallest share of the page that all unread images cover together.
MIN_AREA = 0.05
MIN_PIXELS = 50
# The same image on several pages is a logo or a background.
REPEATED_PAGES = 3
# A page can hold objects without end. Later ones are ignored.
MAX_OBJECTS = 100_000
MAX_DEPTH = 8


class Matrix(NamedTuple):
    a: float
    b: float
    c: float
    d: float
    e: float
    f: float

    def after(self, inner: Matrix) -> Matrix:
        """Combine both, applying the inner matrix first."""
        return Matrix(
            inner.a * self.a + inner.b * self.c,
            inner.a * self.b + inner.b * self.d,
            inner.c * self.a + inner.d * self.c,
            inner.c * self.b + inner.d * self.d,
            inner.e * self.a + inner.f * self.c + self.e,
            inner.e * self.b + inner.f * self.d + self.f,
        )

    def point(self, x: float, y: float) -> tuple[float, float]:
        return x * self.a + y * self.c + self.e, x * self.b + y * self.d + self.f


IDENTITY = Matrix(1, 0, 0, 1, 0, 0)


class Picture(NamedTuple):
    """One placed image. The box holds fractions of the displayed page."""

    box: Region
    digest: str | None
    words: int

    @property
    def area(self) -> float:
        return (self.box.right - self.box.left) * (self.box.bottom - self.box.top)


def survey_images(body: bytes, request: ImageSurveyRequest) -> ImageSurvey:
    """Report the pages whose images may hold text that native extraction misses."""

    _require_size(body, request.original_bytes)
    with open_pdf(body, max_pages=request.max_pdf_pages) as (raw, pdf):
        pages = []
        for index in range(len(pdf)):
            page = pdf[index]
            try:
                pages.append(_pictures(raw, page))
            finally:
                page.close()
    return ImageSurvey(
        page_count=len(pages),
        pages=tuple(
            UnreadPage(
                page_number=number,
                regions=tuple(PageRegion(**box._asdict()) for box in regions),
            )
            for number, regions in enumerate(unread_regions(pages), 1)
            if regions
        ),
    )


def render_image(body: bytes, request: PageImageRequest) -> PageImage:
    """Render one page in the requested size."""

    _require_size(body, request.original_bytes)
    with open_pdf(body, max_pages=request.max_pdf_pages) as (raw, pdf):
        if request.page_number > len(pdf):
            raise DocumentParserError("PDF does not contain the requested page")
        page = pdf[request.page_number - 1]
        try:
            width, height, image = render_page(raw, page, request.longest_side)
        finally:
            page.close()
    return PageImage(
        page_number=request.page_number,
        longest_side=request.longest_side,
        width=width,
        height=height,
        image_png=image,
    )


def unread_regions(pages: list[list[Picture]]) -> list[list[Region]]:
    """Return the images of each page that may hold unread text.

    A photograph looks the same here as a chart. Only the reading can separate them.
    """
    seen = Counter(digest for pictures in pages for digest in {p.digest for p in pictures})
    result = []
    for pictures in pages:
        found = [
            picture
            for picture in pictures
            if picture.words < FEW_WORDS
            and (picture.digest is None or seen[picture.digest] < REPEATED_PAGES)
        ]
        # Some exports cut one chart into strips, so add up the parts.
        large_enough = sum(picture.area for picture in found) >= MIN_AREA
        largest = sorted(found, key=lambda picture: -picture.area)[:MAX_UNREAD_REGIONS]
        result.append([picture.box for picture in largest] if large_enough else [])
    return result


def word_centers(page: PageText) -> list[tuple[float, float]]:
    """Return the center of every word that is visible on the page."""
    words: list[Region] = []
    inside = False
    for char, origin in zip(page.text, page.origins, strict=True):
        box = page.regions.get(origin) if origin is not None else None
        if char.isspace():
            inside = False
        elif box is not None:
            if inside:
                last = words[-1]
                words[-1] = Region(
                    min(last.left, box.left),
                    min(last.top, box.top),
                    max(last.right, box.right),
                    max(last.bottom, box.bottom),
                )
            else:
                words.append(box)
            inside = True
    return [((word.left + word.right) / 2, (word.top + word.bottom) / 2) for word in words]


def _require_size(body: bytes, expected: int) -> None:
    if len(body) != expected:
        raise DocumentParserError("page request does not match its declared size")


def _pictures(raw: Any, page: Any) -> list[Picture]:
    found = [
        Picture(box, _digest(raw, image), 0)
        for image, matrix in _images(raw, page)
        if _pixels(raw, image) >= MIN_PIXELS and (box := _box(raw, page, image, matrix))
    ]
    # Reading the text is slow. Without enough image area, it cannot change the result.
    if sum(picture.area for picture in found) < MIN_AREA:
        return found
    try:
        centers = word_centers(read_page(raw, page, max_characters=MAX_PAGE_CHARACTERS))
    except ParserLimitExceededError:
        # So much text is no unread image. The other pages still count.
        return []
    return [
        picture._replace(
            words=sum(
                picture.box.left <= x <= picture.box.right
                and picture.box.top <= y <= picture.box.bottom
                for x, y in centers
            )
        )
        for picture in found
    ]


def _images(raw: Any, page: Any) -> Iterator[tuple[Any, Matrix]]:
    """Yield all images with the matrix of the forms around them."""
    left = MAX_OBJECTS
    groups = [(page, raw.FPDFPage_CountObjects, raw.FPDFPage_GetObject, IDENTITY, 0)]
    while groups:
        owner, count, get, matrix, depth = groups.pop()
        for index in range(min(count(owner), left)):
            left -= 1
            item = get(owner, index)
            kind = raw.FPDFPageObj_GetType(item) if item else None
            if kind == raw.FPDF_PAGEOBJ_IMAGE:
                yield item, matrix
            elif kind == raw.FPDF_PAGEOBJ_FORM and depth < MAX_DEPTH:
                own = raw.FS_MATRIX()
                if raw.FPDFPageObj_GetMatrix(item, ctypes.byref(own)):
                    inner = matrix.after(Matrix(own.a, own.b, own.c, own.d, own.e, own.f))
                    form = raw.FPDFFormObj_CountObjects, raw.FPDFFormObj_GetObject
                    groups.append((item, *form, inner, depth + 1))


def _pixels(raw: Any, image: Any) -> int:
    width, height = ctypes.c_uint(), ctypes.c_uint()
    if not raw.FPDFImageObj_GetImagePixelSize(image, ctypes.byref(width), ctypes.byref(height)):
        return 0
    return min(width.value, height.value)


def _box(raw: Any, page: Any, image: Any, matrix: Matrix) -> Region | None:
    left, bottom, right, top = (ctypes.c_float() for _ in range(4))
    if not raw.FPDFPageObj_GetBounds(
        image, *(ctypes.byref(edge) for edge in (left, bottom, right, top))
    ):
        return None
    corners = [matrix.point(x.value, y.value) for x in (left, right) for y in (bottom, top)]
    xs, ys = [x for x, _ in corners], [y for _, y in corners]
    if not all(map(math.isfinite, xs + ys)):
        return None
    return displayed_region(raw, page, min(xs), max(ys), max(xs), min(ys))


def _digest(raw: Any, image: Any) -> str | None:
    """Identify the stored image data. Two placements of one logo have the same."""
    size = raw.FPDFImageObj_GetImageDataRaw(image, None, 0)
    if not size:
        return None
    data = ctypes.create_string_buffer(size)
    raw.FPDFImageObj_GetImageDataRaw(image, data, size)
    return sha256(data).hexdigest()
