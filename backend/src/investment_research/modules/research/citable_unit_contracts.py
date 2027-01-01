"""Immutable, request-scoped source-unit contracts without persistence or provider access."""

import json
from collections.abc import Iterator, Mapping
from typing import Final, Literal, Self
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, model_validator

from investment_research.modules.documents.domain import (
    PAGE_LOCATORS,
    DocumentTitle,
    SourceAuthorName,
    SourceLocatorKind,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.domain import StructureBlock
from investment_research.modules.processing.html_chunking import MEMBERS
from investment_research.modules.processing.html_tables import HtmlTable
from investment_research.modules.processing.pdf_table_pairs import PdfTablePair
from investment_research.modules.processing.pdf_table_units import PdfTableUnitHeader
from investment_research.modules.processing.transcript_context import TranscriptSourceContext
from investment_research.modules.research.contracts import (
    AnswerGenerationInput,
    AnswerGenerationSource,
    CanonicalCandidateSource,
)
from investment_research.modules.research.domain import ResearchScopeError
from investment_research.modules.search.contracts import (
    M1_CONTEXT_CHARACTER_LIMIT,
)
from investment_research.modules.search.limits import MAX_CONTEXT_CHUNKS

M1_5_CITABLE_UNIT_POLICY_VERSION: Final = "m1-5-citable-units-en-v4"
M1_5_CITABLE_UNIT_CHARACTER_LIMIT = 800
M1_5_CITABLE_UNIT_LIMIT = 256


class CitableUnitError(ValueError):
    """A content-free catalog or reference failure; never authorizes evidence."""


class ImmutableCitableUnitContract(BaseModel):
    """Reject extra fields and hide source inputs in validation-error rendering."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class CitableUnitLimitDetails(ImmutableCitableUnitContract):
    """Content-free counters; unit_count records the first rejected unit, not the total."""

    kind: Literal["source_count", "context_characters", "unit_count", "input_metadata"]
    observed: int = Field(gt=0, strict=True)
    limit: int = Field(gt=0, strict=True)

    @model_validator(mode="after")
    def require_exceeded_limit(self) -> Self:
        if self.observed <= self.limit:
            raise ValueError("source-unit diagnostics must describe an exceeded limit")
        return self


class CitableUnitLimitError(CitableUnitError):
    """Catalog preparation exceeded an application-owned bound without source disclosure."""

    def __init__(self, message: str, *, details: CitableUnitLimitDetails | None = None) -> None:
        super().__init__(message)
        self.details = details


class CitableUnitKey(ImmutableCitableUnitContract):
    """Canonical range identity, independent of retrieval lane and request handle."""

    workspace_id: UUID
    document_version_id: UUID
    structure_block_id: UUID
    start_character: int = Field(ge=0, strict=True)
    end_character: int = Field(gt=0, strict=True)
    html_member: tuple[UUID, int] | None = None
    unit_policy_version: Literal["m1-5-citable-units-en-v4"] = M1_5_CITABLE_UNIT_POLICY_VERSION

    @model_validator(mode="after")
    def require_ordered_range(self) -> Self:
        """Offsets count Unicode code points and describe a nonempty half-open range."""

        if not 0 < self.end_character - self.start_character <= M1_5_CITABLE_UNIT_CHARACTER_LIMIT:
            raise ValueError("source-unit range must contain between 1 and 800 code points")
        return self

    def request_scoped_id(self, research_request_id: UUID) -> UUID:
        """Derive a reproducible handle, not a secret or authorization capability."""

        identity = json.dumps(
            [
                str(self.workspace_id),
                str(self.document_version_id),
                str(self.structure_block_id),
                self.start_character,
                self.end_character,
                self.unit_policy_version,
                *(
                    ["sec-html-citable-v1", str(self.html_member[0]), self.html_member[1]]
                    if self.html_member is not None
                    else []
                ),
            ],
            separators=(",", ":"),
        )
        return uuid5(research_request_id, identity)


class CitableUnitSource(ImmutableCitableUnitContract):
    """Pair a selected candidate with its independently loaded canonical block."""

    source: CanonicalCandidateSource = Field(repr=False)
    block: StructureBlock = Field(repr=False)
    html_tail: tuple[StructureBlock, ...] = Field(default=(), max_length=MEMBERS - 1, repr=False)
    transcript_contexts: tuple[TranscriptSourceContext, ...] = Field(default=(), repr=False)
    table_unit_header: PdfTableUnitHeader | None = Field(default=None, repr=False)
    table_pair: PdfTablePair | None = Field(default=None, repr=False)
    html_table: HtmlTable | None = Field(default=None, repr=False)
    html_periods: Mapping[UUID, str] = Field(default_factory=dict, repr=False)
    report_title: DocumentTitle | None = Field(default=None, repr=False)
    text_source_author: SourceAuthorName | None = Field(default=None, repr=False)

    def blocks(self) -> Iterator[tuple[int, StructureBlock]]:
        """Verified HTML and PDF mappings have one separator between consecutive blocks."""
        offset = 0
        for block in (self.block, *self.html_tail):
            yield offset, block
            offset += len(block.text) + 1

    @model_validator(mode="after")
    def require_exact_block_mapping(self) -> Self:
        """Keep single-block equality for legacy sources and lossless mapped member boundaries."""

        if (
            self.source.structure_block_id != self.block.id
            or self.source.document_version_id != self.block.document_version_id
            or self.source.source_locator_kind != self.block.source_locator_kind
            or self.source.page_number != self.block.page_number
            or (
                self.html_tail
                and self.source.source_locator_kind
                not in (SourceLocatorKind.HTML_BLOCK, SourceLocatorKind.PDF_PAGE)
            )
            or any(
                not any(
                    offset <= turn.start_character
                    and turn.end_character <= offset + len(block.text)
                    for offset, block in self.blocks()
                )
                for turn in self.transcript_contexts
            )
            or (
                self.table_unit_header is not None
                and self.block.source_locator_kind not in PAGE_LOCATORS
            )
            or (
                self.html_table is not None
                and self.block.source_locator_kind is not SourceLocatorKind.HTML_BLOCK
            )
            or not self.html_periods.keys() <= {block.id for _, block in self.blocks()}
            or (
                self.table_pair is not None
                and (
                    self.html_tail
                    or self.block.source_locator_kind is not SourceLocatorKind.PDF_PAGE
                )
            )
        ):
            raise ValueError("selected source does not match its complete canonical block")
        end = 0
        previous_ordinal = self.block.ordinal
        for offset, block in self.blocks():
            if (
                block.workspace_id != self.block.workspace_id
                or block.processing_run_id != self.block.processing_run_id
                or block.document_version_id != self.block.document_version_id
                or block.source_locator_kind != self.block.source_locator_kind
                or block.page_number != self.block.page_number
                or (
                    offset
                    and block.page_number is not None
                    and self.source.text[end:offset] != "\n"
                )
                or (offset and block.ordinal != previous_ordinal + 1)
                or (offset and self.source.text[end:offset] not in (" ", "\t", "\n"))
                or not self.source.text.startswith(block.text, offset)
            ):
                raise ValueError("selected source does not match its complete canonical block")
            previous_ordinal = block.ordinal
            end = offset + len(block.text)
        if end != len(self.source.text):
            raise ValueError("selected source does not match its complete canonical block")
        return self


class CitableSourceUnit(ImmutableCitableUnitContract):
    """One unchanged source slice and the candidate supplying its provenance."""

    source_unit_id: UUID
    key: CitableUnitKey
    retrieval_candidate_id: UUID
    text: str = Field(min_length=1, max_length=M1_5_CITABLE_UNIT_CHARACTER_LIMIT, repr=False)
    member_offset: int = Field(default=0, ge=0, strict=True)

    @property
    def chunk_start(self) -> int:
        return self.member_offset + self.key.start_character

    @property
    def chunk_end(self) -> int:
        return self.member_offset + self.key.end_character

    @model_validator(mode="after")
    def require_exact_range_length(self) -> Self:
        """Preserve whitespace inside the slice without accepting invisible units."""

        if not self.text.strip() or len(self.text) != (
            self.key.end_character - self.key.start_character
        ):
            raise ValueError("source-unit text must be visible and match its range length")
        if self.text[0].isspace() or self.text[-1].isspace():
            raise ValueError("source-unit range must exclude boundary whitespace")
        return self


class CitableUnitCatalog(ImmutableCitableUnitContract):
    """Bounded server-owned catalog; valid IDs are still unvalidated source suggestions."""

    workspace_id: UUID
    research_request_id: UUID
    unit_policy_version: Literal["m1-5-citable-units-en-v4"] = M1_5_CITABLE_UNIT_POLICY_VERSION
    sources: tuple[CitableUnitSource, ...] = Field(max_length=MAX_CONTEXT_CHUNKS, repr=False)
    units: tuple[CitableSourceUnit, ...] = Field(max_length=M1_5_CITABLE_UNIT_LIMIT, repr=False)

    @model_validator(mode="after")
    def require_complete_canonical_catalog(self) -> Self:
        """Reject mismatched scope, handles, provenance, text, order, and omitted content."""

        if sum(len(item.source.text) for item in self.sources) > M1_CONTEXT_CHARACTER_LIMIT:
            raise ValueError("source-unit catalog exceeds the context character limit")
        candidates = [item.source.retrieval_candidate_id for item in self.sources]
        chunks = [item.source.chunk_id for item in self.sources]
        members = [
            (item.source.retrieval_candidate_id, ordinal, offset, block)
            for item in self.sources
            for ordinal, (offset, block) in enumerate(item.blocks())
        ]
        blocks = [block.id for _, _, _, block in members]
        if any(len(values) != len(set(values)) for values in (candidates, chunks, blocks)):
            raise ValueError("source-unit catalog sources must be unique")
        if any(block.workspace_id != self.workspace_id for _, _, _, block in members):
            raise ValueError("source-unit catalog contains a foreign block")
        by_block = {
            block.id: (index, candidate, ordinal, offset, block)
            for index, (candidate, ordinal, offset, block) in enumerate(members)
        }
        previous_order = -1
        ends: dict[UUID, int] = dict.fromkeys(blocks, 0)
        handles: set[UUID] = set()
        for unit in self.units:
            member = by_block.get(unit.key.structure_block_id)
            if member is None:
                raise ValueError("source-unit catalog contains an invalid identity or provenance")
            order, candidate, ordinal, offset, block = member
            identity = (
                (candidate, ordinal)
                if block.source_locator_kind == SourceLocatorKind.HTML_BLOCK
                else None
            )
            if (
                unit.key.workspace_id != self.workspace_id
                or unit.key.document_version_id != block.document_version_id
                or unit.retrieval_candidate_id != candidate
                or unit.member_offset != offset
                or unit.key.html_member != identity
                or unit.source_unit_id != unit.key.request_scoped_id(self.research_request_id)
                or unit.source_unit_id in handles
            ):
                raise ValueError("source-unit catalog contains an invalid identity or provenance")
            start, end = unit.key.start_character, unit.key.end_character
            previous_end = ends[block.id]
            if (
                order < previous_order
                or start < previous_end
                or end > len(block.text)
                or block.text[previous_end:start].strip()
                or unit.text != block.text[start:end]
            ):
                raise ValueError("source-unit catalog contains invalid ranges or source text")
            handles.add(unit.source_unit_id)
            ends[block.id] = end
            previous_order = order
        if any(block.text[ends[block.id] :].strip() for _, _, _, block in members):
            raise ValueError("source-unit catalog must retain every visible source character")
        return self


class CitableAnswerGenerationInput(AnswerGenerationInput):
    """An existing generation input bound to its trusted request-scoped unit catalog."""

    context: WorkspaceContext = Field(repr=False)
    catalog: CitableUnitCatalog = Field(repr=False)

    @model_validator(mode="after")
    def require_matching_catalog(self) -> Self:
        """Reject mismatched request, workspace, ordering, provenance, or source content."""

        if (
            self.context.workspace_id != self.catalog.workspace_id
            or self.research_request_id != self.catalog.research_request_id
            or tuple(source.model_dump() for source in self.sources)
            != tuple(item.source.model_dump() for item in self.catalog.sources)
        ):
            raise ValueError("generation input must match its current scoped source-unit catalog")
        return self

    def require_scope(self, workspace_id: UUID) -> None:
        """Require this input's workspace and a still-valid catalog before any use."""

        if self.context.workspace_id != workspace_id:
            raise ResearchScopeError("citable generation input is outside the research workspace")
        self.revalidated()

    def revalidated(self) -> Self:
        """Rerun every input and nested catalog validator, which model copies skip."""

        try:
            return type(self).model_validate(
                {
                    **self.model_dump(),
                    "chat_context": self.chat_context.model_dump() if self.chat_context else None,
                }
            )
        except ValueError:
            raise CitableUnitError(
                "ID-selection generation input contains an invalid catalog"
            ) from None

    @classmethod
    def from_catalog(
        cls,
        *,
        context: WorkspaceContext,
        question: str,
        catalog: CitableUnitCatalog,
    ) -> Self:
        """Project the catalog's retained sources onto the existing application input."""

        return cls(
            research_request_id=catalog.research_request_id,
            question=question,
            sources=tuple(
                AnswerGenerationSource.model_validate(item.source.model_dump())
                for item in catalog.sources
            ),
            context=context,
            catalog=catalog,
        )
