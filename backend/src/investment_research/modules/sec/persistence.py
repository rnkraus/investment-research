"""Workspace-scoped SEC confirmation, execution and verified provenance."""

from datetime import date, datetime
from typing import get_args
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from investment_research.infrastructure.database.base import Base
from investment_research.modules.sec.contracts import EXHIBIT_PATTERN
from investment_research.modules.sec.import_contracts import SecImportError, SecImportItemStatus
from investment_research.modules.sec.import_limits import (
    MAX_AUTOMATIC_ATTEMPTS,
    MAX_IMPORT_BYTES,
    MAX_IMPORT_ITEMS,
    MAX_MANUAL_RECOVERIES,
)
from investment_research.modules.sec.titles import MAX_TITLE_CHARACTERS

_CIK = "cik ~ '^[0-9]{10}$' AND cik <> '0000000000'"
_ACCESSION = "accession_number ~ '^[0-9]{10}-[0-9]{2}-[0-9]{6}$'"
_FORMS = "('10-K','10-Q','8-K','6-K','20-F')"
_SOURCE = ("workspace_id", "accession_number", "filename")


def _selection_checks() -> tuple[CheckConstraint, ...]:
    return (
        CheckConstraint("sequence > 0", name="sequence"),
        CheckConstraint("filename ~ '^[A-Za-z0-9_-]+([.][A-Za-z0-9_-]+)*$'", name="filename"),
        CheckConstraint(
            f"document_type IN {_FORMS} OR document_type ~ '{EXHIBIT_PATTERN}'",
            name="document_type",
        ),
    )


