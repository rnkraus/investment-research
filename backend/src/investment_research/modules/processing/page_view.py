"""Typed private contract for one rendered PDF page with an optional marked passage."""

from typing import Annotated, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from investment_research.modules.processing.contracts import MAX_CONFIGURABLE_PDF_PAGES

type PageViewProfile = Literal["pypdfium2-5.16.1-page-view-v1"]
PAGE_VIEW_PROFILE: Final[PageViewProfile] = "pypdfium2-5.16.1-page-view-v1"
PAGE_VIEW_PIXELS: Final = 1_600
MAX_PASSAGE_CHARACTERS: Final = 4_000
MAX_PASSAGE_BYTES: Final = 4 * MAX_PASSAGE_CHARACTERS
# Uncompressed RGB rows of the largest page, with room for the PNG framing.
MAX_PAGE_IMAGE_BYTES: Final = 8 * 1024**2
# Base64 image plus at most one region per passage character.
MAX_PAGE_VIEW_RESPONSE_BYTES: Final = 12 * 1024**2
PNG_SIGNATURE: Final = b"\x89PNG\r\n\x1a\n"

type Fraction = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class PageViewContract(BaseModel):
    """Reject unknown fields. Carry image bytes as base64 in JSON."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", ser_json_bytes="base64", val_json_bytes="base64"
    )


class PageViewRequest(PageViewContract):
    """Metadata of one request. The body is the UTF-8 passage followed by the original."""

    profile: PageViewProfile = PAGE_VIEW_PROFILE
    page_number: int = Field(ge=1, le=MAX_CONFIGURABLE_PDF_PAGES)
    max_pdf_pages: int = Field(ge=1, le=MAX_CONFIGURABLE_PDF_PAGES)
    passage_bytes: int = Field(ge=1, le=MAX_PASSAGE_BYTES)
    original_bytes: int = Field(ge=1)


class PageRegion(PageViewContract):
    """Fractions of the displayed page from its top left."""

    left: Fraction
    top: Fraction
    right: Fraction
    bottom: Fraction

    @model_validator(mode="after")
    def require_area(self) -> Self:
        """Reject a region that cannot be displayed."""

        if self.left >= self.right or self.top >= self.bottom:
            raise ValueError("page region has no area")
        return self


class PageView(PageViewContract):
    """One page image. Regions exist only for a passage found exactly once."""

    profile: PageViewProfile = PAGE_VIEW_PROFILE
    page_number: int = Field(ge=1, le=MAX_CONFIGURABLE_PDF_PAGES)
    width: int = Field(ge=1, le=PAGE_VIEW_PIXELS)
    height: int = Field(ge=1, le=PAGE_VIEW_PIXELS)
    passage: Literal["LOCATED", "NOT_FOUND", "AMBIGUOUS"]
    regions: tuple[PageRegion, ...] = Field(max_length=MAX_PASSAGE_CHARACTERS)
    image_png: bytes = Field(max_length=MAX_PAGE_IMAGE_BYTES, repr=False)

    @model_validator(mode="after")
    def require_consistent_view(self) -> Self:
        """Bind regions to the outcome and the declared size to the image header."""

        if (self.passage == "LOCATED") != bool(self.regions):
            raise ValueError("only a located passage has regions")
        size = self.width.to_bytes(4, "big") + self.height.to_bytes(4, "big")
        if not self.image_png.startswith(PNG_SIGNATURE + b"\x00\x00\x00\rIHDR" + size):
            raise ValueError("page image does not match its declared size")
        return self
