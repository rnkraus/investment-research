"""Bounded execution of one confirmed filing. No database or Celery imports."""

from dataclasses import dataclass
from time import monotonic
from typing import Protocol
from uuid import UUID

from investment_research.modules.delivery.contracts import SecFilingJobV1
from investment_research.modules.documents.application import (
    DocumentCaptureError,
    UploadTooLargeError,
)
from investment_research.modules.documents.contracts import CaptureDocumentResult
from investment_research.modules.documents.domain import DocumentCategory
from investment_research.modules.documents.ports import ObjectStorageError
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.sec import (
    SecAccessError,
    SecDeadlineError,
    SecHttpError,
    SecOperationBudgetError,
    SecRateLimitedError,
    SecTransportError,
)
from investment_research.modules.sec.application import SecFilingService, SecSelectionError
from investment_research.modules.sec.contracts import SecDocumentSelection
from investment_research.modules.sec.downloads import (
    SecOriginalSizeError,
    SecUnsupportedFormatError,
)
from investment_research.modules.sec.import_contracts import SecImportError
from investment_research.modules.sec.import_limits import DOWNLOAD_TIMEOUT_SECONDS
from investment_research.modules.sec.sources import (
    SecImportBudgetError,
    SecSourceBusyError,
    SecSourceClaim,
    SecSourceConflictError,
    SecSourceReuse,
    SecSourceUnavailableError,
    SecSourceWork,
)

LEASE_SECONDS = 180
SOFT_LIMIT_SECONDS = 150
HARD_LIMIT_SECONDS = 170
# Allow time for private staging, commit and a final checkpoint.
START_MARGIN_SECONDS = DOWNLOAD_TIMEOUT_SECONDS + 15


@dataclass(frozen=True, slots=True)
class FilingLease:
    context: WorkspaceContext
    job: SecFilingJobV1
    token: UUID
    pending: tuple[tuple[int, SecDocumentSelection], ...]


class FilingExecutionStore(Protocol):
    def claim(self, context: WorkspaceContext, job: SecFilingJobV1) -> FilingLease | None: ...
    def start(self, lease: FilingLease, position: int) -> None: ...
    def fail(
        self, lease: FilingLease, position: int, error: SecImportError, delay: int
    ) -> None: ...
    def fail_resolution(self, lease: FilingLease, error: SecImportError, delay: int) -> None: ...
    def finish(self, lease: FilingLease, delay: int = 0) -> None: ...


class SourceReservations(Protocol):
    def reserve(
        self, context: WorkspaceContext, work: SecSourceWork
    ) -> SecSourceClaim | SecSourceReuse: ...
    def release(
        self, context: WorkspaceContext, claim: SecSourceClaim, *, uncertain: bool = False
    ) -> None: ...


class ArchiveCapture(Protocol):
    def capture(
        self,
        context: WorkspaceContext,
        claim: SecSourceClaim,
        *,
        category: DocumentCategory,
        execution_deadline: float,
    ) -> CaptureDocumentResult: ...


class FilingLeaseLostError(Exception):
    """The database fence no longer authorizes any writes."""


def failure(error: Exception) -> tuple[SecImportError, int]:
    """Only safe error categories and bounded retry delays leave this boundary."""
    if isinstance(error, SecSelectionError):
        return "SELECTION_INVALID", 0
    if isinstance(error, SecUnsupportedFormatError):
        return "UNSUPPORTED_FORMAT", 0
    if isinstance(error, (SecOriginalSizeError, UploadTooLargeError)):
        return "SIZE_LIMIT", 0
    if isinstance(error, SecImportBudgetError):
        return "IMPORT_BUDGET", 0
    if isinstance(error, SecSourceConflictError):
        return "SOURCE_CONFLICT", 0
    if isinstance(error, SecSourceUnavailableError):
        return "SOURCE_UNAVAILABLE", 0
    if isinstance(error, SecSourceBusyError):
        return "SOURCE_BUSY", 30
    if isinstance(error, SecOperationBudgetError):
        return "METADATA_BUDGET", 30
    if isinstance(error, SecRateLimitedError):
        return "RATE_LIMITED", max(30, min(86400, getattr(error, "milliseconds", 0) // 1000 + 1))
    if isinstance(error, SecHttpError):
        if error.status in (401, 403):
            return "ACCESS_DENIED", 0
        if error.status == 429:
            return "RATE_LIMITED", max(600, error.retry_after_seconds or 0)
        if error.status in (408, 500, 502, 503, 504):
            return "DEPENDENCY_UNAVAILABLE", max(30, error.retry_after_seconds or 0)
        return "SOURCE_UNAVAILABLE", 0
    if isinstance(error, SecDeadlineError):
        return "DOWNLOAD_TIMEOUT", 30
    if isinstance(error, (SecTransportError, ObjectStorageError, OSError)):
        return "DEPENDENCY_UNAVAILABLE", 30
    return "INVALID_ORIGINAL", 0


@dataclass(frozen=True, slots=True)
class ExecuteSecFilingService:
    store: FilingExecutionStore
    resolver: SecFilingService
    reservations: SourceReservations
    archive: ArchiveCapture
    category: DocumentCategory
    allow_html: bool = False

    def execute(self, context: WorkspaceContext, job: SecFilingJobV1) -> None:
        if job.workspace_id != context.workspace_id:
            return
        deadline = monotonic() + SOFT_LIMIT_SECONDS
        lease = self.store.claim(context, job)
        if lease is None:
            return
        try:
            self._run(lease, deadline)
        except FilingLeaseLostError:
            return

    def _run(self, lease: FilingLease, deadline: float) -> None:
        try:
            documents = self.resolver.resolve_documents(tuple(s for _, s in lease.pending))
        except (SecSelectionError, SecAccessError) as error:
            code, delay = failure(error)
            self.store.fail_resolution(lease, code, delay)
            return
        for index, ((position, _), resolved) in enumerate(
            zip(lease.pending, documents, strict=True)
        ):
            if index:
                if monotonic() + START_MARGIN_SECONDS >= deadline:
                    break
                self.store.start(lease, position)
            work = SecSourceWork(
                lease.job.filing_id,
                lease.job.generation,
                lease.token,
                position,
                resolved,
                allow_html=self.allow_html,
            )
            claim = None
            try:
                work.validate_target()
                result = self.reservations.reserve(lease.context, work)
                if isinstance(result, SecSourceReuse):
                    continue
                claim = result
                self.archive.capture(
                    lease.context, claim, category=self.category, execution_deadline=deadline
                )
            except (
                SecAccessError,
                SecImportBudgetError,
                SecSourceBusyError,
                SecSourceConflictError,
                SecSourceUnavailableError,
                DocumentCaptureError,
                ObjectStorageError,
                OSError,
            ) as error:
                if claim is not None:
                    self.reservations.release(lease.context, claim)
                code, delay = failure(error)
                self.store.fail(lease, position, code, delay)
                if code in ("ACCESS_DENIED", "RATE_LIMITED", "DEPENDENCY_UNAVAILABLE"):
                    self.store.finish(lease, delay)
                    return
        self.store.finish(lease)
