"""Typed application contracts for capturing and listing archive documents."""

from datetime import UTC, date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

from investment_research.modules.companies.contracts import CompanySummary
from investment_research.modules.documents.company_assignment import (
    COMPANY_ASSIGNMENT_LIMIT,
    CompanySelection,
)
from investment_research.modules.documents.domain import (
    DocumentCategory,
    DocumentTitle,
    DocumentType,
    LanguageCode,
    SourceAttributionKind,
    SourceAttributionScope,
    SourceAuthorName,
    SourceUsername,
    StoredMediaType,
)
from investment_research.modules.documents.publication import PublicationDateBounds
from investment_research.modules.processing.domain import ProcessingState, SafeErrorSummary
from investment_research.modules.processing.version_status import VersionComparison, VersionStatus

OriginalFilename = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=255,
        pattern=r"^[^/\\\x00]+$",
    ),
]
MAX_PASTED_TEXT_CHARACTERS = 100_000
SubmittedMediaType = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=127),
]


class ImmutableContract(BaseModel):
    """Shared strict policy for application-layer capture contracts."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class CaptureMetadata(ImmutableContract):
    """Metadata shared by every supported immutable-original input."""

    title: DocumentTitle
    language: LanguageCode = "en"
    author_name: SourceAuthorName | None = None
    username: SourceUsername | None = None
    published_at: AwareDatetime | None = None
    available_at: AwareDatetime | None = None

    @field_validator("published_at", "available_at")
    @classmethod
    def normalize_source_times(cls, value: datetime | None) -> datetime | None:
        """Normalize known source times without inventing missing metadata."""

        return None if value is None else value.astimezone(UTC)


class DocumentCaptureMetadata(CaptureMetadata):
    """Capture fields that also apply to the logical document."""

    company_selection: CompanySelection | None = None
    document_type: DocumentCategory = DocumentCategory.OTHER


class PdfCaptureInput(DocumentCaptureMetadata):
    """Validated PDF metadata supplied with one untrusted binary stream."""

    kind: Literal["PDF"] = "PDF"
    filename: OriginalFilename
    media_type: SubmittedMediaType


class PastedTextCaptureInput(DocumentCaptureMetadata):
    """Validated English pasted text before canonical newline normalization."""

    kind: Literal["PASTED_TEXT"] = "PASTED_TEXT"
    language: Literal["en"] = "en"
    text: Annotated[str, StringConstraints(max_length=MAX_PASTED_TEXT_CHARACTERS)]


class CaptureDocumentResult(ImmutableContract):
    """Stable identifiers returned after storage and canonical state commit."""

    document_id: UUID
    document_version_id: UUID
    original_artifact_id: UUID
    processing_run_id: UUID
    state: ProcessingState


class DocumentListCursor(ImmutableContract):
    """Exclusive position in descending document creation-time and UUID order."""

    created_at: AwareDatetime
    document_id: UUID

    @field_validator("created_at")
    @classmethod
    def normalize_created_at(cls, value: datetime) -> datetime:
        """Keep the continuation position timezone-aware and normalized to UTC."""

        return value.astimezone(UTC)


CatalogProcessingState = ProcessingState | Literal["NO_STATUS"]


class DocumentListQuery(ImmutableContract, PublicationDateBounds, SourceAttributionScope):
    """Bound one read page without accepting a client-controlled workspace."""

    page_size: int = Field(default=20, ge=1, le=100, strict=True)
    after: DocumentListCursor | None = None
    document_type: DocumentCategory | None = None
    media_type: StoredMediaType | None = None
    processing_state: CatalogProcessingState | None = None
    include_processing_versions: bool = False
    version_status: VersionStatus | None = None


SOURCE_ATTRIBUTION_PAGE_SIZE = 20
SourceAttributionCursor = Annotated[
    str, StringConstraints(min_length=1, max_length=207, pattern=r"^[^\x00-\x1f\x7f]+$")
]


class SourceAttributionLookup(ImmutableContract):
    q: SourceAuthorName | None = None
    cursor: SourceAttributionCursor | None = None


class SourceAttributionChoice(ImmutableContract):
    kind: SourceAttributionKind
    value: SourceAuthorName


class SourceAttributionPage(ImmutableContract):
    items: tuple[SourceAttributionChoice, ...] = Field(max_length=SOURCE_ATTRIBUTION_PAGE_SIZE)
    next_cursor: SourceAttributionCursor | None = None


class DocumentProcessingSnapshot(ImmutableContract):
    """Display metadata from the current version's latest processing run."""

    processing_run_id: UUID
    document_version_id: UUID
    state: ProcessingState
    error_summary: SafeErrorSummary | None = None


class SecFilingDates(ImmutableContract):
    """Verified SEC metadata, independent of publication and public availability."""

    filing_date: date | None
    acceptance_datetime: AwareDatetime | None


class DocumentListEntry(CaptureMetadata):
    """Current original metadata safe for a workspace-owned archive listing."""

    document_id: UUID
    document_version_id: UUID
    document_type: DocumentType
    media_type: StoredMediaType
    byte_size: int = Field(gt=0)
    created_at: AwareDatetime
    captured_at: AwareDatetime
    processing: DocumentProcessingSnapshot | None = None
    processing_versions: VersionComparison | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    company_revision: int = Field(default=0, ge=0)
    sec_dates: SecFilingDates | None = Field(default=None, exclude_if=lambda value: value is None)
    sec_sidebar_title: str | None = Field(
        default=None, min_length=1, max_length=100, exclude_if=lambda value: value is None
    )
    sec_title: str | None = Field(
        default=None,
        min_length=1,
        max_length=250,
        exclude_if=lambda value: value is None,
        description="Short title without the company, for a list below the company.",
    )
    companies: tuple[CompanySummary, ...] = Field(default=(), max_length=COMPANY_ASSIGNMENT_LIMIT)

    @field_validator("created_at", "captured_at")
    @classmethod
    def normalize_archive_times(cls, value: datetime) -> datetime:
        """Preserve separate document-creation and version-capture timestamps."""

        return value.astimezone(UTC)


class DocumentListPage(ImmutableContract):
    """A bounded metadata page and an optional exclusive continuation position."""

    items: tuple[DocumentListEntry, ...] = Field(max_length=100)
    next_cursor: DocumentListCursor | None = None
