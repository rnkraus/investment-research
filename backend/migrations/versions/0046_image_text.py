"""Derived text of PDF images, kept apart from the source text and its citations."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR

revision = "0046_image_text"
down_revision = "0045_chunk_search_context"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "image_text_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("document_version_id", sa.Uuid(), nullable=False),
        sa.Column("reader", sa.String(100), nullable=False),
        sa.Column("renderer", sa.String(100), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("tries", sa.Integer(), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True)),
        sa.Column("lease_id", sa.Uuid()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("workspace_id", "id", name="uq_image_text_run"),
        sa.UniqueConstraint(
            "workspace_id", "document_version_id", "reader", "renderer", name="uq_image_text_reader"
        ),
        # Deleting a document version removes its readings in the same statement.
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_version_id"],
            ["document_versions.workspace_id", "document_versions.id"],
            name="fk_image_text_run_version",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("state IN ('PENDING', 'READING', 'COMPLETED', 'FAILED')", name="state"),
        sa.CheckConstraint("tries BETWEEN 0 AND 6", name="tries"),
        sa.CheckConstraint(
            "(state IN ('PENDING', 'READING')) = (due_at IS NOT NULL) AND "
            "(due_at IS NULL) = (completed_at IS NOT NULL) AND "
            "(lease_id IS NULL OR due_at IS NOT NULL)",
            name="open_run",
        ),
    )
    op.create_index("ix_image_text_runs_due", "image_text_runs", ["workspace_id", "due_at"])
    op.create_table(
        "image_text_pages",
        sa.Column("workspace_id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("page_number", sa.Integer(), primary_key=True),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("regions", JSONB(), nullable=False),
        sa.Column("text", sa.Text()),
        sa.Column("reading", JSONB()),
        sa.Column(
            "search_vector",
            TSVECTOR(),
            sa.Computed(
                "to_tsvector('english'::regconfig, COALESCE(text, ''::text))", persisted=True
            ),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "run_id"],
            ["image_text_runs.workspace_id", "image_text_runs.id"],
            name="fk_image_text_page_run",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("page_number > 0", name="page_number"),
        sa.CheckConstraint("state IN ('PENDING', 'READ', 'FAILED', 'SKIPPED')", name="state"),
        sa.CheckConstraint(
            "(state = 'READ') = (text IS NOT NULL) AND (state = 'READ') = (reading IS NOT NULL)",
            name="read_page",
        ),
        sa.CheckConstraint("char_length(text) <= 200000", name="text_length"),
    )


def downgrade() -> None:
    op.drop_table("image_text_pages")
    op.drop_table("image_text_runs")
