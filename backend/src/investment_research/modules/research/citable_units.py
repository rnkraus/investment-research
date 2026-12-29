"""Deterministically prepare and resolve exact source units without provider or database calls."""

import re
from collections.abc import Iterator
from itertools import chain
from uuid import UUID

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.domain import StructureBlock
from investment_research.modules.research.citable_unit_contracts import (
    M1_5_CITABLE_UNIT_CHARACTER_LIMIT,
    M1_5_CITABLE_UNIT_LIMIT,
    CitableSourceUnit,
    CitableUnitCatalog,
    CitableUnitError,
    CitableUnitKey,
    CitableUnitLimitDetails,
    CitableUnitLimitError,
    CitableUnitSource,
)
from investment_research.modules.research.contracts import (
    M1_5_DEFAULT_STATEMENT_EVIDENCE_LIMIT,
    M1_5_STATEMENT_EVIDENCE_LIMIT,
    UnvalidatedEvidenceReference,
)
from investment_research.modules.search.contracts import (
    M1_CONTEXT_CHARACTER_LIMIT,
)
from investment_research.modules.search.limits import MAX_CONTEXT_CHUNKS

# This versioned heuristic preserves PDF wrapping; it is not a linguistic sentence parser.
_UNIT_BOUNDARY = re.compile(r"(?P<punctuation>[.?!]+)[\"'\u201d\u2019)\]}]*(?=\s|$)|\n[ \t]*\n")
_COUNTRY_ABBREVIATION = re.compile(r"(?<!\w)U\.[SK]\.(?!\w)", re.IGNORECASE)
_PDF_HEADING_CHARACTER_LIMIT = 80
_PDF_HEADING_WORD_LIMIT = 8
_PDF_TAIL_TARGET = 160


def _bounded_visible_ranges(
    text: str, start: int, end: int, *, pdf: bool = False
) -> Iterator[tuple[int, int]]:
    """Split a range at whitespace or the hard limit without rewriting any character."""

    while start < end:
        while start < end and text[start].isspace():
            start += 1
        if start == end:
            return
        split = min(start + M1_5_CITABLE_UNIT_CHARACTER_LIMIT, end)
        if split < end:
            whitespace = next(
                (position for position in range(split, start, -1) if text[position].isspace()),
                None,
            )
            if whitespace is not None:
                split = whitespace
                # Avoid stranding a few words after a hard PDF wrap. Keep both
                # spans within the original limit and preserve canonical offsets.
                if pdf and end - split < _PDF_TAIL_TARGET:
                    lower = max(start + 1, end - M1_5_CITABLE_UNIT_CHARACTER_LIMIT)
                    split = next(
                        (
                            pos
                            for pos in range(end - _PDF_TAIL_TARGET, lower - 1, -1)
                            if text[pos].isspace()
                        ),
                        split,
                    )
        visible_end = split
        while visible_end > start and text[visible_end - 1].isspace():
            visible_end -= 1
        yield start, visible_end
        start = split


def _pdf_heading_end(text: str, start: int, end: int) -> int | None:
    """Recognize only a short uppercase first line followed by capitalized mixed-case prose."""

    while start < end and text[start].isspace():
        start += 1
    line_end = text.find("\n", start, end)
    if line_end == -1:
        return None
    heading = text[start:line_end].strip()
    following = text[line_end + 1 : end].lstrip()
    if (
        not heading.isupper()
        or len(heading) > _PDF_HEADING_CHARACTER_LIMIT
        or len(heading.split()) > _PDF_HEADING_WORD_LIMIT
        or heading.endswith(("-", "\u2013", "\u2014", ",", ";"))
        or not following
        or not following[0].isupper()
        or not any(character.islower() for character in following)
    ):
        return None
    return line_end


def citable_source_ranges(text: str, *, pdf: bool) -> Iterator[tuple[int, int]]:
    """Keep punctuation/closing characters and trim separators by moving offsets only."""

    # Prefer a wider exact span to cutting off a country abbreviation's continuation.
    # Explicit paragraphs, !/? punctuation, and the hard character limit still split units.
    abbreviation_periods = {match.end() - 1 for match in _COUNTRY_ABBREVIATION.finditer(text)}
    boundaries = (
        boundary.end()
        for boundary in _UNIT_BOUNDARY.finditer(text)
        if boundary.group("punctuation") != "." or boundary.start() not in abbreviation_periods
    )
    start = 0
    for end in chain(boundaries, (len(text),)):
        heading_end = _pdf_heading_end(text, start, end) if pdf else None
        if heading_end is not None:
            yield from _bounded_visible_ranges(text, start, heading_end)
            start = heading_end + 1
        yield from _bounded_visible_ranges(text, start, end, pdf=pdf)
        start = end


def citable_block_ranges(block: StructureBlock) -> Iterator[tuple[int, int]]:
    """Split a block. A row read from an image stays whole, so a value keeps its labels."""

    if block.source_locator_kind is not SourceLocatorKind.PDF_IMAGE_REGION:
        yield from citable_source_ranges(
            block.text, pdf=block.source_locator_kind is SourceLocatorKind.PDF_PAGE
        )
        return
    start = 0
    for row in block.text.split("\n"):
        yield start, start + len(row)
        start += len(row) + 1


