"""Complete a selected part of a PDF table with its column labels or its continued rows."""

from collections.abc import Sequence, Set
from dataclasses import dataclass, field
from typing import NamedTuple
from uuid import UUID

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.processing.pdf_table_pairs import (
    TableMatch,
    closes_table,
    match_table,
)
from investment_research.modules.processing.pdf_table_values import asked_words
from investment_research.modules.search.contracts import (
    LexicalSearchHit,
    SelectedRetrievalCandidate,
)
from investment_research.modules.search.domain import RetrievalOrigin
from investment_research.modules.search.page_context import STRUCTURED_CONTEXT_LIMIT, structured_hit

# More added chunks displace more rows than they complete.
TABLE_PART_LIMIT = 2


@dataclass(frozen=True, slots=True)
class NearbyPdfChunk:
    """One eligible chunk before or after a selected chunk, with its distance in the chunk set."""

    anchor_id: UUID
    distance: int
    hit: LexicalSearchHit


class TableSelection(NamedTuple):
    """The completed selection and the chunks of every table that got an added part."""

    candidates: tuple[SelectedRetrievalCandidate, ...]
    parts: frozenset[UUID]


class _MissingPart(NamedTuple):
    """A chunk to add next to its selected partner. `words` tells how well its row is asked."""

    words: int
    partner: UUID
    hit: LexicalSearchHit
    after: bool


@dataclass(slots=True)
class _Completion:
    """Insert parts while they fit and give up only lower-ranked chunks without a partner."""

    kept: list[SelectedRetrievalCandidate]
    chunk_limit: int
    character_limit: int
    may_replace: bool
    paired: set[UUID] = field(default_factory=set)
    completed: set[UUID] = field(default_factory=set)
    added: int = 0

    def holds(self, chunk_id: UUID) -> bool:
        return any(item.chunk_id == chunk_id for item in self.kept)

    @property
    def is_full(self) -> bool:
        structured = sum(item.origin is RetrievalOrigin.STRUCTURED for item in self.kept)
        return self.added == TABLE_PART_LIMIT or structured >= STRUCTURED_CONTEXT_LIMIT

    def insert(self, part: LexicalSearchHit, partner: UUID, *, after: bool) -> None:
        """Put a part directly before or after its partner, or leave it out if it does not fit."""
        trial = list(self.kept)
        position = next(i for i, item in enumerate(trial) if item.chunk_id == partner)
        trial.insert(position + after, structured_hit(part))
        while (
            len(trial) > self.chunk_limit
            or sum(len(item.text) for item in trial) > self.character_limit
        ):
            last = next(
                (
                    index
                    for index in range(len(trial) - 1, position + 1, -1)
                    if trial[index].chunk_id not in self.paired
                ),
                None,
            )
            if last is None or not self.may_replace:
                return
            trial.pop(last)
        self.kept = trial
        self.added += 1
        self.paired |= {partner, part.chunk_id}
        self.completed |= {partner, part.chunk_id}


def complete_tables(
    question: str,
    selected: tuple[SelectedRetrievalCandidate, ...],
    earlier: Sequence[NearbyPdfChunk],
    later: Sequence[NearbyPdfChunk],
    *,
    chunk_limit: int,
    character_limit: int,
    may_replace: bool,
) -> TableSelection:
    """Add continued rows after their column labels and missing column labels before their rows.

    The part for the row that the question names best comes first. Between equal ones, labels come
    first, because their row is already selected. A part is left out if it does not fit.
    Chunks of a pair are never given up for another one.
    """
    completion = _Completion(list(selected), chunk_limit, character_limit, may_replace)
    known = {item.chunk_id for item in selected}
    missing: list[_MissingPart] = []
    for row in selected:
        heading = _heading(
            question, row, [each for each in earlier if each.anchor_id == row.chunk_id]
        )
        if heading is None:
            continue
        words, labels = heading
        if labels.chunk_id in known:
            completion.paired |= {row.chunk_id, labels.chunk_id}
        else:
            missing.append(_MissingPart(words, row.chunk_id, labels, after=False))
    for item in selected:
        nearby = [each for each in later if each.anchor_id == item.chunk_id]
        if (found := _continuation(question, item, nearby, known)) is not None:
            words, rows = found
            missing.append(_MissingPart(words, item.chunk_id, rows, after=True))
    # The order of equal parts follows the rank of the selected chunk.
    for part in sorted(missing, key=lambda each: -each.words):
        if completion.holds(part.partner) and completion.holds(part.hit.chunk_id):
            completion.paired |= {part.partner, part.hit.chunk_id}
        elif completion.holds(part.partner) and not completion.is_full:
            completion.insert(part.hit, part.partner, after=part.after)
    return TableSelection(
        tuple(
            item.model_copy(update={"selection_rank": rank})
            for rank, item in enumerate(completion.kept, 1)
        ),
        frozenset(completion.completed),
    )


def _in_order(
    anchor: SelectedRetrievalCandidate, nearby: Sequence[NearbyPdfChunk]
) -> list[tuple[int, LexicalSearchHit]]:
    """Return the chunks by distance with their pages, or nothing if one of them is missing.

    A gap could hide another heading.
    """
    ordered = sorted(nearby, key=lambda item: item.distance)
    if (
        anchor.source_locator_kind is not SourceLocatorKind.PDF_PAGE
        or anchor.page_number is None
        or [item.distance for item in ordered] != list(range(1, len(ordered) + 1))
    ):
        return []
    chunks = []
    for item in ordered:
        if (
            item.hit.source_locator_kind is not SourceLocatorKind.PDF_PAGE
            or item.hit.document_version_id != anchor.document_version_id
            or item.hit.page_number is None
        ):
            return []
        chunks.append((item.hit.page_number, item.hit))
    return chunks


def _heading(
    question: str, row: SelectedRetrievalCandidate, earlier: Sequence[NearbyPdfChunk]
) -> tuple[int, LexicalSearchHit] | None:
    """Find the labels for the rows of a chunk and how well the question names one of them."""
    chunks = _in_order(row, earlier)[::-1]
    match = match_table([(page, hit.text) for page, hit in chunks], row.page_number or 0, row.text)
    if match is None:
        return None
    words = asked_words(row.text[: match.rows_end], len(match.columns), question)
    return words, chunks[match.position][1]


def _continuation(
    question: str,
    heading: SelectedRetrievalCandidate,
    later: Sequence[NearbyPdfChunk],
    known: Set[UUID],
) -> tuple[int, LexicalSearchHit] | None:
    """Find the later rows that use the labels of this chunk and that the question names best.

    Return nothing if the labels stand above a better row in their own chunk.
    """
    best: tuple[int, LexicalSearchHit] | None = None
    match: TableMatch | None = None
    read = [(heading.page_number or 0, heading.text)]
    for page, hit in _in_order(heading, later):
        found = match_table(read, page, hit.text)
        read.append((page, hit.text))
        if found is not None and found.position == 0:
            match = found
            words = asked_words(hit.text[: found.rows_end], len(found.columns), question)
            longest = best[0] if best else 0
            # An equally good row that is already selected needs no second one.
            if words > longest or (0 < words == longest and hit.chunk_id in known):
                best = words, hit
        if closes_table(hit.text):
            break
    if best is None or match is None:
        return None
    own = asked_words(heading.text[match.label_end :], len(match.columns), question)
    # The same label in both parts is unclear, so the answer model needs to see both.
    return None if own > best[0] else best
