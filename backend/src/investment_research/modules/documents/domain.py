"""Domain values and invariants for versioned archive documents."""

from datetime import UTC, datetime
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

DocumentType = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=64,
        pattern=r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$",
    ),
]


class DocumentCategory(StrEnum):
    """Categories offered when capturing or editing an archive document."""

    ANNUAL_REPORT = "annual_report"
    QUARTERLY_REPORT = "quarterly_report"
    # Shown as "Earnings release". The stored value is older than the other categories.
    EARNINGS_BRIEF = "earnings_brief"
    TRANSCRIPT = "transcript"
    INVESTOR_PRESENTATION = "investor_presentation"
    PRESS_RELEASE = "press_release"
    REGULATORY_FILING = "regulatory_filing"
    RESEARCH_REPORT = "research_report"
    NEWS_COMMENTARY = "news_commentary"
    OTHER = "other"


DocumentTitle = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=300),
]
SourceAuthorName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=200, pattern=r"^[^\x00-\x1f\x7f]+$"
    ),
]
SourceAttributionFilter = SourceAuthorName
SourceAttributionKind = Literal["author", "handle"]


SourceUsername = Annotated[
    str,
    StringConstraints(strip_whitespace=True, pattern=r"^@?[A-Za-z0-9_]{1,15}$"),
]


class SourceAttributionScope(BaseModel):
    """Match any selected company, author or handle, including legacy single values."""

    company_id: UUID | None = None
    company_ids: tuple[UUID, ...] = Field(
        default_factory=tuple, max_length=20, exclude_if=lambda v: not v
    )
    source_authors: tuple[SourceAuthorName, ...] = Field(
        default_factory=tuple, max_length=20, exclude_if=lambda v: not v
    )
    source_handles: tuple[SourceUsername, ...] = Field(
        default_factory=tuple, max_length=20, exclude_if=lambda v: not v
    )
    source_attribution: SourceAttributionFilter | None = None
    source_attribution_kind: SourceAttributionKind | None = None

    @property
    def selected_companies(self) -> tuple[UUID, ...]:
        return (self.company_id,) if self.company_id else self.company_ids

    @property
    def has_attribution(self) -> bool:
        return bool(self.source_attribution or self.source_authors or self.source_handles)

    @property
    def has_single_company_scope(self) -> bool:
        """Only this scope guarantees that every hit belongs to the same company."""
        return len(self.selected_companies) == 1 and not self.has_attribution

    @model_validator(mode="after")
    def require_attribution_for_kind(self) -> Self:
        if self.source_attribution_kind is not None and self.source_attribution is None:
            raise ValueError("source_attribution_kind requires source_attribution")
        if self.company_id and self.company_ids:
            raise ValueError("use one company filter representation")
        if self.source_attribution and (self.source_authors or self.source_handles):
            raise ValueError("use one attribution filter representation")
        if len(self.source_authors) + len(self.source_handles) > 20:
            raise ValueError("select up to 20 authors and handles")
        if (
            len(set(self.company_ids)) != len(self.company_ids)
            or len({v.lower() for v in self.source_authors}) != len(self.source_authors)
            or len({v.lstrip("@").lower() for v in self.source_handles}) != len(self.source_handles)
        ):
            raise ValueError("filter values must be unique")
        return self


LanguageCode = Annotated[
    str,
    StringConstraints(pattern=r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$"),
]
Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
StorageKey = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=512),
]


class DocumentLifecycleState(StrEnum):
    """Canonical admission state, including irreversible deletion intent."""

    ACTIVE = "ACTIVE"
    PURGE_PENDING = "PURGE_PENDING"


class OriginalMediaType(StrEnum):
    """Original media types accepted by the archive capture boundary."""

    PDF = "application/pdf"
    PLAIN_TEXT = "text/plain"


type StoredMediaType = OriginalMediaType | Literal["text/html"]


class SourceLocatorKind(StrEnum):
    """Stable ways to locate exact content inside an immutable original."""

    PDF_PAGE = "PDF_PAGE"
    TEXT_PASSAGE = "TEXT_PASSAGE"
    HTML_BLOCK = "HTML_BLOCK"
    # A region of a page image. The stored text is a reading of it, not text of the document.
    PDF_IMAGE_REGION = "PDF_IMAGE_REGION"


# Keep staged SEC text out of both retrieval lanes until Step 7 acceptance.
RESEARCH_LOCATORS = (SourceLocatorKind.PDF_PAGE, SourceLocatorKind.TEXT_PASSAGE)
# Kinds that point to one physical page of a PDF.
PAGE_LOCATORS = (SourceLocatorKind.PDF_PAGE, SourceLocatorKind.PDF_IMAGE_REGION)


class DocumentScopeError(ValueError):
    """Raised when a document write crosses the trusted workspace boundary."""


class DocumentRelationshipError(ValueError):
    """Raised when a capture contains inconsistent document relationships."""


class ImmutableDocumentModel(BaseModel):
    """Shared validation policy for immutable document domain entities."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class Document(ImmutableDocumentModel):
    """Logical archive item and owner of the current version pointer."""

    id: UUID
    workspace_id: UUID
    document_type: DocumentType
    lifecycle_state: DocumentLifecycleState
    current_version_id: UUID
    created_at: AwareDatetime

    @field_validator("created_at")
    @classmethod
    def normalize_created_at(cls, value: datetime) -> datetime:
        """Normalize the archive creation time to UTC."""

        return value.astimezone(UTC)


class DocumentVersion(ImmutableDocumentModel):
    """Immutable captured content edition and its source-time metadata."""

    id: UUID
    workspace_id: UUID
    document_id: UUID
    version_number: int = Field(ge=1)
    title: DocumentTitle
    language: LanguageCode
    content_sha256: Sha256Hex
    author_name: SourceAuthorName | None = None
    username: SourceUsername | None = None
    published_at: AwareDatetime | None = None
    available_at: AwareDatetime | None = None
    captured_at: AwareDatetime

    @field_validator("published_at", "available_at", "captured_at")
    @classmethod
    def normalize_version_times(cls, value: datetime | None) -> datetime | None:
        """Normalize each known version timestamp to UTC without inventing missing times."""

        return None if value is None else value.astimezone(UTC)


class OriginalArtifact(ImmutableDocumentModel):
    """Immutable identity and storage metadata for one captured original."""

    id: UUID
    workspace_id: UUID
    document_version_id: UUID
    storage_key: StorageKey
    media_type: StoredMediaType
    byte_size: int = Field(gt=0)
    checksum_sha256: Sha256Hex
    captured_at: AwareDatetime

    @field_validator("storage_key")
    @classmethod
    def require_safe_storage_key(cls, value: str) -> str:
        """Reject absolute, parent-traversing, or platform-ambiguous object keys."""

        if value.startswith("/") or "\\" in value or ".." in PurePosixPath(value).parts:
            raise ValueError("storage_key must be a safe relative POSIX key")
        return value

    @field_validator("captured_at")
    @classmethod
    def normalize_captured_at(cls, value: datetime) -> datetime:
        """Normalize the artifact capture time to UTC."""

        return value.astimezone(UTC)
