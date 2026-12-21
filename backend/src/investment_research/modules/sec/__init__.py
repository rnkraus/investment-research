"""Read-only EDGAR metadata boundary shared by future issuer and filing services."""

from contextlib import AbstractContextManager
from typing import ClassVar, Protocol

from investment_research.modules.sec.contracts import (
    SecBudgetReason,
    SecFiling,
    SecFilingCheckpoint,
    SecFilingDocument,
    SecHistoryBatch,
    SecHistoryFile,
    SecIssuerSubmissions,
)


class SecAccessError(Exception):
    """SEC access is unavailable or the response cannot be used."""


class SecRateLimitedError(SecAccessError):
    """Another caller has consumed the current shared request slot."""


class SecDeadlineError(SecAccessError):
    """The time budget for the complete metadata request has expired."""


class SecOperationBudgetError(SecAccessError):
    """Only these local limits can interrupt a resumable filing search."""

    reason: ClassVar[SecBudgetReason]


class SecOperationDeadlineError(SecOperationBudgetError, SecDeadlineError):
    """The operation deadline limits the current or next read."""

    reason = "time_budget"


class SecRequestLimitError(SecOperationBudgetError):
    """The operation has no remaining HTTP attempts."""

    reason = "request_budget"


class SecTransportError(SecAccessError):
    """The connection or HTTP transport failed."""


class SecHttpError(SecAccessError):
    """Retain the HTTP status without exposing the response body."""

    def __init__(self, status: int, *, retry_after_seconds: int | None = None) -> None:
        self.status = status
        self.retry_after_seconds = retry_after_seconds
        super().__init__(f"SEC returned HTTP {status}")


class SecContinuationError(SecAccessError):
    """A missing, invalid or stale checkpoint requires a fresh filing search."""


class SecContinuationStore(Protocol):
    """Temporary state for read-only public filing searches."""

    def save(self, checkpoint: SecFilingCheckpoint) -> str: ...

    def load(self, token: str) -> SecFilingCheckpoint: ...


class SecMetadataReader(Protocol):
    """Read public SEC metadata without accepting arbitrary request targets."""

    def operation(self) -> AbstractContextManager[SecMetadataReader]:
        """Bind all reads in one service call to a shared budget."""
        ...

    def company_tickers(self) -> dict[str, object]: ...

    def submissions(self, cik: str) -> SecIssuerSubmissions: ...

    def historical_submissions(
        self, file: SecHistoryFile, *, generation: str | None = None
    ) -> SecHistoryBatch: ...

    def filing_documents(self, filing: SecFiling) -> tuple[SecFilingDocument, ...]: ...