def build_citable_unit_catalog(
    *,
    context: WorkspaceContext,
    research_request_id: UUID,
    sources: tuple[CitableUnitSource, ...],
) -> CitableUnitCatalog:
    """Prepare units from already-qualified selected sources, not new authorization proof."""

    if len(sources) > MAX_CONTEXT_CHUNKS:
        raise CitableUnitLimitError(
            "source-unit preparation exceeds the source limit",
            details=CitableUnitLimitDetails(
                kind="source_count", observed=len(sources), limit=MAX_CONTEXT_CHUNKS
            ),
        )
    characters = sum(len(item.source.text) for item in sources)
    if characters > M1_CONTEXT_CHARACTER_LIMIT:
        raise CitableUnitLimitError(
            "source-unit preparation exceeds the context character limit",
            details=CitableUnitLimitDetails(
                kind="context_characters", observed=characters, limit=M1_CONTEXT_CHARACTER_LIMIT
            ),
        )

    retained: list[CitableUnitSource] = []
    units: list[CitableSourceUnit] = []
    by_block: dict[UUID, CitableUnitSource] = {}
    by_candidate: dict[UUID, CitableUnitSource] = {}
    for item in sources:
        if item.block.workspace_id != context.workspace_id:
            raise CitableUnitError("source-unit preparation contains a foreign source")
        candidate_id = item.source.retrieval_candidate_id
        previous_candidate = by_candidate.get(candidate_id)
        if previous_candidate is not None and previous_candidate != item:
            raise CitableUnitError("source-unit preparation has inconsistent candidate provenance")
        by_candidate[candidate_id] = item
        previous_block = by_block.get(item.block.id)
        if previous_block is not None:
            if (
                previous_block.block != item.block
                or previous_block.html_tail != item.html_tail
                or previous_block.source.text != item.source.text
                or previous_block.source.document_id != item.source.document_id
            ):
                raise CitableUnitError("source-unit preparation has inconsistent block provenance")
            # Both selected lanes can expose one complete block. The first owns provenance.
            continue
        by_block[item.block.id] = item
        retained.append(item)
        for ordinal, (offset, block) in enumerate(item.blocks()):
            for start, end in citable_block_ranges(block):
                if len(units) == M1_5_CITABLE_UNIT_LIMIT:
                    raise CitableUnitLimitError(
                        "source-unit preparation exceeds the unit limit",
                        details=CitableUnitLimitDetails(
                            kind="unit_count",
                            observed=len(units) + 1,
                            limit=M1_5_CITABLE_UNIT_LIMIT,
                        ),
                    )
                key = CitableUnitKey(
                    workspace_id=context.workspace_id,
                    document_version_id=block.document_version_id,
                    structure_block_id=block.id,
                    html_member=(candidate_id, ordinal)
                    if block.source_locator_kind == SourceLocatorKind.HTML_BLOCK
                    else None,
                    start_character=start,
                    end_character=end,
                )
                units.append(
                    CitableSourceUnit(
                        source_unit_id=key.request_scoped_id(research_request_id),
                        key=key,
                        member_offset=offset,
                        retrieval_candidate_id=candidate_id,
                        text=block.text[start:end],
                    )
                )
    return CitableUnitCatalog(
        workspace_id=context.workspace_id,
        research_request_id=research_request_id,
        sources=tuple(retained),
        units=tuple(units),
    )


def resolve_citable_unit_ids(
    *,
    context: WorkspaceContext,
    research_request_id: UUID,
    catalog: CitableUnitCatalog,
    source_unit_ids: tuple[UUID, ...],
    statement_evidence_limit: int = M1_5_DEFAULT_STATEMENT_EVIDENCE_LIMIT,
) -> tuple[UnvalidatedEvidenceReference, ...]:
    """Resolve one statement's supplied IDs without fuzzy matching or evidence authorization."""

    if (
        catalog.workspace_id != context.workspace_id
        or catalog.research_request_id != research_request_id
    ):
        raise CitableUnitError("source-unit catalog does not belong to the current request scope")
    if not 1 <= len(source_unit_ids) <= statement_evidence_limit <= M1_5_STATEMENT_EVIDENCE_LIMIT:
        raise CitableUnitError(
            f"a statement must select between 1 and {statement_evidence_limit} source units"
        )
    if len(source_unit_ids) != len(set(source_unit_ids)):
        raise CitableUnitError("a statement must select distinct source units")
    by_id = {unit.source_unit_id: unit for unit in catalog.units}
    references: list[UnvalidatedEvidenceReference] = []
    for source_unit_id in source_unit_ids:
        unit = by_id.get(source_unit_id)
        if unit is None:
            raise CitableUnitError("selected source unit is not in the current catalog")
        references.append(
            UnvalidatedEvidenceReference(
                retrieval_candidate_id=unit.retrieval_candidate_id,
                start_character=unit.chunk_start,
                end_character=unit.chunk_end,
                exact_text=unit.text,
            )
        )
    return tuple(references)
