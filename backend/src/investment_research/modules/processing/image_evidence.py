"""Citable table values read from a page image (ADR-0029, stage 2).

The region of the page image is the source. The stored text is a reading of it and must always be
labeled that way. Answers may use this module, but never the search text of images.
"""

from itertools import pairwise
from typing import Final, Literal, Self
from uuid import UUID, uuid5

from pydantic import Field, model_validator

from .page_images import PageNumber, require_png_size
from .page_view import MAX_PAGE_IMAGE_BYTES, PAGE_VIEW_PIXELS, PageRegion, PageViewContract

# Names every processing run that holds readings of images instead of text of the document.
IMAGE_EVIDENCE_CHUNKER: Final = "image-table-rows"
# Changes with the rules that select values and write their text.
IMAGE_EVIDENCE_PROFILE: Final = "image-table-rows-v1"
IMAGE_EVIDENCE_PROMPT_VERSION: Final = "image-evidence-v1"
MAX_IMAGE_EVIDENCE_CHARACTERS: Final = 2_000
MAX_IMAGE_EVIDENCE_MARKS: Final = 1_000


class ImageEvidenceMark(PageViewContract):
    """Bind the characters of one value to its place on the displayed page."""

    start: int = Field(ge=0)
    end: int = Field(gt=0)
    box: PageRegion

    @model_validator(mode="after")
    def require_characters(self) -> Self:
        if self.start >= self.end:
            raise ValueError("a mark needs at least one character")
        return self


class ImageEvidenceText(PageViewContract):
    """Table rows of one page. Each line repeats its row label and names every column."""

    text: str = Field(min_length=1, max_length=MAX_IMAGE_EVIDENCE_CHARACTERS, repr=False)
    marks: tuple[ImageEvidenceMark, ...] = Field(min_length=1, max_length=MAX_IMAGE_EVIDENCE_MARKS)

    @model_validator(mode="after")
    def require_ordered_marks(self) -> Self:
        if (
            any(a.end > b.start for a, b in pairwise(self.marks))
            or self.marks[-1].end > len(self.text)
            or any(not self.text[mark.start : mark.end].strip() for mark in self.marks)
        ):
            raise ValueError("marks must cover separate, visible parts of the text")
        return self

    def regions(self, start: int, end: int) -> tuple[PageRegion, ...]:
        """Return the places of all values that a quote holds completely."""
        return tuple(m.box for m in self.marks if start <= m.start and m.end <= end)


class MarkedPageImage(PageViewContract):
    """The page image that was read, with the cited values."""

    page_number: PageNumber
    width: int = Field(ge=1, le=PAGE_VIEW_PIXELS)
    height: int = Field(ge=1, le=PAGE_VIEW_PIXELS)
    passage: Literal["LOCATED"] = "LOCATED"
    regions: tuple[PageRegion, ...] = Field(min_length=1, max_length=MAX_IMAGE_EVIDENCE_MARKS)
    image_png: bytes = Field(max_length=MAX_PAGE_IMAGE_BYTES, repr=False)

    @model_validator(mode="after")
    def require_declared_size(self) -> Self:
        require_png_size(self.image_png, self.width, self.height)
        return self


def image_evidence_run_id(image_text_run_id: UUID) -> UUID:
    """Give each reading of a document one evidence run per set of rules."""
    return uuid5(image_text_run_id, f"image-evidence:{IMAGE_EVIDENCE_PROFILE}")


def image_storage_key(workspace_id: UUID, image_text_run_id: UUID, page_number: int) -> str:
    """Derive the key, so that a permanent deletion also finds an image without a stored row."""
    return f"workspaces/{workspace_id}/page-images/{image_text_run_id}/{page_number}.png"
