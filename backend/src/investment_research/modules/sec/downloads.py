"""Manual import transfer boundaries. The caller owns durable byte settlement."""

from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import BinaryIO, Protocol

from investment_research.modules.sec import SecAccessError
from investment_research.modules.sec.contracts import SecResolvedDocument
from investment_research.modules.sec.import_limits import download_allowance


class SecUnsupportedFormatError(SecAccessError):
    """The selected document is unavailable on this path."""


class SecOriginalSizeError(SecAccessError):
    """The transfer would exceed the reserved allowance."""


class SecInvalidOriginalError(SecAccessError):
    """The delivered original is inconsistent with its metadata or format."""


class SecTransferBudget:
    """One reservation shared by every HTTP attempt for one original."""

    def __init__(self, *, reserved_bytes: int, upload_limit: int, parser_limit: int) -> None:
        limit = download_allowance(
            upload_limit=upload_limit, parser_limit=parser_limit, charged_bytes=0, reserved_bytes=0
        )
        if type(reserved_bytes) is not int or not 0 < reserved_bytes <= limit:
            raise SecOriginalSizeError("Invalid SEC download reservation")
        self._reserved = reserved_bytes
        self._charged = 0

    @property
    def remaining(self) -> int:
        return self._reserved - self._charged

    @property
    def charged_bytes(self) -> int:
        return self._charged

    def charge(self, count: int) -> None:
        if type(count) is not int or count < 0 or count > self.remaining:
            raise SecOriginalSizeError("SEC download allowance exceeded")
        self._charged += count


@dataclass(frozen=True, slots=True)
class SecDownloadedPdf:
    """Private, rewound bytes valid only inside the download context."""

    stream: BinaryIO = field(repr=False)
    size_bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class SecTransferMetrics:
    status: int
    media_type: str
    size_bytes: int
    elapsed_seconds: float


class SecPdfDownloader(Protocol):
    def download_pdf(
        self, resolved: SecResolvedDocument, *, budget: SecTransferBudget, execution_deadline: float
    ) -> AbstractContextManager[SecDownloadedPdf]:
        """Accept only a freshly resolved PDF and a monotonic worker deadline."""
