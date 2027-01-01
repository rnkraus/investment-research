"""Strict private extraction protocol. No archive identifiers cross the parser boundary."""

import json
import re
from hashlib import sha256
from typing import Annotated, Final, Literal, Protocol, Self

from pydantic import Field, model_validator

from .html_transfer import HTML_LIMITS, Digest, ParserVersion, Size, _unique, _Wire
from .html_transfer import PARSER as PARSER

NORMALIZATION: Final = "sec-text-normalization-v1"
RUN_PARSER: Final = PARSER.replace("/", ":")
PREVIOUS_PARSER: Final = "sec-text-v3.11/selectolax-1.0.2"
_V310: Final = "sec-text-v3.10/selectolax-1.0.2"
_V39: Final = "sec-text-v3.9/selectolax-1.0.2"
_V38: Final = "sec-text-v3.8/selectolax-1.0.2"
_V37: Final = "sec-text-v3.7/selectolax-1.0.2"
_V36: Final = "sec-text-v3.6/selectolax-1.0.2"
CSS_RETRY_PARSER: Final = "sec-text-v3.5/selectolax-1.0.2"
CSS_RETRY_RUN_PARSER: Final = CSS_RETRY_PARSER.replace("/", ":")
PREVIOUS_RUN_PARSER: Final = PREVIOUS_PARSER.replace("/", ":")
# A stored result is readable only with its own run version, never a mixed pair.
READABLE_PARSERS: Final = (
    (RUN_PARSER, PARSER),
    (PREVIOUS_RUN_PARSER, PREVIOUS_PARSER),
    (_V310.replace("/", ":"), _V310),
    (_V39.replace("/", ":"), _V39),
    (_V38.replace("/", ":"), _V38),
    (_V37.replace("/", ":"), _V37),
    (_V36.replace("/", ":"), _V36),
    (CSS_RETRY_RUN_PARSER, CSS_RETRY_PARSER),
)
type Count = Annotated[int, Field(ge=0, le=100000)]
type Positive = Annotated[int, Field(gt=0, le=100000)]
type Warning = Literal[
    "white_text",
    "unknown_tag",
    "image_omitted",
    "text_free_translation",
    "stylesheet",
    "external_stylesheet",
    "translated_text",
    "ambiguous_position",
    "unsupported_css",
    "withheld_indent",
    "withheld_css",
    "text_free_indent",
    "empty",
    "mostly_excluded",
    "sparse_text",
]
type Exclusion = Literal[
    "head",
    "style",
    "template",
    "title",
    "meta",
    "link",
    "noscript",
    "ix_header",
    "ix_hidden",
    "ix_references",
    "ix_resources",
    "ix_relationship",
    "xbrli_context",
    "xbrli_unit",
    "link_schemaref",
    "link_footnotelink",
    "hidden_attribute",
    "display_none",
    "opacity_zero",
    "visibility_hidden",
    "zero_font",
    "transparent",
]


class ExtractRequest(_Wire):
    protocol: Literal["v3"]
    operation: Literal["extract"]
    parser: ParserVersion
    configuration: Literal["sec-text-normalization-v1"]
    policy: Literal["sec-html-v1"]
    limit: Size
    character_limit: Annotated[int, Field(gt=0, le=2000000)]
    original_size: Size
    original_sha256: Digest

    @property
    def response_limit(self) -> int:
        return 65536 + 512 * HTML_LIMITS.blocks + 6 * self.character_limit

    def verify(self, body: bytes) -> None:
        if (
            not len(body) == self.original_size <= self.limit
            or sha256(body).hexdigest() != self.original_sha256
        ):
            raise ValueError("unbound original")

    @classmethod
    def create(cls, size: int, digest: str, limit: int, characters: int) -> Self:
        return cls(
            protocol="v3",
            operation="extract",
            parser=PARSER,
            configuration=NORMALIZATION,
            policy="sec-html-v1",
            limit=limit,
            character_limit=characters,
            original_size=size,
            original_sha256=digest,
        )