class SecCompanyGroupRow(Base):
    """The user's confirmed local company for a public issuer, independent of ticker changes."""

    __tablename__ = "sec_company_groups"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "company_id"],
            ["companies.workspace_id", "companies.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(_CIK, name="cik"),
    )

    workspace_id: Mapped[UUID] = mapped_column(primary_key=True)
    cik: Mapped[str] = mapped_column(String(10), primary_key=True)
    company_id: Mapped[UUID]
    reviewed_by: Mapped[UUID]
    reviewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SecImportTombstoneRow(Base):
    """Used confirmation keys only. The table identifies the SEC import operation."""

    __tablename__ = "sec_import_tombstones"
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(primary_key=True)
    purged_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SecImportJobRow(Base):
    __tablename__ = "sec_import_jobs"
    __table_args__ = (
        UniqueConstraint("workspace_id", "request_id"),
        CheckConstraint("(request_id IS NULL) = (fingerprint IS NULL)", name="replay_pair"),
        CheckConstraint("fingerprint ~ '^[0-9a-f]{64}$'", name="fingerprint"),
        CheckConstraint(
            "charged_bytes >= 0 AND reserved_bytes >= 0 AND "
            f"charged_bytes + reserved_bytes <= {MAX_IMPORT_BYTES}",
            name="budget",
        ),
    )

    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    request_id: Mapped[UUID | None]
    fingerprint: Mapped[str | None] = mapped_column(String(64))
    charged_bytes: Mapped[int] = mapped_column(default=0)
    reserved_bytes: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SecImportFilingRow(Base):
    __tablename__ = "sec_import_filings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "job_id"], ["sec_import_jobs.workspace_id", "sec_import_jobs.id"]
        ),
        UniqueConstraint(
            "workspace_id", "job_id", "cik", "accession_number", name="uq_sec_job_filing"
        ),
        CheckConstraint(_CIK, name="cik"),
        CheckConstraint(_ACCESSION, name="accession"),
        CheckConstraint("generation >= 1", name="generation"),
        CheckConstraint("delivery_start BETWEEN 1 AND generation", name="delivery_start"),
        CheckConstraint("(lease_token IS NULL) = (lease_expires_at IS NULL)", name="lease"),
        Index("ix_sec_filing_lease", "workspace_id", "lease_expires_at"),
    )

    workspace_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    job_id: Mapped[UUID]
    cik: Mapped[str] = mapped_column(String(10))
    accession_number: Mapped[str] = mapped_column(String(20))
    filing_date: Mapped[date]
    generation: Mapped[int] = mapped_column(default=1)
    delivery_start: Mapped[int] = mapped_column(server_default="1")
    lease_token: Mapped[UUID | None]
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SecDocumentSourceRow(Base):
    """An exclusive claim becomes a binding to one immutable archive version."""

    __tablename__ = "sec_document_sources"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_id", "document_version_id"],
            [
                "document_versions.workspace_id",
                "document_versions.document_id",
                "document_versions.id",
            ],
            name="fk_sec_source_version",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "owner_job_id", "owner_cik", "accession_number"],
            [
                f"sec_import_filings.{key}"
                for key in ("workspace_id", "job_id", "cik", "accession_number")
            ],
            name="fk_sec_source_owner",
        ),
        UniqueConstraint("workspace_id", "document_version_id"),
        UniqueConstraint(*_SOURCE, "document_version_id", name="uq_sec_bound_source"),
        CheckConstraint(_CIK.replace("cik", "archive_cik"), name="archive_cik"),
        CheckConstraint(_ACCESSION, name="accession"),
        *_selection_checks(),
        CheckConstraint("size_bytes > 0", name="size"),
        CheckConstraint(
            """
CASE WHEN document_version_id IS NOT NULL AND lower(filename) ~ '[.]html?$' THEN
 (html_policy = 'sec-html-v1' AND size_bytes BETWEEN 1 AND 4194304
 AND transfer_bytes BETWEEN size_bytes AND 4194304
 AND transfer_sha256 ~ '^[0-9a-f]{64}$' AND original_sha256 ~ '^[0-9a-f]{64}$'
 AND ((html_action = 'unchanged' AND transfer_bytes = size_bytes
       AND transfer_sha256 = original_sha256 AND exclusion_start IS NULL AND exclusion_end IS NULL)
 OR (html_action = 'delivery_removed' AND exclusion_start >= greatest(0, transfer_bytes - 4096)
     AND exclusion_end > exclusion_start AND exclusion_end <= transfer_bytes
     AND exclusion_end - exclusion_start = transfer_bytes - size_bytes))) IS TRUE
 ELSE html_policy IS NULL AND transfer_bytes IS NULL AND transfer_sha256 IS NULL
 AND original_sha256 IS NULL AND html_action IS NULL AND exclusion_start IS NULL
 AND exclusion_end IS NULL END
""",
            name="html_provenance",
        ),
        CheckConstraint("generation >= 1", name="generation"),
        CheckConstraint(
            "(document_id IS NULL) = (document_version_id IS NULL) AND "
            "(owner_job_id IS NULL) = (document_id IS NOT NULL) AND "
            "(owner_cik IS NULL) = (owner_job_id IS NULL) AND "
            "(claim_token IS NULL) = (owner_job_id IS NULL) AND "
            "(claim_expires_at IS NULL) = (owner_job_id IS NULL)",
            name="ownership",
        ),
        CheckConstraint(
            "(title IS NULL) = (title_rules IS NULL) AND title = btrim(title) AND title <> '' "
            "AND (title IS NULL OR document_version_id IS NOT NULL)",
            name="title",
        ),
    )

    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    accession_number: Mapped[str] = mapped_column(String(20), primary_key=True)
    filename: Mapped[str] = mapped_column(String(255), primary_key=True)
    archive_cik: Mapped[str] = mapped_column(String(10))
    sequence: Mapped[int] = mapped_column(BigInteger)
    document_type: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    generation: Mapped[int] = mapped_column(default=1)
    owner_job_id: Mapped[UUID | None]
    owner_cik: Mapped[str | None] = mapped_column(String(10))
    html_policy: Mapped[str | None] = mapped_column(String(32))
    transfer_bytes: Mapped[int | None]
    transfer_sha256: Mapped[str | None] = mapped_column(String(64))
    original_sha256: Mapped[str | None] = mapped_column(String(64))
    html_action: Mapped[str | None] = mapped_column(String(32))
    exclusion_start: Mapped[int | None]
    exclusion_end: Mapped[int | None]
    claim_token: Mapped[UUID | None]
    claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    document_id: Mapped[UUID | None]
    document_version_id: Mapped[UUID | None]
    # A label derived from the text by fixed rules. It never serves as evidence.
    title: Mapped[str | None] = mapped_column(String(MAX_TITLE_CHARACTERS))
    title_rules: Mapped[str | None] = mapped_column(String(32))


class SecHtmlExtractionRow(Base):
    """One immutable manifest per processing run. Text lives only in structure_blocks."""

    __tablename__ = "sec_html_extractions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_version_id", "processing_run_id"],
            [
                "processing_runs.workspace_id",
                "processing_runs.document_version_id",
                "processing_runs.id",
            ],
            ondelete="CASCADE",
            name="fk_sec_html_extraction_run",
        ),
        CheckConstraint(
            """
status IN ('SUCCESS','SUCCESS_WITH_WARNINGS','REVIEW_REQUIRED')
AND original_sha256 ~ '^[0-9a-f]{64}$'
AND jsonb_typeof(diagnostics) = 'object'
AND jsonb_typeof(block_manifest) = 'array'
AND jsonb_array_length(block_manifest) BETWEEN 0 AND 20000
AND (status = 'REVIEW_REQUIRED') = (jsonb_array_length(block_manifest) = 0)
""",
            name="valid_manifest",
        ),
    )
    workspace_id: Mapped[UUID] = mapped_column(primary_key=True)
    processing_run_id: Mapped[UUID] = mapped_column(primary_key=True)
    document_version_id: Mapped[UUID]
    original_sha256: Mapped[str] = mapped_column(String(64))
    parser_version: Mapped[str] = mapped_column(String(128))
    normalization_version: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(32))
    diagnostics: Mapped[dict[str, object]] = mapped_column(JSONB)
    block_manifest: Mapped[list[dict[str, object]]] = mapped_column(JSONB)


