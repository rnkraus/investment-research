"""Add table rows that were read from images to the final selection of an answer.

The text layer stays the main source. Rows from images only fill free space or replace the
lowest-ranked passages. The search text of whole images never gets here, see ADR-0029.
"""

from collections.abc import Mapping, Sequence
from typing import Final, NamedTuple
from uuid import UUID

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.search.contracts import (
    LexicalSearchHit,
    SelectedRetrievalCandidate,
)
from investment_research.modules.search.domain import RetrievalOrigin
from investment_research.modules.search.page_context import STRUCTURED_CONTEXT_LIMIT, structured_hit

IMAGE_EVIDENCE_LIMIT: Final = 2
# Enough hits to leave out those of another company.
IMAGE_EVIDENCE_SEARCH_LIMIT: Final = 10
# The page must hold half of the weight of all question words that occur in any image. The
# same share was measured for the search in the text of images.
MIN_WORD_SHARE: Final = 0.5


class ImageRowWords(NamedTuple):
    """The words of the question in the citable rows, and on the whole page around them."""

    rows: frozenset[str]
    page: frozenset[str]


def rank_image_rows(
    found: Mapping[UUID, ImageRowWords], weights: Mapping[str, float]
) -> dict[UUID, float]:
    """Order chunks by their words. The rows themselves need one, so a title alone is no hit."""

    def score(words: frozenset[str]) -> float:
        return sum(weights[word] for word in sorted(words & weights.keys()))

    enough = MIN_WORD_SHARE * sum(weights.values())
    scores = {
        chunk_id: score(words.page) + score(words.rows)
        for chunk_id, words in found.items()
        if score(words.rows) > 0 and score(words.page) >= enough
    }
    best = sorted(scores, key=lambda chunk_id: (-scores[chunk_id], chunk_id))
    return {chunk_id: scores[chunk_id] for chunk_id in best[:IMAGE_EVIDENCE_SEARCH_LIMIT]}


def add_image_evidence(
    selected: tuple[SelectedRetrievalCandidate, ...],
    hits: Sequence[LexicalSearchHit],
    *,
    chunk_limit: int,
    character_limit: int,
    may_replace: bool,
    keep: frozenset[UUID] = frozenset(),
) -> tuple[SelectedRetrievalCandidate, ...]:
    """Append the best rows and give up only passages of the lower half for them.

    The passages in `keep` stay, such as a table and the heading that was added for it. The rows
    come last. If an answer has to drop sources, it drops them first.
    """
    kept = list(selected)
    protected = max(len(selected) // 2, 1)
    for hit in hits[:IMAGE_EVIDENCE_LIMIT]:
        trial = [*kept, structured_hit(hit)]
        while (
            len(trial) > chunk_limit
            or sum(len(item.text) for item in trial) > character_limit
            or sum(item.origin is RetrievalOrigin.STRUCTURED for item in trial)
            > STRUCTURED_CONTEXT_LIMIT
        ):
            last = next(
                (
                    index
                    for index in range(len(trial) - 1, protected - 1, -1)
                    if trial[index].chunk_id not in keep
                    and trial[index].source_locator_kind is not SourceLocatorKind.PDF_IMAGE_REGION
                ),
                None,
            )
            if last is None or not may_replace:
                break
            trial.pop(last)
        else:
            kept = trial
    return tuple(
        item.model_copy(update={"selection_rank": rank}) for rank, item in enumerate(kept, 1)
    )
