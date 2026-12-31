"""Find pages by the text in their images, apart from the search for citable passages.

OCR text can be wrong. A hit only helps to open the original page. It has no chunk, so nothing
here can enter an answer or support a claim. See ADR-0029.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from pydantic import AwareDatetime, Field

from investment_research.modules.documents.domain import DocumentTitle
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.search.application import normalize_lexical_query
from investment_research.modules.search.contracts import ImmutableSearchContract
from investment_research.modules.search.domain import RetrievalFilters

IMAGE_TEXT_HIT_LIMIT = 10
IMAGE_TEXT_EXCERPT_LIMIT = 1_000
# A page must match half of the weight of all words that occur in any image. This keeps a page
# with one common word out of the result.
MIN_WORD_SHARE = 0.5
MAX_EXCERPT_LINES = 5


class ImageTextHit(ImmutableSearchContract):
    """One page whose images hold words of the question."""

    document_id: UUID
    document_version_id: UUID
    title: DocumentTitle
    published_at: AwareDatetime | None
    page_number: int = Field(ge=1)
    # A reading of the image. A number that OCR could not confirm is shown as [?].
    excerpt: str = Field(min_length=1, max_length=IMAGE_TEXT_EXCERPT_LIMIT, repr=False)


class ImageTextSearchReader(Protocol):
    def search(
        self,
        context: WorkspaceContext,
        *,
        normalized_query: str,
        filters: RetrievalFilters,
        limit: int,
    ) -> tuple[ImageTextHit, ...]:
        """Return pages of current, not deleted documents in this workspace, best first."""


@dataclass(frozen=True, slots=True)
class SearchImageTextService:
    reader: ImageTextSearchReader

    def search(
        self, context: WorkspaceContext, *, query: str, filters: RetrievalFilters
    ) -> tuple[ImageTextHit, ...]:
        return self.reader.search(
            context,
            normalized_query=normalize_lexical_query(query),
            filters=filters,
            limit=IMAGE_TEXT_HIT_LIMIT,
        )


def rank_pages[Key: tuple[Any, ...]](
    pages: Mapping[Key, frozenset[str]],
    weights: Mapping[str, float],
    limit: int,
    *,
    min_share: float = MIN_WORD_SHARE,
) -> tuple[Key, ...]:
    """Order pages by the weight of the words they hold and leave out weak matches."""
    scores = {key: _score(words, weights) for key, words in pages.items()}
    enough = min_share * sum(weights.values())
    ranked = sorted(
        (key for key, score in scores.items() if score > 0 and score >= enough),
        key=lambda key: (-scores[key], key),
    )
    return tuple(ranked[:limit])


def make_excerpt(lines: Sequence[tuple[str, frozenset[str]]], weights: Mapping[str, float]) -> str:
    """Show the best lines in reading order. A line stays whole, so that no number is cut."""
    order = sorted(range(len(lines)), key=lambda n: (-_score(lines[n][1], weights), n))
    chosen: list[int] = []
    left = IMAGE_TEXT_EXCERPT_LIMIT
    for number in order[:MAX_EXCERPT_LINES]:
        line, words = lines[number]
        if chosen and (not _score(words, weights) or len(line) >= left):
            continue
        chosen.append(number)
        left -= len(line) + 1
    text = "\n".join(lines[number][0] for number in sorted(chosen))
    if len(text) <= IMAGE_TEXT_EXCERPT_LIMIT:
        return text
    # Only a single line can be this long. End it after a complete word.
    return text[: IMAGE_TEXT_EXCERPT_LIMIT - 1].rpartition(" ")[0] + " …"


def _score(words: frozenset[str], weights: Mapping[str, float]) -> float:
    return sum(weights[word] for word in sorted(words & weights.keys()))
