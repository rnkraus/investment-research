"""Turn two OCR readings of one page image into text with visible gaps.

OCR can misread a number without any sign of doubt. A number counts only if both image sizes
give the same one at the same place. Every other number becomes a gap and never a guess. The
rules were measured in eval/visual-evidence.md. The offline checks import this module, so they
test the production code.
"""

import re
from collections import Counter
from collections.abc import Sequence
from typing import Annotated, Final, Literal, NamedTuple, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .page_images import LARGE_SIDE, MAX_OCR_IMAGE_BYTES
from .page_view import PageRegion
from .table_positions import NUMBER, PlacedLink, number_of, numbers, read_page_tables, rows_of

type ImageTextProfile = Literal["rapidocr-3.10.1-image-text-v1"]
# Names the tool with its models, both image sizes and the rules of this module.
IMAGE_TEXT_PROFILE: Final[ImageTextProfile] = "rapidocr-3.10.1-image-text-v1"
GAP: Final = "[?]"
MAX_OCR_LINES: Final = 1_000
MAX_LINE_CHARACTERS: Final = 1_000
# A line with this many signs is a picture or a pattern. Its numbers are not accepted.
MAX_LINE_SIGNS: Final = 400
# Comparing the signs of a page must stay fast for every response.
MAX_PAGE_SIGNS: Final = 20_000
MAX_LABEL_CHARACTERS: Final = 500
# Far more than a full page. The database can index every page below this limit.
MAX_PAGE_CHARACTERS: Final = 50_000
MAX_OCR_RESPONSE_BYTES: Final = 8 * 1024**2
# Numbers closer than this share of the line height may be parts of one number.
MAX_SPLIT_GAP: Final = 0.1

_ENDS_WITH_NUMBER = re.compile(r"\d[.,]?\s*$")
_STARTS_WITH_NUMBER = re.compile(r"\s*[.,]?\d")

# Left, top, right and bottom edge of one separate sign in pixels of its line.
type Sign = tuple[int, int, int, int]


