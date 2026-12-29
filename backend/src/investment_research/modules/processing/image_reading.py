"""Read the text in the images of one PDF. The result is derived and never source text."""

from dataclasses import dataclass
from io import BytesIO
from typing import BinaryIO, NamedTuple, Protocol

from .image_text import ImagePageText, OcrPage, read_image_text
from .page_images import (
    LARGE_SIDE,
    SMALL_SIDE,
    ImageSurvey,
    PageImage,
    PageImageSide,
    UnreadPage,
)


class PageImageSource(Protocol):
    """Open the untrusted PDF in the isolated parser."""

    def survey_images(self, content: BinaryIO, *, max_pages: int) -> ImageSurvey:
        """Return the pages with images that hold no readable text."""

    def render_page(
        self, content: BinaryIO, *, page_number: int, longest_side: PageImageSide, max_pages: int
    ) -> PageImage:
        """Return one page as an image."""


class PageImageReader(Protocol):
    """Read one image in the isolated OCR service, which never receives the PDF."""

    def read(self, image: PageImage) -> OcrPage:
        """Return the untrusted lines of one image."""


class PageReading(NamedTuple):
    text: ImagePageText
    # The smaller one of the two images that were read.
    image: PageImage


@dataclass(frozen=True, slots=True)
class DocumentImageReader:
    source: PageImageSource
    reader: PageImageReader
    max_pdf_pages: int

    def survey(self, original: bytes) -> ImageSurvey:
        """Find the pages that are worth an OCR reading."""
        return self.source.survey_images(BytesIO(original), max_pages=self.max_pdf_pages)

    def read_page(self, original: bytes, page: UnreadPage) -> PageReading:
        """Read one page in both sizes and keep only what both agree on."""
        large, _ = self._read(original, page, LARGE_SIDE)
        small, image = self._read(original, page, SMALL_SIDE)
        return PageReading(read_image_text(large, small, page.regions), image)

    def _read(
        self, original: bytes, page: UnreadPage, side: PageImageSide
    ) -> tuple[OcrPage, PageImage]:
        image = self.source.render_page(
            BytesIO(original),
            page_number=page.page_number,
            longest_side=side,
            max_pages=self.max_pdf_pages,
        )
        return self.reader.read(image), image
