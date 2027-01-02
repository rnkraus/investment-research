"""Reconstruct processing intervals from the request and its attributed calls."""

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.domain import (
    ProviderOperation,
    ProviderOperationKind,
    ResearchTiming,
)


@dataclass(frozen=True, slots=True)
class RequestWindow:
    started: datetime
    retrieved: datetime
    answered: datetime | None


type WindowReader = Callable[[WorkspaceContext, Collection[UUID]], Mapping[UUID, RequestWindow]]
_MS = timedelta(milliseconds=1)
_REWRITE = ProviderOperationKind.FOLLOW_UP_REWRITE
_SEARCH = {
    ProviderOperationKind.QUERY_PLANNING,
    ProviderOperationKind.QUERY_EMBEDDING,
    ProviderOperationKind.RERANKING,
}
_ANSWER = {ProviderOperationKind.ANSWER_GENERATION, ProviderOperationKind.STATEMENT_SUPPORT}


def processing_time(
    attempts: tuple[ProviderOperation, ...],
    window: RequestWindow | None,
    *,
    temporary_end: datetime | None = None,
) -> ResearchTiming | None:
    """Subtract measured calls from their containing phase, leaving preparation and overhead."""
    if not attempts:
        return None
    stages: dict[str, int] = {}
    # Rewriting runs before admission. Do not include time spent waiting for user confirmation.
    # An incognito rewrite is reported separately and combined once by the client.
    rewrite_ms = 0
    intervals: list[tuple[int, int, ProviderOperationKind]] = []
    for call in attempts:
        if call.completed_at is None or call.duration_ms is None:
            return None
        if call.operation is _REWRITE:
            rewrite_ms += call.duration_ms
            stages[_REWRITE.value] = rewrite_ms
            continue
        if window is None or call.operation not in _SEARCH | _ANSWER:
            return None
        # started_at precedes budget reservation. The monotonic timer starts after it.
        stop = (call.completed_at - window.started) // _MS
        intervals.append((stop - call.duration_ms, stop, call.operation))
    if not intervals:
        # A standalone rewrite has no retrieval window. It is never a full answer.
        if window is not None:
            return None
        return ResearchTiming(total_ms=rewrite_ms, stages_ms=stages)
    if window is None or (end := temporary_end or window.answered) is None:
        return None
    if not window.started <= window.retrieved <= end:
        return None
    retrieval = (window.retrieved - window.started) // _MS
    total = (end - window.started) // _MS
    stages["RETRIEVAL"] = retrieval
    stages["OTHER"] = total - retrieval
    # Count the union of overlapping group intervals, retaining gaps and serial retries.
    cursor = 0
    for start, stop, kind in sorted(intervals):
        lower, upper = (0, retrieval) if kind in _SEARCH else (retrieval, total)
        if start < lower - 1 or stop > upper or stop < lower:
            return None
        elapsed = max(0, stop - max(cursor, start, lower))
        cursor = max(cursor, stop)
        stages[kind.value] = stages.get(kind.value, 0) + elapsed
        stages["RETRIEVAL" if kind in _SEARCH else "OTHER"] -= elapsed
    return ResearchTiming(total_ms=total + rewrite_ms, stages_ms=stages)
