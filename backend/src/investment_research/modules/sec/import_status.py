"""Workspace-scoped import monitoring and selective, once-only recovery."""

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.sec.confirmation import SecImportCapacityError
from investment_research.modules.sec.import_contracts import (
    SecImportRetry,
    SecImportSnapshot,
    SecImportSummary,
)
from investment_research.modules.sec.import_limits import (
    MAX_MANUAL_RECOVERIES,
    MAX_OPEN_IMPORTS_PER_WORKSPACE,
)


class SecImportNotFoundError(Exception):
    """Missing, foreign and unavailable jobs are indistinguishable."""


class SecImportRetryError(Exception):
    """At least one selected item is ineligible for explicit recovery."""


def can_retry(*, status: str, error: str | None, manual_recoveries: int, filing_idle: bool) -> bool:
    return (
        filing_idle
        and status == "FAILED"
        and error == "ATTEMPTS_EXHAUSTED"
        and manual_recoveries < MAX_MANUAL_RECOVERIES
    )


class RecoveryTransaction(Protocol):
    def snapshot(self) -> SecImportSnapshot: ...
    def count_open_jobs(self) -> int: ...
    def schedule(self, positions: tuple[int, ...]) -> None: ...


type ArchiveStatus = Literal["ARCHIVED", "PROCESSING_FAILED"]


class SecImportMonitor(Protocol):
    def archived_files(
        self, context: WorkspaceContext, accession: str
    ) -> dict[str, ArchiveStatus]: ...
    def recent(self, context: WorkspaceContext) -> tuple[SecImportSummary, ...]: ...
    def read(self, context: WorkspaceContext, import_id: UUID) -> SecImportSnapshot: ...
    def recovery(
        self, context: WorkspaceContext, import_id: UUID
    ) -> AbstractContextManager[RecoveryTransaction]: ...


@dataclass(frozen=True, slots=True)
class SecImportStatusService:
    store: SecImportMonitor

    def archived_files(self, context: WorkspaceContext, accession: str) -> dict[str, ArchiveStatus]:
        return self.store.archived_files(context, accession)

    def recent(self, context: WorkspaceContext) -> tuple[SecImportSummary, ...]:
        return self.store.recent(context)

    def status(self, context: WorkspaceContext, import_id: UUID) -> SecImportSnapshot:
        return self.store.read(context, import_id)

    def retry(self, context: WorkspaceContext, import_id: UUID, request: SecImportRetry) -> UUID:
        """A consumed manual allowance is its own replay guard, even after completion."""
        with self.store.recovery(context, import_id) as transaction:
            snapshot = transaction.snapshot()
            items = {item.position: item for item in snapshot.items}
            pending = []
            for position in request.positions:
                item = items.get(position)
                if item is None:
                    raise SecImportRetryError
                if item.manual_recoveries:
                    continue
                if not item.can_retry:
                    raise SecImportRetryError
                pending.append(position)
            if pending:
                if (
                    snapshot.progress.status in ("FAILED", "PARTIAL", "COMPLETED")
                    and transaction.count_open_jobs() >= MAX_OPEN_IMPORTS_PER_WORKSPACE
                ):
                    raise SecImportCapacityError("Too many open SEC imports")
                transaction.schedule(tuple(pending))
        return import_id