type CountOffset = Annotated[int, Field(ge=0, le=2000000)]


class ExtractBlock(_Wire):
    ordinal: Count
    kind: Literal["PARAGRAPH", "HEADING", "LIST_ITEM", "TABLE"]
    start_character: CountOffset
    end_character: CountOffset
    text: Annotated[str, Field(min_length=1, max_length=4000, repr=False)]
    digest: Digest
    cell: list[Positive] | None
    continues_paragraph: bool
    # First column, end column and row span as displayed. Missing if the layout is not certain.
    grid: list[Positive] | None = Field(default=None, exclude_if=lambda grid: grid is None)

    @model_validator(mode="after")
    def check_block(self) -> Self:
        if (
            not self.text.strip()
            or self.text != self.text.strip(" ")
            or re.search(r"  |[\x00\t\r\n\f\u00a0]", self.text)
            or len(self.text) != self.end_character - self.start_character
            or self.digest != sha256(self.text.encode()).hexdigest()
        ):
            raise ValueError("invalid canonical text")
        if (self.kind == "TABLE") != (self.cell is not None):
            raise ValueError("invalid cell kind")
        if self.cell is not None and (
            len(self.cell) != 3
            or self.cell[0] > HTML_LIMITS.tables
            or self.cell[2] > HTML_LIMITS.cells
        ):
            raise ValueError("invalid position")
        if self.grid is not None and (
            self.cell is None
            or len(self.grid) != 3
            or not self.grid[0] < self.grid[1] <= HTML_LIMITS.slots + 1
            or self.grid[2] > HTML_LIMITS.slots
        ):
            raise ValueError("invalid displayed position")
        return self


class ExtractDiagnostics(_Wire):
    input_bytes: Size
    nodes: Positive
    text_nodes: Count
    included_nodes: Count
    excluded: dict[Exclusion, Positive]
    warnings: dict[Warning, Positive]
    candidates: Annotated[int, Field(ge=0, le=HTML_LIMITS.blocks)]
    output_characters: CountOffset
    output_blocks: Annotated[int, Field(ge=0, le=HTML_LIMITS.blocks)]
    patterns_truncated: bool = False
    patterns: dict[Digest, list[Count]] = Field(default_factory=dict, max_length=64)
    withheld_ordinals: Annotated[list[Count], Field(max_length=HTML_LIMITS.blocks)]

    @model_validator(mode="after")
    def check_withheld(self) -> Self:
        indices = self.withheld_ordinals
        detailed = {i for group in self.patterns.values() for i in group}
        memberships = sum(map(len, self.patterns.values()))
        if (
            bool(indices) != bool({"withheld_indent", "withheld_css"} & self.warnings.keys())
            or ("withheld_css" in self.warnings and not self.patterns)
            or memberships > 20000
            or (
                self.patterns_truncated
                and (not self.patterns or (len(self.patterns) < 64 and memberships < 20000))
            )
            or not detailed.issubset(indices)
            or any(not v or sorted(set(v)) != v for v in self.patterns.values())
            or (self.patterns and not self.patterns_truncated and detailed != set(indices))
            or indices != sorted(set(indices))
            or (indices and indices[-1] >= self.output_blocks)
            or (indices and len(indices) == self.output_blocks)
        ):
            raise ValueError("invalid withheld block set")
        return self

    @property
    def expected_status(self) -> str:
        review = set(self.warnings) - {
            "white_text",
            "unknown_tag",
            "image_omitted",
            "text_free_translation",
            "withheld_indent",
            "withheld_css",
            "text_free_indent",
        }
        if review:
            return "REVIEW_REQUIRED"
        return "SUCCESS_WITH_WARNINGS" if self.warnings else "SUCCESS"


