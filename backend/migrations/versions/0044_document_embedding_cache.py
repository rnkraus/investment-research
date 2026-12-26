"""Disposable raw vectors scoped to one immutable document version."""

import sqlalchemy as sa
from alembic import op

revision = "0044_document_embedding_cache"
down_revision = "0043_pdf_update_batches"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "document_embedding_cache",
        sa.Column("workspace_id", sa.Uuid(), primary_key=True),
        sa.Column("document_version_id", sa.Uuid(), primary_key=True),
        sa.Column("input_key", sa.LargeBinary(), primary_key=True),
        sa.Column("payload", sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_version_id"],
            ["document_versions.workspace_id", "document_versions.id"],
            name="fk_embedding_cache_version",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("octet_length(input_key) = 32", name="key_size"),
        sa.CheckConstraint("octet_length(payload) = 12320", name="payload_size"),
    )


def downgrade() -> None:
    op.drop_table("document_embedding_cache")
