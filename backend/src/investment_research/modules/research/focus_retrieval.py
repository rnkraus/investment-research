"""Combine independently qualified archive and focus hits before context selection."""

from itertools import zip_longest

from investment_research.modules.research.errors import ResearchSourceIneligibleError
from investment_research.modules.search.contracts import (
    LexicalSearchHit,
    LexicalSearchQuery,
    QualifiedDenseHit,
)
from investment_research.modules.search.domain import FocusVersion, RetrievalFilters


def focus_query(query: LexicalSearchQuery) -> LexicalSearchQuery | None:
    """Narrow only the document allowlist. Equal scopes reuse the archive lookup."""

    ids = tuple(pin.document_id for pin in query.filters.focus_versions)
    if not ids or set(ids) == set(query.filters.document_ids):
        return None
    scoped = RetrievalFilters.model_validate({**query.filters.model_dump(), "document_ids": ids})
    return query.model_copy(update={"filters": scoped})


def merge_hits[Hit: LexicalSearchHit | QualifiedDenseHit](
    archive: tuple[Hit, ...],
    focus: tuple[Hit, ...],
    pins: tuple[FocusVersion, ...],
    limit: int,
) -> tuple[Hit, ...]:
    """Interleave local ranks within one origin without summing scores across scopes."""

    versions = {pin.document_id: pin.document_version_id for pin in pins}
    for hit in focus:
        if versions.get(hit.document_id) != hit.document_version_id:
            raise ResearchSourceIneligibleError("focus documents unavailable")
    for hit in archive:
        if hit.document_id in versions and versions[hit.document_id] != hit.document_version_id:
            raise ResearchSourceIneligibleError("focus documents unavailable")

    # A shared hit uses its focus rank. Keep archive-only discoveries from a focus document.
    focused = {hit.chunk_id: hit for hit in focus}
    for hit in archive:
        shared = focused.get(hit.chunk_id)
        if shared is not None and (
            shared.document_version_id != hit.document_version_id
            or shared.document_id != hit.document_id
            or shared.structure_block_id != hit.structure_block_id
            or shared.text != hit.text
        ):
            raise ResearchSourceIneligibleError("focus documents unavailable")
        if hit.document_id in versions:
            focused.setdefault(hit.chunk_id, hit)
    supplementary = (hit for hit in archive if hit.document_id not in versions)
    return tuple(
        hit
        for pair in zip_longest(focused.values(), supplementary)
        for hit in pair
        if hit is not None
    )[:limit]
