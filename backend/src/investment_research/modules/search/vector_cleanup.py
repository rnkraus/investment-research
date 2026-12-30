"""Remove the vectors of runs that search can never use again."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Final, Protocol
from uuid import UUID

from investment_research.modules.documents.deletion_ports import (
    DENSE_VECTOR_PURGE_BATCH_LIMIT,
    DenseVectorPurger,
)
from investment_research.modules.identity.application import IdentityContextProvider
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.search.contracts import DenseVectorId
from investment_research.modules.search.ports import SearchProviderTransientError

CLEANUP_RUN_LIMIT: Final = 20
CLEANUP_SECONDS: Final = 20
# A worker that lost its lease may still send vectors. Wait until it has certainly stopped.
CLEANUP_DELAY: Final = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class UnusedRunVectors:
    """Exact vector identities of one finished run, derived from its canonical chunks."""

    processing_run_id: UUID
    vector_ids: tuple[DenseVectorId, ...]


class UnusedVectorStore(Protocol):
    """Short canonical transactions. None stays open during a provider request."""

    def list_unused(
        self, context: WorkspaceContext, *, finished_before: datetime, limit: int
    ) -> Sequence[UnusedRunVectors]:
        """Return finished runs without active text and without a receipt, oldest first."""

    def record_removed(
        self, context: WorkspaceContext, processing_run_id: UUID, removed_at: datetime
    ) -> bool:
        """Store the receipt, or return False if the document is no longer active."""


@dataclass(frozen=True, slots=True)
class RemoveUnusedVectorsService:
    """Derive the work from canonical state, so that a lost tick or a crash loses nothing."""

    identity_context_provider: IdentityContextProvider
    store: UnusedVectorStore
    vectors: DenseVectorPurger
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    monotonic_clock: Callable[[], float] = monotonic

    def remove(self) -> None:
        """Clean a bounded number of runs. Anything unconfirmed is due again next time."""

        context = self.identity_context_provider.resolve()
        deadline = self.monotonic_clock() + CLEANUP_SECONDS
        for run in self.store.list_unused(
            context, finished_before=self.clock() - CLEANUP_DELAY, limit=CLEANUP_RUN_LIMIT
        ):
            if self.monotonic_clock() >= deadline:
                return
            if self._delete(context, run.vector_ids, deadline):
                self.store.record_removed(context, run.processing_run_id, self.clock())

    def _delete(
        self, context: WorkspaceContext, vector_ids: tuple[DenseVectorId, ...], deadline: float
    ) -> bool:
        """Finish all batches even after a delayed one, so that every pass makes progress."""

        confirmed = True
        for start in range(0, len(vector_ids), DENSE_VECTOR_PURGE_BATCH_LIMIT):
            if not confirmed and self.monotonic_clock() >= deadline:
                return False
            try:
                self.vectors.delete_vectors(
                    context, vector_ids[start : start + DENSE_VECTOR_PURGE_BATCH_LIMIT]
                )
            except SearchProviderTransientError:
                confirmed = False
        return confirmed
