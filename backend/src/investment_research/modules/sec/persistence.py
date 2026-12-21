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
        CheckConstraint("generation >= 1", name="generation"),
        CheckConstraint(
            "(document_id IS NULL) = (document_version_id IS NULL) AND "
            "(owner_job_id IS NULL) = (document_id IS NOT NULL) AND "
            "(owner_cik IS NULL) = (owner_job_id IS NULL) AND "
            "(claim_token IS NULL) = (owner_job_id IS NULL) AND "
            "(claim_expires_at IS NULL) = (owner_job_id IS NULL)",
            name="ownership",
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
    claim_token: Mapped[UUID | None]
    claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    document_id: Mapped[UUID | None]
    document_version_id: Mapped[UUID | None]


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
