"""Immutable manual SEC import contracts. No provider, storage or delivery access."""

from collections import Counter
from hashlib import sha256
from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from investment_research.modules.companies.domain import CompanyName, CompanyTicker
from investment_research.modules.processing.domain import ProcessingState
from investment_research.modules.sec.contracts import (
    SecCik,
    SecCompany,
    SecDocumentSelection,
    SecDocumentType,
    SecFilingReference,
)
from investment_research.modules.sec.import_limits import (
    MAX_AUTOMATIC_ATTEMPTS,
    MAX_IMPORT_ITEMS,
    MAX_MANIFEST_BYTES,
    MAX_MANUAL_RECOVERIES,
)
from investment_research.modules.sec.selections import group_selections


class _ImportRecord(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)


class SecImportFiling(_ImportRecord):
    """Derived filing group pointing into the original ordered request."""

    reference: SecFilingReference
    positions: tuple[int, ...] = Field(min_length=1, max_length=MAX_IMPORT_ITEMS)

    @model_validator(mode="after")
    def validate_positions(self) -> Self:
        if (
            self.positions[0] < 0
            or self.positions[-1] >= MAX_IMPORT_ITEMS
            or tuple(sorted(set(self.positions))) != self.positions
        ):
            raise ValueError("Invalid SEC filing positions")
        return self


class SecGroupChoice(_ImportRecord):
    """Review the displayed identity of an existing company or confirm a new one."""

    cik: SecCik
    company_id: UUID | None
    name: CompanyName
    ticker: CompanyTicker | None


class SecArchiveIssuer(SecCompany):
    saved_group: SecGroupChoice | None = None
    suggestions: tuple[SecGroupChoice, ...] = ()


class SecArchiveCompanies(_ImportRecord):
    items: tuple[SecArchiveIssuer, ...]
    total: int = Field(ge=0)


class SecImportRequest(_ImportRecord):
    """Untrusted confirmation. Scope and source addresses are server-owned."""

    request_id: UUID
    selections: tuple[SecDocumentSelection, ...] = Field(min_length=1, max_length=MAX_IMPORT_ITEMS)

    company_groups: tuple[SecGroupChoice, ...] = Field(default=(), max_length=MAX_IMPORT_ITEMS)

    @classmethod
    def from_body(cls, body: bytes) -> Self:
        if len(body) > MAX_MANIFEST_BYTES:
            raise ValueError("SEC import manifest exceeds size limit")
        return cls.model_validate_json(body)

    @model_validator(mode="after")
    def validate_selection(self) -> Self:
        # Confirmation persists the EDGAR sequence in a signed PostgreSQL BIGINT.
        if any(selection.sequence > 2**63 - 1 for selection in self.selections):
            raise ValueError("SEC sequence exceeds the import limit")
        if self.company_groups:
            keys = {group.cik for group in self.company_groups}
            if len(keys) != len(self.company_groups) or keys != {s.cik for s in self.selections}:
                raise ValueError("Confirm one company per selected issuer")
        group_selections(self.selections)
        return self

    @property
    def filings(self) -> tuple[SecImportFiling, ...]:
        return tuple(
            SecImportFiling(reference=reference, positions=positions)
            for reference, positions in group_selections(self.selections).items()
        )

    @property
    def fingerprint(self) -> str:
        """Versioned normalized selection only. Scope and request ID form the replay key."""
        if self.company_groups:
            payload = self.model_dump_json(include={"selections", "company_groups"}).encode()
            return sha256(b"sec-import.v2\n" + payload).hexdigest()
        payload = self.model_dump_json(include={"selections"}).encode()
        return sha256(b"sec-import.v1\n" + payload).hexdigest()


type SecImportError = Literal[
    "SELECTION_INVALID",
    "UNSUPPORTED_FORMAT",
    "INVALID_ORIGINAL",
    "SIZE_LIMIT",
    "IMPORT_BUDGET",
    "METADATA_BUDGET",
    "SOURCE_CONFLICT",
    "SOURCE_BUSY",
    "SOURCE_UNAVAILABLE",
    "ACCESS_DENIED",
    "RATE_LIMITED",
    "DEPENDENCY_UNAVAILABLE",
    "DOWNLOAD_TIMEOUT",
    "ATTEMPTS_EXHAUSTED",
]
type SecImportItemStatus = Literal[
    "PENDING", "RUNNING", "RETRY_WAIT", "CAPTURED", "ALREADY_PRESENT", "FAILED"
]
type SecImportStatus = Literal["PENDING", "RUNNING", "RETRY_WAIT", "COMPLETED", "PARTIAL", "FAILED"]


class SecImportItem(_ImportRecord):
    """One capture outcome. Processing readiness belongs to the existing processing service."""

    status: SecImportItemStatus
    document_id: UUID | None = None
    document_version_id: UUID | None = None
    error: SecImportError | None = None

    @model_validator(mode="after")
    def validate_outcome(self) -> Self:
        success = self.status in ("CAPTURED", "ALREADY_PRESENT")
        if success != (self.document_id is not None) or success != (
            self.document_version_id is not None
        ):
            raise ValueError("Only successful SEC items require document and version IDs")
        if (self.status in ("FAILED", "RETRY_WAIT")) != (self.error is not None):
            raise ValueError("Only failed or deferred SEC items require an error category")
        if self.status == "RETRY_WAIT" and self.error not in (
            "SOURCE_BUSY",
            "RATE_LIMITED",
            "DEPENDENCY_UNAVAILABLE",
            "DOWNLOAD_TIMEOUT",
            "METADATA_BUDGET",
        ):
            raise ValueError("Permanent SEC import errors cannot be deferred")
        return self


