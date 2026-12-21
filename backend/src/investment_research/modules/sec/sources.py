"""Source reservation contracts for verified filing work, never broker input."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from investment_research.modules.processing.domain import ProcessingState
from investment_research.modules.sec.contracts import SecResolvedDocument
from investment_research.modules.sec.downloads import (
    SecOriginalSizeError,
    SecTransferBudget,
    SecUnsupportedFormatError,
)
from investment_research.modules.sec.filing_index import original_path
from investment_research.modules.sec.html_transfer import MAX_HTML
from investment_research.modules.sec.import_limits import download_allowance


class SecSourceConflictError(Exception):
    """Verified metadata conflicts with the confirmed selection or retained source."""


class SecSourceBusyError(Exception):
    """Another live claim owns the source."""


class SecSourceUnavailableError(Exception):
    """The source or execution is no longer eligible in this workspace."""


class SecImportBudgetError(Exception):
    """The remaining job allowance cannot cover this transfer."""


@dataclass(frozen=True, slots=True)
class SecSourceWork:
    filing_id: UUID
    generation: int
    lease_token: UUID
    position: int
    resolved: SecResolvedDocument
    allow_html: bool = False

    @property
    def is_html(self) -> bool:
        return original_path(self.resolved).lower().endswith((".htm", ".html"))

    def validate_target(self) -> None:
        if self.allow_html and self.is_html:
            size = self.resolved.document.size_bytes
            if size is None or not 0 < size <= MAX_HTML:
                raise SecOriginalSizeError("Invalid HTML index size")
            return
        if not original_path(self.resolved).lower().endswith(".pdf"):
            raise SecUnsupportedFormatError("Only SEC PDF imports are enabled")


@dataclass(frozen=True, slots=True)
class SecSourceClaim:
    workspace_id: UUID
    work: SecSourceWork
    generation: int
    token: UUID
    expires_at: datetime
    budget: SecTransferBudget


@dataclass(frozen=True, slots=True)
class SecSourceReuse:
    document_id: UUID
    document_version_id: UUID
    processing_state: ProcessingState


@dataclass(frozen=True, slots=True)
class SecDownloadLimits:
    upload_limit: int
    parser_limit: int

    def reserve(self, expected: int | None, *, charged: int, reserved: int) -> SecTransferBudget:
        allowance = download_allowance(
            upload_limit=self.upload_limit,
            parser_limit=self.parser_limit,
            charged_bytes=charged,
            reserved_bytes=reserved,
        )
        if expected is not None and expected > min(self.upload_limit, self.parser_limit):
            raise SecOriginalSizeError("SEC original exceeds configured size limit")
        if not allowance or (expected is not None and expected > allowance):
            raise SecImportBudgetError("Insufficient SEC import allowance")
        return SecTransferBudget(
            reserved_bytes=allowance, upload_limit=self.upload_limit, parser_limit=self.parser_limit
        )


def check_source_metadata(
    resolved: SecResolvedDocument,
    *,
    archive_cik: str,
    sequence: int,
    document_type: str,
    index_size: int | None,
    actual_size: int | None = None,
) -> None:
    document = resolved.document
    sizes = {size for size in (document.size_bytes, index_size, actual_size) if size is not None}
    if (
        document.archive_cik != archive_cik
        or document.sequence != sequence
        or document.document_type != document_type
        or len(sizes) > 1
    ):
        raise SecSourceConflictError("SEC source metadata conflict")
