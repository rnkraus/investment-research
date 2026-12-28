"""Typed private contracts for finding and rendering PDF images without readable text."""

from itertools import pairwise
from typing import Annotated, Final, Literal, Self

from pydantic import Field, model_validator

from .contracts import MAX_CONFIGURABLE_PDF_PAGES
from .page_view import PNG_SIGNATURE, PageRegion, PageViewContract

type PageImageProfile = Literal["pypdfium2-5.16.1-page-image-v1"]
# Names the renderer and the rules that decide which images hold unread text.
PAGE_IMAGE_PROFILE: Final[PageImageProfile] = "pypdfium2-5.16.1-page-image-v1"

# Longest side in pixels. A number counts only if both sizes agree on it.
type PageImageSide = Literal[2_000, 1_500]
LARGE_SIDE: Final[PageImageSide] = 2_000
SMALL_SIDE: Final[PageImageSide] = 1_500

MAX_UNREAD_REGIONS: Final = 200
MAX_SURVEY_RESPONSE_BYTES: Final = 8 * 1024**2
# Uncompressed RGB rows of a square page, with room for the PNG framing.
MAX_OCR_IMAGE_BYTES: Final = 12 * 1024**2
MAX_PAGE_IMAGE_RESPONSE_BYTES: Final = 17 * 1024**2

type PageNumber = Annotated[int, Field(ge=1, le=MAX_CONFIGURABLE_PDF_PAGES)]


class ImageSurveyRequest(PageViewContract):
    """Metadata of one request. The body is the original."""

    profile: PageImageProfile = PAGE_IMAGE_PROFILE
    max_pdf_pages: PageNumber
    original_bytes: int = Field(ge=1)


class UnreadPage(PageViewContract):
    """One page with images that may hold text without native characters."""

    page_number: PageNumber
    regions: tuple[PageRegion, ...] = Field(min_length=1, max_length=MAX_UNREAD_REGIONS)


class ImageSurvey(PageViewContract):
    """All pages of one PDF that are worth an OCR reading."""

    profile: PageImageProfile = PAGE_IMAGE_PROFILE
    page_count: PageNumber
    pages: tuple[UnreadPage, ...]

    @model_validator(mode="after")
    def require_ordered_pages(self) -> Self:
        numbers = [page.page_number for page in self.pages]
        if any(a >= b for a, b in pairwise(numbers)) or max(numbers, default=0) > self.page_count:
            raise ValueError("unread pages must be unique, ordered and part of the document")
        return self


class PageImageRequest(PageViewContract):
    """Metadata of one request. The body is the original."""

    profile: PageImageProfile = PAGE_IMAGE_PROFILE
    page_number: PageNumber
    longest_side: PageImageSide
    max_pdf_pages: PageNumber
    original_bytes: int = Field(ge=1)


class PageImage(PageViewContract):
    """One displayed page without its text."""

    profile: PageImageProfile = PAGE_IMAGE_PROFILE
    page_number: PageNumber
    longest_side: PageImageSide
    width: int = Field(ge=1)
    height: int = Field(ge=1)
    image_png: bytes = Field(max_length=MAX_OCR_IMAGE_BYTES, repr=False)

    @model_validator(mode="after")
    def require_consistent_size(self) -> Self:
        if max(self.width, self.height) > self.longest_side:
            raise ValueError("page image exceeds the requested size")
        require_png_size(self.image_png, self.width, self.height)
        return self


def require_png_size(image: bytes, width: int, height: int) -> None:
    """Check the header before another library decodes the image."""

    size = width.to_bytes(4, "big") + height.to_bytes(4, "big")
    if not image.startswith(PNG_SIGNATURE + b"\x00\x00\x00\rIHDR" + size):
        raise ValueError("page image does not match its declared size")