class SecImportProgress(_ImportRecord):
    pending: int = Field(ge=0)
    running: int = Field(ge=0)
    retry_wait: int = Field(ge=0)
    captured: int = Field(ge=0)
    already_present: int = Field(ge=0)
    failed: int = Field(ge=0)

    @property
    def total(self) -> int:
        return (
            self.pending
            + self.running
            + self.retry_wait
            + self.captured
            + self.already_present
            + self.failed
        )

    @model_validator(mode="after")
    def validate_total(self) -> Self:
        if not 1 <= self.total <= MAX_IMPORT_ITEMS:
            raise ValueError("Invalid SEC import item count")
        return self

    @property
    def status(self) -> SecImportStatus:
        if self.pending == self.total:
            return "PENDING"
        if self.running or self.pending:
            return "RUNNING"
        if self.retry_wait:
            return "RETRY_WAIT"
        if self.failed == self.total:
            return "FAILED"
        return "PARTIAL" if self.failed else "COMPLETED"


class SecImportResult(_ImportRecord):
    """Items follow the confirmation order. Never accept caller-supplied totals."""

    import_id: UUID
    items: tuple[SecImportItem, ...] = Field(min_length=1, max_length=MAX_IMPORT_ITEMS)

    @property
    def progress(self) -> SecImportProgress:
        counts = Counter(item.status for item in self.items)
        return SecImportProgress(
            pending=counts["PENDING"],
            running=counts["RUNNING"],
            retry_wait=counts["RETRY_WAIT"],
            captured=counts["CAPTURED"],
            already_present=counts["ALREADY_PRESENT"],
            failed=counts["FAILED"],
        )


class SecImportJob(_ImportRecord):
    """Internal workspace-scoped snapshot, never an API request or a broker payload."""

    workspace_id: UUID
    request: SecImportRequest
    result: SecImportResult

    @model_validator(mode="after")
    def validate_item_count(self) -> Self:
        if len(self.request.selections) != len(self.result.items):
            raise ValueError("SEC import outcomes must cover every selection")
        return self


class SecImportRetry(_ImportRecord):
    """Explicit selection of original zero-based positions, never replacement metadata."""

    positions: tuple[int, ...] = Field(min_length=1, max_length=MAX_IMPORT_ITEMS)

    @model_validator(mode="after")
    def validate_positions(self) -> Self:
        if len(set(self.positions)) != len(self.positions) or any(
            not 0 <= position < MAX_IMPORT_ITEMS for position in self.positions
        ):
            raise ValueError("Invalid SEC recovery positions")
        return self


class SecImportLabel(SecFilingReference):
    """Public filing coordinates only. Decimal text preserves BIGINT precision in browsers."""

    sequence: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    document_type: SecDocumentType


class SecImportStatusItem(SecImportItem):
    """Read model only. Archive capture and downstream processing are independent."""

    label: SecImportLabel | None
    position: int = Field(ge=0, lt=MAX_IMPORT_ITEMS)
    attempts: int = Field(ge=0, le=MAX_AUTOMATIC_ATTEMPTS + MAX_MANUAL_RECOVERIES)
    manual_recoveries: int = Field(ge=0, le=MAX_MANUAL_RECOVERIES)
    retry_at: AwareDatetime | None
    processing_state: ProcessingState | None
    can_retry: bool

    @model_validator(mode="after")
    def validate_snapshot(self) -> Self:
        if (self.status == "RETRY_WAIT") != (self.retry_at is not None):
            raise ValueError("Invalid SEC retry time")
        if self.processing_state is not None and self.document_version_id is None:
            raise ValueError("Processing requires a captured version")
        if self.attempts > MAX_AUTOMATIC_ATTEMPTS + self.manual_recoveries:
            raise ValueError("Invalid SEC attempt count")
        return self


class SecImportSnapshot(SecImportResult):
    items: tuple[SecImportStatusItem, ...] = Field(min_length=1, max_length=MAX_IMPORT_ITEMS)

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        # Purge removes items without renumbering surviving client references.
        positions = tuple(item.position for item in self.items)
        if positions != tuple(sorted(set(positions))):
            raise ValueError("Invalid SEC import position order")
        return self


class SecImportSummary(_ImportRecord):
    """A bounded recovery list exposes neither manifests nor confirmation keys."""

    import_id: UUID
    created_at: AwareDatetime
    label: SecImportLabel | None
    counts: SecImportProgress
    status: SecImportStatus

    @classmethod
    def from_snapshot(cls, created_at: AwareDatetime, snapshot: SecImportSnapshot) -> Self:
        counts = snapshot.progress
        return cls(
            import_id=snapshot.import_id,
            created_at=created_at,
            label=next((item.label for item in snapshot.items if item.label is not None), None),
            counts=counts,
            status=counts.status,
        )
