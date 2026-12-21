"""Strict private extraction protocol. No archive identifiers cross the parser boundary."""

import json
import re
from hashlib import sha256
from typing import Annotated, Final, Literal, Protocol, Self

from pydantic import Field, model_validator

from .html_transfer import Digest, Size, _unique, _Wire

PARSER: Final = "sec-text-v3.3/selectolax-1.0.2"
NORMALIZATION: Final = "sec-text-normalization-v1"
RUN_PARSER: Final = PARSER.replace("/", ":")
type Count = Annotated[int, Field(ge=0, le=100000)]
type Positive = Annotated[int, Field(gt=0, le=100000)]
type Warning = Literal[
    "unknown_tag",
    "image_omitted",
    "text_free_translation",
    "stylesheet",
    "external_stylesheet",
    "translated_text",
    "unsupported_css",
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
    parser: Literal["sec-text-v3.3/selectolax-1.0.2"]
    configuration: Literal["sec-text-normalization-v1"]
    policy: Literal["sec-html-v1"]
    limit: Size
    character_limit: Annotated[int, Field(gt=0, le=2000000)]
    original_size: Size
    original_sha256: Digest

    @property
    def response_limit(self) -> int:
        return 65536 + 512 * 20000 + 6 * self.character_limit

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
            len(self.cell) != 3 or self.cell[0] > 256 or self.cell[2] > 20000
        ):
            raise ValueError("invalid position")
        return self


class ExtractDiagnostics(_Wire):
    input_bytes: Size
    nodes: Positive
    text_nodes: Count
    included_nodes: Count
    excluded: dict[Exclusion, Positive]
    warnings: dict[Warning, Positive]
    candidates: Annotated[int, Field(ge=0, le=20000)]
    output_characters: CountOffset
    output_blocks: Annotated[int, Field(ge=0, le=20000)]


class ExtractionResult(_Wire):
    request: ExtractRequest
    status: Literal["SUCCESS", "SUCCESS_WITH_WARNINGS", "REVIEW_REQUIRED"]
    diagnostics: ExtractDiagnostics
    blocks: Annotated[list[ExtractBlock], Field(max_length=20000, repr=False)]

    @model_validator(mode="after")
    def verify_result(self) -> Self:
        d = self.diagnostics
        review = set(d.warnings) - {"unknown_tag", "image_omitted", "text_free_translation"}
        expected = (
            "REVIEW_REQUIRED" if review else "SUCCESS_WITH_WARNINGS" if d.warnings else "SUCCESS"
        )
        if (
            self.status != expected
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
            if (
                block.ordinal != index
                or block.start_character != offset
                or block.end_character > self.request.character_limit
            ):
                raise ValueError("invalid block sequence")
            if block.continues_paragraph:
                if (
                    not index
                    or block.kind != "PARAGRAPH"
                    or self.blocks[index - 1].kind != "PARAGRAPH"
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
