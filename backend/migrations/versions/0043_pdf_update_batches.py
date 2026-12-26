"""Bind a confirmed PDF selection to its independently processed runs."""

import sqlalchemy as sa
from alembic import op

revision = "0043_pdf_update_batches"
down_revision = "0042_sec_notice_review"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pdf_batch_members",
        sa.Column("workspace_id", sa.Uuid(), primary_key=True),
        sa.Column("request_id", sa.Uuid(), primary_key=True),
        sa.Column("position", sa.Integer(), primary_key=True),
        sa.Column("document_version_id", sa.Uuid(), nullable=False),
        sa.Column("processing_run_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("selection_digest", sa.String(64), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_version_id", "processing_run_id"],
            [
                "processing_runs.workspace_id",
                "processing_runs.document_version_id",
                "processing_runs.id",
            ],
            name="fk_pdf_batch_run",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "workspace_id", "request_id", "document_version_id", name="uq_pdf_batch_version"
        ),
        sa.CheckConstraint("position >= 0 AND position < 20", name="position"),
    )


def downgrade() -> None:
    op.execute("ALTER TABLE pdf_batch_members ADD CONSTRAINT ck_empty_batch CHECK (false)")
    op.drop_table("pdf_batch_members")
