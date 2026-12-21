"""Persist manual SEC confirmations, fenced claims and verified source bindings."""

import sqlalchemy as sa
from alembic import op

revision = "0031_sec_imports"
down_revision = "0030_support_warnings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sec_import_jobs",
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("charged_bytes", sa.Integer(), nullable=False),
        sa.Column("reserved_bytes", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "fingerprint ~ '^[0-9a-f]{64}$'", name=op.f("ck_sec_import_jobs_fingerprint")
        ),
        sa.CheckConstraint(
            "charged_bytes >= 0 AND reserved_bytes >= 0 AND charged_bytes + "
            "reserved_bytes <= 104857600",
            name=op.f("ck_sec_import_jobs_budget"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_sec_import_jobs_workspace_id_workspaces"),
        ),
        sa.PrimaryKeyConstraint("workspace_id", "id", name=op.f("pk_sec_import_jobs")),
        sa.UniqueConstraint(
            "workspace_id", "request_id", name=op.f("uq_sec_import_jobs_workspace_id_request_id")
        ),
    )
    op.create_table(
        "sec_import_filings",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("cik", sa.String(length=10), nullable=False),
        sa.Column("accession_number", sa.String(length=20), nullable=False),
        sa.Column("filing_date", sa.Date(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "accession_number ~ '^[0-9]{10}-[0-9]{2}-[0-9]{6}$'",
            name=op.f("ck_sec_import_filings_accession"),
        ),
        sa.CheckConstraint(
            "cik ~ '^[0-9]{10}$' AND cik <> '0000000000'", name=op.f("ck_sec_import_filings_cik")
        ),
        sa.CheckConstraint(
            "(lease_token IS NULL) = (lease_expires_at IS NULL)",
            name=op.f("ck_sec_import_filings_lease"),
        ),
        sa.CheckConstraint("generation >= 1", name=op.f("ck_sec_import_filings_generation")),
        sa.ForeignKeyConstraint(
            ["workspace_id", "job_id"],
            ["sec_import_jobs.workspace_id", "sec_import_jobs.id"],
            name=op.f("fk_sec_import_filings_workspace_id_job_id_sec_import_jobs"),
        ),
        sa.PrimaryKeyConstraint("workspace_id", "id", name=op.f("pk_sec_import_filings")),
        sa.UniqueConstraint(
            "workspace_id", "job_id", "cik", "accession_number", name="uq_sec_job_filing"
        ),
    )
    op.create_index(
        "ix_sec_filing_lease",
        "sec_import_filings",
        ["workspace_id", "lease_expires_at"],
        unique=False,
    )
    op.create_table(
        "sec_document_sources",
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("accession_number", sa.String(length=20), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("archive_cik", sa.String(length=10), nullable=False),
        sa.Column("sequence", sa.BigInteger(), nullable=False),
        sa.Column("document_type", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("owner_job_id", sa.Uuid(), nullable=True),
        sa.Column("owner_cik", sa.String(length=10), nullable=True),
        sa.Column("claim_token", sa.Uuid(), nullable=True),
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("document_id", sa.Uuid(), nullable=True),
        sa.Column("document_version_id", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "accession_number ~ '^[0-9]{10}-[0-9]{2}-[0-9]{6}$'",
            name=op.f("ck_sec_document_sources_accession"),
        ),
        sa.CheckConstraint(
            "archive_cik ~ '^[0-9]{10}$' AND archive_cik <> '0000000000'",
            name=op.f("ck_sec_document_sources_archive_cik"),
        ),
        sa.CheckConstraint(
            "document_type IN ('10-K','10-Q','8-K','6-K','20-F') OR document_type ~ "
            "'^EX-[0-9]+([.-][A-Za-z0-9]+)*$'",
            name=op.f("ck_sec_document_sources_document_type"),
        ),
        sa.CheckConstraint(
            "filename ~ '^[A-Za-z0-9_-]+([.][A-Za-z0-9_-]+)*$'",
            name=op.f("ck_sec_document_sources_filename"),
        ),
        sa.CheckConstraint(
            "(document_id IS NULL) = (document_version_id IS NULL) AND (owner_job_id IS "
            "NULL) = (document_id IS NOT NULL) AND (owner_cik IS NULL) = (owner_job_id "
            "IS NULL) AND (claim_token IS NULL) = (owner_job_id IS NULL) AND "
            "(claim_expires_at IS NULL) = (owner_job_id IS NULL)",
            name=op.f("ck_sec_document_sources_ownership"),
        ),
        sa.CheckConstraint("generation >= 1", name=op.f("ck_sec_document_sources_generation")),
        sa.CheckConstraint("sequence > 0", name=op.f("ck_sec_document_sources_sequence")),
        sa.CheckConstraint("size_bytes > 0", name=op.f("ck_sec_document_sources_size")),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id", "document_version_id"],
            [
                "document_versions.workspace_id",
                "document_versions.document_id",
                "document_versions.id",
            ],
            name="fk_sec_source_version",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "owner_job_id", "owner_cik", "accession_number"],
            [
                "sec_import_filings.workspace_id",
                "sec_import_filings.job_id",
                "sec_import_filings.cik",
                "sec_import_filings.accession_number",
            ],
            name="fk_sec_source_owner",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_sec_document_sources_workspace_id_workspaces"),
        ),
        sa.PrimaryKeyConstraint(
            "workspace_id", "accession_number", "filename", name=op.f("pk_sec_document_sources")
        ),
        sa.UniqueConstraint(
            "workspace_id",
            "accession_number",
            "filename",
            "document_version_id",
            name="uq_sec_bound_source",
        ),
        sa.UniqueConstraint(
            "workspace_id",
            "document_version_id",
            name=op.f("uq_sec_document_sources_workspace_id_document_version_id"),
        ),
    )
    op.create_table(
        "sec_source_issuers",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("accession_number", sa.String(length=20), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("cik", sa.String(length=10), nullable=False),
        sa.Column("document_version_id", sa.Uuid(), nullable=False),
        sa.Column("form", sa.String(length=4), nullable=False),
        sa.Column("filing_date", sa.Date(), nullable=False),
        sa.Column("report_date", sa.Date(), nullable=True),
        sa.Column("acceptance_datetime", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "cik ~ '^[0-9]{10}$' AND cik <> '0000000000'", name=op.f("ck_sec_source_issuers_cik")
        ),
        sa.CheckConstraint(
            "form IN ('10-K','10-Q','8-K','6-K','20-F')", name=op.f("ck_sec_source_issuers_form")
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "accession_number", "filename", "document_version_id"],
            [
                "sec_document_sources.workspace_id",
                "sec_document_sources.accession_number",
                "sec_document_sources.filename",
                "sec_document_sources.document_version_id",
            ],
            name="fk_sec_issuer_bound_source",
        ),
        sa.PrimaryKeyConstraint(
            "workspace_id",
            "accession_number",
            "filename",
            "cik",
            name=op.f("pk_sec_source_issuers"),
        ),
        sa.UniqueConstraint(
            "workspace_id",
            "accession_number",
            "filename",
            "cik",
            "document_version_id",
            name="uq_sec_issuer_version",
        ),
    )
    op.create_table(
        "sec_import_items",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("cik", sa.String(length=10), nullable=False),
        sa.Column("accession_number", sa.String(length=20), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("sequence", sa.BigInteger(), nullable=False),
        sa.Column("document_type", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("manual_recoveries", sa.Integer(), nullable=False),
        sa.Column("reserved_bytes", sa.Integer(), nullable=False),
        sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.String(length=32), nullable=True),
        sa.Column("document_version_id", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "(status = 'RETRY_WAIT') = (retry_at IS NOT NULL)",
            name=op.f("ck_sec_import_items_retry"),
        ),
        sa.CheckConstraint(
            "(status IN ('CAPTURED','ALREADY_PRESENT')) = (document_version_id IS NOT NULL)",
            name=op.f("ck_sec_import_items_result"),
        ),
        sa.CheckConstraint(
            "(status IN ('FAILED','RETRY_WAIT')) = (error IS NOT NULL)",
            name=op.f("ck_sec_import_items_failure"),
        ),
        sa.CheckConstraint(
            "document_type IN ('10-K','10-Q','8-K','6-K','20-F') OR document_type ~ "
            "'^EX-[0-9]+([.-][A-Za-z0-9]+)*$'",
            name=op.f("ck_sec_import_items_document_type"),
        ),
        sa.CheckConstraint(
            "error IN ('SELECTION_INVALID', 'UNSUPPORTED_FORMAT', 'INVALID_ORIGINAL', "
            "'SIZE_LIMIT', 'IMPORT_BUDGET', 'METADATA_BUDGET', 'SOURCE_CONFLICT', "
            "'SOURCE_BUSY', 'SOURCE_UNAVAILABLE', 'ACCESS_DENIED', 'RATE_LIMITED', "
            "'DEPENDENCY_UNAVAILABLE', 'DOWNLOAD_TIMEOUT', 'ATTEMPTS_EXHAUSTED')",
            name=op.f("ck_sec_import_items_error"),
        ),
        sa.CheckConstraint(
            "filename ~ '^[A-Za-z0-9_-]+([.][A-Za-z0-9_-]+)*$'",
            name=op.f("ck_sec_import_items_filename"),
        ),
        sa.CheckConstraint(
            "reserved_bytes BETWEEN 0 AND 104857600 AND (reserved_bytes = 0 OR status = 'RUNNING')",
            name=op.f("ck_sec_import_items_reservation"),
        ),
        sa.CheckConstraint(
            "status <> 'RETRY_WAIT' OR error IN "
            "('SOURCE_BUSY','RATE_LIMITED','DEPENDENCY_UNAVAILABLE','DOWNLOAD_TIMEOUT','METADATA_BUDGET')",
            name=op.f("ck_sec_import_items_transient"),
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'RETRY_WAIT', 'CAPTURED', "
            "'ALREADY_PRESENT', 'FAILED')",
            name=op.f("ck_sec_import_items_status"),
        ),
        sa.CheckConstraint(
            "attempts BETWEEN 0 AND 3 + manual_recoveries",
            name=op.f("ck_sec_import_items_attempts"),
        ),
        sa.CheckConstraint(
            "manual_recoveries BETWEEN 0 AND 1", name=op.f("ck_sec_import_items_recoveries")
        ),
        sa.CheckConstraint(
            "position >= 0 AND position < 100", name=op.f("ck_sec_import_items_position")
        ),
        sa.CheckConstraint("sequence > 0", name=op.f("ck_sec_import_items_sequence")),
        sa.ForeignKeyConstraint(
            ["workspace_id", "accession_number", "filename", "cik", "document_version_id"],
            [
                "sec_source_issuers.workspace_id",
                "sec_source_issuers.accession_number",
                "sec_source_issuers.filename",
                "sec_source_issuers.cik",
                "sec_source_issuers.document_version_id",
            ],
            name="fk_sec_item_verified_issuer",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "job_id", "cik", "accession_number"],
            [
                "sec_import_filings.workspace_id",
                "sec_import_filings.job_id",
                "sec_import_filings.cik",
                "sec_import_filings.accession_number",
            ],
            name="fk_sec_item_filing",
        ),
        sa.PrimaryKeyConstraint(
            "workspace_id", "job_id", "position", name=op.f("pk_sec_import_items")
        ),
        sa.UniqueConstraint(
            "workspace_id",
            "job_id",
            "cik",
            "accession_number",
            "filename",
            name="uq_sec_item_filename",
        ),
        sa.UniqueConstraint(
            "workspace_id",
            "job_id",
            "cik",
            "accession_number",
            "sequence",
            name="uq_sec_item_sequence",
        ),
    )
    op.create_index(
        "ix_sec_item_source",
        "sec_import_items",
        ["workspace_id", "accession_number", "filename"],
        unique=False,
    )


def downgrade() -> None:
    occupied = op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM sec_import_jobs) "
            "OR EXISTS (SELECT 1 FROM sec_document_sources)"
        )
    )
    if occupied:
        raise RuntimeError("Cannot discard SEC import jobs or source bindings")
    op.drop_table("sec_import_items")
    op.drop_table("sec_source_issuers")
    op.drop_table("sec_document_sources")
    op.drop_table("sec_import_filings")
    op.drop_table("sec_import_jobs")