class ImageTextContract(BaseModel):
    """Reject unknown fields and keep page text out of error messages."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class OcrRequest(ImageTextContract):
    """Metadata of one request. The body is the page image as PNG."""

    profile: ImageTextProfile = IMAGE_TEXT_PROFILE
    width: int = Field(ge=1, le=LARGE_SIDE)
    height: int = Field(ge=1, le=LARGE_SIDE)
    image_bytes: int = Field(ge=1, le=MAX_OCR_IMAGE_BYTES)


class OcrLine(ImageTextContract):
    """One recognized line. Its box holds fractions of the displayed page."""

    # The database cannot store a NUL character.
    text: str = Field(
        min_length=1, max_length=MAX_LINE_CHARACTERS, pattern=r"^[^\x00]+$", repr=False
    )
    box: PageRegion
    # Only needed to find a raised sign in a line with a digit.
    signs: Annotated[tuple[Sign, ...], Field(max_length=MAX_LINE_SIGNS)] = ()


class OcrPage(ImageTextContract):
    """The untrusted reading of one page image."""

    profile: ImageTextProfile = IMAGE_TEXT_PROFILE
    width: int = Field(ge=1, le=LARGE_SIDE)
    height: int = Field(ge=1, le=LARGE_SIDE)
    lines: tuple[OcrLine, ...] = Field(max_length=MAX_OCR_LINES, repr=False)

    @model_validator(mode="after")
    def limit_page(self) -> Self:
        if sum(len(line.signs) for line in self.lines) > MAX_PAGE_SIGNS:
            raise ValueError("page has too many signs")
        if sum(len(line.text) for line in self.lines) > MAX_PAGE_CHARACTERS:
            raise ValueError("page has too much text")
        return self


class ImageTextLine(ImageTextContract):
    text: str = Field(min_length=1, repr=False)
    box: PageRegion
    gaps: int = Field(ge=0)


class ImageTableValue(ImageTextContract):
    """A number whose row label and column heading were found by their positions."""

    value: str = Field(min_length=1, max_length=MAX_LABEL_CHARACTERS, repr=False)
    row: str = Field(min_length=1, max_length=MAX_LABEL_CHARACTERS, repr=False)
    column: str = Field(min_length=1, max_length=MAX_LABEL_CHARACTERS, repr=False)
    box: PageRegion

    @model_validator(mode="after")
    def require_complete_labels(self) -> Self:
        if any(GAP in text for text in (self.value, self.row, self.column)):
            raise ValueError("a table value cannot contain a gap")
        return self


class ImagePageText(ImageTextContract):
    """A derived reading of one page. It is not source text."""

    profile: ImageTextProfile = IMAGE_TEXT_PROFILE
    # In reading order. Each row holds the lines at the same height.
    rows: tuple[tuple[ImageTextLine, ...], ...] = Field(repr=False)
    values: tuple[ImageTableValue, ...] = Field(repr=False)
    # Numbers in table columns that have no safe value, row label or column heading.
    unlinked: int = Field(ge=0)

    @property
    def text(self) -> str:
        return "\n".join(" ".join(line.text for line in row) for row in self.rows)

    @property
    def gaps(self) -> int:
        return sum(line.gaps for row in self.rows for line in row)


class Line(NamedTuple):
    text: str
    left: float
    top: float
    right: float
    bottom: float
    signs: Sequence[Sequence[int]] = ()


class CheckedLine(NamedTuple):
    line: Line
    # Text with a gap for every number that did not pass.
    text: str
    accepted: tuple[str, ...]


def has_raised_sign(text: str, signs: Sequence[Sequence[int]]) -> bool:
    """Find a small sign above the baseline of the signs before it."""
    for sign in signs:
        left, top, right, bottom = sign
        height, slack = bottom - top, 0.3 * (right - left)
        others = [s for s in signs if s is not sign and s[3] - s[1] >= 0.7 * height]
        # Parts of a percent sign or of a broken digit lie above each other.
        if any(min(right, s[2]) - max(left, s[0]) > slack for s in signs if s is not sign):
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


def holds_center(box: Sequence[float], other: Sequence[float]) -> bool:
    """Tell whether the center of the other box lies inside the first one."""
    x, y = (other[0] + other[2]) / 2, (other[1] + other[3]) / 2
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def whole_lines(lines: Sequence[Line], aspect: float) -> list[Line]:
    """Leave out numbers that almost touch another one, like "$41" and "5B" for "$41.5B"."""
    starts = [line for line in lines if _STARTS_WITH_NUMBER.match(line.text)]
    split: set[int] = set()
    for before in lines:
        if not _ENDS_WITH_NUMBER.search(before.text):
            continue
        for after in starts:
            if after is before or after.left < before.left:
                continue
            height = min(before.bottom - before.top, after.bottom - after.top)
            shared = min(before.bottom, after.bottom) - max(before.top, after.top)
            # Boxes are fractions of the page width and height.
            gap = (after.left - before.right) * aspect
            if shared >= 0.6 * height and gap < MAX_SPLIT_GAP * height:
                split |= {id(before), id(after)}
    return [line for line in lines if id(line) not in split]


def check_lines(first: Sequence[Line], second: Sequence[Line], aspect: float) -> list[CheckedLine]:
    """Keep whole numbers read alike at the same place in both sizes, without raised signs."""
    whole = {id(line) for line in whole_lines(first, aspect)}
    others = whole_lines(second, aspect)
    checked = []
    for line in first:
        agreed: Counter[str] = Counter()
        if id(line) in whole and NUMBER.search(line.text):
            box = line[1:5]
            same = [o for o in others if holds_center(o[1:5], box) or holds_center(box, o[1:5])]
            # A footnote mark may be joined to the number before it.
            if not any(
                len(each.signs) >= MAX_LINE_SIGNS or has_raised_sign(each.text, each.signs)
                for each in (line, *same)
            ):
                agreed = numbers([line.text]) & numbers(each.text for each in same)
        accepted: list[str] = []

        def keep(
            match: re.Match[str], agreed: Counter[str] = agreed, accepted: list[str] = accepted
        ) -> str:
            number = number_of(match)
            if not agreed[number]:
                return GAP
            agreed[number] -= 1
            accepted.append(number)
            return match.group()

        checked.append(CheckedLine(line, NUMBER.sub(keep, line.text), tuple(accepted)))
    return checked


def read_image_text(large: OcrPage, small: OcrPage, regions: Sequence[PageRegion]) -> ImagePageText:
    """Read the image regions of one page from the larger size and check it with the smaller."""
    areas = [_edges(region) for region in regions]

    def lines_of(page: OcrPage) -> list[Line]:
        lines = [
            Line(each.text, *_edges(each.box), each.signs)
            for each in page.lines
            if each.text.strip()
        ]
        return [line for line in lines if any(holds_center(area, line[1:5]) for area in areas)]

    aspect = large.width / large.height
    checked = check_lines(lines_of(large), lines_of(small), aspect)
    values, unlinked = _table_values(checked, aspect)
    rows = rows_of([(item.text, *item.line[1:5], item) for item in checked])
    return ImagePageText(
        rows=tuple(
            tuple(
                ImageTextLine(
                    text=item.text,
                    box=_region(item.line[1:5]),
                    gaps=len(NUMBER.findall(item.line.text)) - len(item.accepted),
                )
                for *_, item in sorted(row, key=lambda each: each[1])
            )
            for row in rows
        ),
        values=values,
        unlinked=unlinked,
    )


def _table_values(
    checked: Sequence[CheckedLine], aspect: float
) -> tuple[tuple[ImageTableValue, ...], int]:
    """Keep a link only if it stays the same without the numbers that did not pass.

    This drops a value that is a gap, and one whose row label or column heading has a gap.
    """
    read = read_page_tables([item.line[:5] for item in checked], [], aspect, joined=True)
    safe: Counter[PlacedLink] = Counter(
        read_page_tables(
            [(item.text, *item.line[1:5]) for item in checked], [], aspect, joined=True
        ).placed
    )
    values = []
    for placed in read.placed:
        link = placed.link
        if not safe[placed] or not link.column:
            continue
        if any(GAP in text or len(text) > MAX_LABEL_CHARACTERS for text in link):
            continue
        safe[placed] -= 1
        values.append(ImageTableValue(**link._asdict(), box=_region(placed[1:])))
    return tuple(values), read.unclear + len(read.placed) - len(values)


def _edges(region: PageRegion) -> tuple[float, float, float, float]:
    return region.left, region.top, region.right, region.bottom


def _region(box: Sequence[float]) -> PageRegion:
    """Rounding may move an edge slightly outside the page."""
    left, top, right, bottom = (min(1.0, max(0.0, edge)) for edge in box)
    return PageRegion(left=left, top=top, right=right, bottom=bottom)
