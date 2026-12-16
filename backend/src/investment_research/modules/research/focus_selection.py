"""Choose whole passages by scope without changing the order used for audit."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from investment_research.modules.research.errors import ResearchSourceIneligibleError
from investment_research.modules.search.contracts import SelectedRetrievalCandidate
from investment_research.modules.search.domain import FocusVersion


class Passage(Protocol):
    @property
    def document_id(self) -> UUID: ...
    @property
    def document_version_id(self) -> UUID: ...
    @property
    def chunk_id(self) -> UUID: ...
    @property
    def text(self) -> str: ...


@dataclass(frozen=True, slots=True)
class FocusPolicy:
    """Target slots per eight, scaled to the effective cap, including shortlists."""

    pins: tuple[FocusVersion, ...]
    target: int = 5

    def __post_init__(self) -> None:
        if type(self.target) is not int or not 1 <= self.target <= 7:
            raise ValueError("focus target must be an integer from 1 to 7")

    def focused(self, hit: Passage) -> bool:
        for pin in self.pins:
            if pin.document_id == hit.document_id:
                if pin.document_version_id != hit.document_version_id:
                    raise ResearchSourceIneligibleError("focus documents unavailable")
                return True
        return False

    def fit[T: Passage](
        self, ranked: Sequence[T], limit: int, characters: int | None = None
    ) -> tuple[T, ...]:
        """Reserve a feasible pair, fill group targets, then backfill in ranking order."""
        unique: dict[UUID, T] = {}
        groups: dict[bool, list[T]] = {True: [], False: []}
        for item in ranked:
            group = self.focused(item)
            if item.chunk_id not in unique:
                unique[item.chunk_id] = item
                groups[group].append(item)
        target = 1 if limit == 1 else max(1, min(limit - 1, (limit * self.target + 4) // 8))
        chosen: set[UUID] = set()
        remaining = (
            characters if characters is not None else sum(len(hit.text) for hit in unique.values())
        )

        def take(hit: T) -> bool:
            nonlocal remaining
            if len(chosen) == limit or hit.chunk_id in chosen or len(hit.text) > remaining:
                return False
            remaining -= len(hit.text)
            chosen.add(hit.chunk_id)
            return True

        # Do not let a single long passage displace a feasible two-scope answer.
        pair = (
            next(
                (
                    (f, a)
                    for f in groups[True]
                    for a in groups[False]
                    if len(f.text) + len(a.text) <= remaining
                ),
                None,
            )
            if limit > 1
            else None
        )
        if pair:
            take(pair[0])
            take(pair[1])
        for focused, slots in ((True, target), (False, limit - target)):
            slots -= int(pair is not None)
            for hit in groups[focused]:
                if slots <= 0:
                    break
                if take(hit):
                    slots -= 1
        for hit in unique.values():
            take(hit)
        return tuple(hit for key, hit in unique.items() if key in chosen)

    def select(
        self, ranked: Sequence[SelectedRetrievalCandidate], limit: int, characters: int
    ) -> tuple[SelectedRetrievalCandidate, ...]:
        return tuple(
            hit.model_copy(update={"selection_rank": rank})
            for rank, hit in enumerate(self.fit(ranked, limit, characters), 1)
        )


def trim_for_budget[T: Passage](
    sources: tuple[T, ...], pins: tuple[FocusVersion, ...]
) -> tuple[T, ...]:
    """Remove one passage, retaining the last representative of either group if possible."""
    if not pins:
        return sources[:-1]
    policy = FocusPolicy(pins)
    flags = [policy.focused(hit) for hit in sources]
    if len(set(flags)) < 2:
        return sources[:-1]
    if len(flags) == 2:
        return (sources[flags.index(True)],)
    # With one pair left to protect, keep the smaller alternative in the crowded group.
    # Otherwise prefer rank. Equal sizes always retain the higher-ranked hit.
    removable = [i for i, flag in enumerate(flags) if flags.count(flag) > 1]
    index = (
        max(removable, key=lambda i: (len(sources[i].text), i))
        if len(flags) == 3
        else removable[-1]
    )
    return sources[:index] + sources[index + 1 :]
