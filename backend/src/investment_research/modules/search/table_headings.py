"""Add the chunk that holds the column labels of a selected table chunk."""

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from uuid import UUID

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.processing.pdf_table_pairs import match_table
from investment_research.modules.search.contracts import (
    LexicalSearchHit,
    SelectedRetrievalCandidate,
)
from investment_research.modules.search.domain import RetrievalOrigin
from investment_research.modules.search.page_context import STRUCTURED_CONTEXT_LIMIT, structured_hit

# More headings displace more rows than they complete.
TABLE_HEADING_LIMIT = 2


@dataclass(frozen=True, slots=True)
class EarlierPdfChunk:
    """One eligible chunk before a selected chunk, with its distance in the chunk set."""

    anchor_id: UUID
    distance: int
    hit: LexicalSearchHit


def add_table_headings(
    selected: tuple[SelectedRetrievalCandidate, ...],
    earlier: Sequence[EarlierPdfChunk],
    *,
    chunk_limit: int,
    character_limit: int,
    may_replace: bool,
) -> tuple[SelectedRetrievalCandidate, ...]:
    """Insert missing headings before their rows and give up only lower-ranked chunks for them.

    A heading is left out if it does not fit. Chunks of a pair are never given up for another one.
    """
    kept = list(selected)
    paired: set[UUID] = set()
    added = 0
    for row in selected:
        if row.chunk_id not in {item.chunk_id for item in kept}:
            continue
        heading = _heading(row, [item for item in earlier if item.anchor_id == row.chunk_id])
        if heading is None:
            continue
        if any(item.chunk_id == heading.chunk_id for item in kept):
            paired |= {row.chunk_id, heading.chunk_id}
            continue
        structured_count = sum(item.origin is RetrievalOrigin.STRUCTURED for item in kept)
        if added == TABLE_HEADING_LIMIT or structured_count >= STRUCTURED_CONTEXT_LIMIT:
            break
        trial = list(kept)
        position = next(i for i, item in enumerate(trial) if item.chunk_id == row.chunk_id)
        trial.insert(position, structured_hit(heading))
        while len(trial) > chunk_limit or sum(len(item.text) for item in trial) > character_limit:
            last = next(
                (
                    index
                    for index in range(len(trial) - 1, position + 1, -1)
                    if trial[index].chunk_id not in paired
                ),
                None,
            )
            if last is None or not may_replace:
                break
            trial.pop(last)
        else:
            kept = trial
            added += 1
            paired |= {row.chunk_id, heading.chunk_id}
    return tuple(
        item.model_copy(update={"selection_rank": rank}) for rank, item in enumerate(kept, 1)
    )


def added_headings(
    before: Sequence[SelectedRetrievalCandidate], after: Sequence[SelectedRetrievalCandidate]
) -> frozenset[UUID]:
    """Return each heading that was added, together with the table chunk behind it."""
    known = {item.chunk_id for item in before}
    return frozenset(
        chunk_id
        for heading, row in pairwise(after)
        if heading.chunk_id not in known
        for chunk_id in (heading.chunk_id, row.chunk_id)
    )


def _heading(
    row: SelectedRetrievalCandidate, earlier: Sequence[EarlierPdfChunk]
) -> LexicalSearchHit | None:
    if row.source_locator_kind is not SourceLocatorKind.PDF_PAGE or row.page_number is None:
        return None
    ordered = sorted(earlier, key=lambda item: -item.distance)
    # A gap could hide another heading.
    if [item.distance for item in ordered] != list(range(len(ordered), 0, -1)):
        return None
    chunks: list[tuple[int, str]] = []
    for item in ordered:
        if (
            item.hit.source_locator_kind is not SourceLocatorKind.PDF_PAGE
            or item.hit.document_version_id != row.document_version_id
            or item.hit.page_number is None
        ):
            return None
        chunks.append((item.hit.page_number, item.hit.text))
    match = match_table(chunks, row.page_number, row.text)
    return None if match is None else ordered[match.position].hit