class ExtractionResult(_Wire):
    request: ExtractRequest
    status: Literal["SUCCESS", "SUCCESS_WITH_WARNINGS", "REVIEW_REQUIRED"]
    diagnostics: ExtractDiagnostics
    blocks: Annotated[list[ExtractBlock], Field(max_length=HTML_LIMITS.blocks, repr=False)]

    @model_validator(mode="after")
    def verify_result(self) -> Self:
        d = self.diagnostics
        withheld = set(d.withheld_ordinals)
        if (
            (self.request.parser == PARSER and bool(withheld) != bool(d.patterns))
            or self.status != d.expected_status
            or (withheld and self.status == "REVIEW_REQUIRED")
            or d.input_bytes != self.request.original_size
            or d.text_nodes > d.nodes
            or d.included_nodes + sum(d.excluded.values()) != d.text_nodes
            or d.candidates > d.nodes - d.text_nodes
            or d.warnings.get("image_omitted", 0) + d.candidates > d.nodes - d.text_nodes
            or any(n > d.nodes for n in d.warnings.values())
            or sum(not block.continues_paragraph for block in self.blocks) > d.included_nodes
            or d.output_blocks != len(self.blocks)
            or ("empty" in d.warnings) != (not self.blocks)
            or (self.blocks and not d.included_nodes)
        ):
            raise ValueError("invalid diagnostics")
        offset = 0
        last_cell = None
        minimum_cells = 0
        for index, block in enumerate(self.blocks):
            same_unit = block.continues_paragraph or (
                block.cell is not None and block.cell == last_cell
            )
            if index and same_unit and (index in withheld) != (index - 1 in withheld):
                raise ValueError("partial paragraph or cell")
            if (
                block.ordinal != index
                or block.start_character != offset
                or block.end_character > self.request.character_limit
            ):
                raise ValueError("invalid block sequence")
            if block.continues_paragraph:
                if (
                    not index
                    or block.kind not in {"PARAGRAPH", "LIST_ITEM", "TABLE"}
                    or self.blocks[index - 1].kind != block.kind
                    or self.blocks[index - 1].cell != block.cell
                ):
                    raise ValueError("invalid continuation")
                previous = self.blocks[index - 1]
                if len(previous.text) + 1 + len(block.text.partition(" ")[0]) <= 4000:
                    raise ValueError("premature continuation")
            if block.cell:
                # Coordinates include empty cells. Each skipped column still
                # consumes a candidate, while fragments may share one cell.
                table, row, column = block.cell
                if last_cell and block.cell[:2] == last_cell[:2]:
                    minimum_cells += column - last_cell[2]
                else:
                    minimum_cells += column
                if (
                    minimum_cells > d.candidates
                    or table + row + d.candidates + d.text_nodes > d.nodes
                ):
                    raise ValueError("impossible table coordinates")
                if block.cell == last_cell and block.grid != self.blocks[index - 1].grid:
                    raise ValueError("inconsistent displayed position")
                if last_cell and (
                    block.cell < last_cell
                    or (block.cell == last_cell and self.blocks[index - 1].cell != last_cell)
                ):
                    raise ValueError("invalid cell order")
                last_cell = block.cell
            offset = block.end_character + 1
        if sum(len(b.text) for b in self.blocks) != d.output_characters:
            raise ValueError("invalid text count")
        return self

    @property
    def publishable_blocks(self) -> list[ExtractBlock]:
        if self.status == "REVIEW_REQUIRED":
            return []
        withheld = set(self.diagnostics.withheld_ordinals)
        return [block for block in self.blocks if block.ordinal not in withheld]

    @classmethod
    def checked(cls, raw: bytes, request: ExtractRequest) -> Self:
        if len(raw) > request.response_limit:
            raise ValueError("oversized extraction")
        parsed = cls.model_validate(json.loads(raw.decode("utf-8"), object_pairs_hook=_unique))
        if parsed.request != request:
            raise ValueError("stale extraction")
        return parsed


class HtmlExtractor(Protocol):
    def extract(
        self, body: bytes, request: ExtractRequest, *, deadline: float
    ) -> ExtractionResult: ...