class SecSourceIssuerRow(Base):
    __tablename__ = "sec_source_issuers"
    __table_args__ = (
        ForeignKeyConstraint(
            [*_SOURCE, "document_version_id"],
            [f"sec_document_sources.{key}" for key in (*_SOURCE, "document_version_id")],
            name="fk_sec_issuer_bound_source",
        ),
        UniqueConstraint(*_SOURCE, "cik", "document_version_id", name="uq_sec_issuer_version"),
        CheckConstraint(_CIK, name="cik"),
        CheckConstraint(f"form IN {_FORMS}", name="form"),
    )

    workspace_id: Mapped[UUID] = mapped_column(primary_key=True)
    accession_number: Mapped[str] = mapped_column(String(20), primary_key=True)
    filename: Mapped[str] = mapped_column(String(255), primary_key=True)
    cik: Mapped[str] = mapped_column(String(10), primary_key=True)
    document_version_id: Mapped[UUID]
    form: Mapped[str] = mapped_column(String(4))
    filing_date: Mapped[date]
    report_date: Mapped[date | None]
    acceptance_datetime: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SecImportItemRow(Base):
    __tablename__ = "sec_import_items"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "job_id", "cik", "accession_number"],
            [
                f"sec_import_filings.{key}"
                for key in ("workspace_id", "job_id", "cik", "accession_number")
            ],
            name="fk_sec_item_filing",
        ),
        ForeignKeyConstraint(
            [*_SOURCE, "cik", "document_version_id"],
            [f"sec_source_issuers.{key}" for key in (*_SOURCE, "cik", "document_version_id")],
            name="fk_sec_item_verified_issuer",
        ),
        UniqueConstraint(
            "workspace_id",
            "job_id",
            "cik",
            "accession_number",
            "sequence",
            name="uq_sec_item_sequence",
        ),
        UniqueConstraint(
            "workspace_id",
            "job_id",
            "cik",
            "accession_number",
            "filename",
            name="uq_sec_item_filename",
        ),
        Index("ix_sec_item_source", *_SOURCE),
        *_selection_checks(),
        CheckConstraint(f"position >= 0 AND position < {MAX_IMPORT_ITEMS}", name="position"),
        CheckConstraint(
            f"attempts BETWEEN 0 AND {MAX_AUTOMATIC_ATTEMPTS} + manual_recoveries", name="attempts"
        ),
        CheckConstraint(
            f"manual_recoveries BETWEEN 0 AND {MAX_MANUAL_RECOVERIES}", name="recoveries"
        ),
        CheckConstraint(f"status IN {get_args(SecImportItemStatus.__value__)}", name="status"),
        CheckConstraint(f"error IN {get_args(SecImportError.__value__)}", name="error"),
        CheckConstraint(
            "(status IN ('CAPTURED','ALREADY_PRESENT')) = (document_version_id IS NOT NULL)",
            name="result",
        ),
        CheckConstraint(
            "(status IN ('FAILED','RETRY_WAIT')) = (error IS NOT NULL)", name="failure"
        ),
        CheckConstraint("(status = 'RETRY_WAIT') = (retry_at IS NOT NULL)", name="retry"),
        CheckConstraint(
            "status <> 'RETRY_WAIT' OR error IN ('SOURCE_BUSY','RATE_LIMITED',"
            "'DEPENDENCY_UNAVAILABLE','DOWNLOAD_TIMEOUT','METADATA_BUDGET')",
            name="transient",
        ),
        CheckConstraint(
            f"reserved_bytes BETWEEN 0 AND {MAX_IMPORT_BYTES} AND "
            "(reserved_bytes = 0 OR status = 'RUNNING')",
            name="reservation",
        ),
    )

    workspace_id: Mapped[UUID] = mapped_column(primary_key=True)
    job_id: Mapped[UUID] = mapped_column(primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    cik: Mapped[str] = mapped_column(String(10))
    accession_number: Mapped[str] = mapped_column(String(20))
    filename: Mapped[str] = mapped_column(String(255))
    sequence: Mapped[int] = mapped_column(BigInteger)
    document_type: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="PENDING")
    attempts: Mapped[int] = mapped_column(default=0)
    manual_recoveries: Mapped[int] = mapped_column(default=0)
    reserved_bytes: Mapped[int] = mapped_column(default=0)
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(32))
    document_version_id: Mapped[UUID | None]
