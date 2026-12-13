"""Track new purge executions without inventing attempt counts for legacy receipts."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0025_purge_attempts"
down_revision: str | Sequence[str] | None = "0024_purge_outbox"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "document_purge_attempts",
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("attempt_count", sa.BigInteger(), nullable=False),
        sa.Column("manual_retry_pending", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("workspace_id", "document_id"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["document_deletions.workspace_id", "document_deletions.document_id"],
            name="fk_purge_attempts_receipt",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("attempt_count >= 0", name="nonnegative_count"),
        sa.CheckConstraint(
            "NOT manual_retry_pending OR attempt_count >= 5", name="manual_after_exhaustion"
        ),
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT 1 FROM document_purge_attempts LIMIT 1")):
        raise RuntimeError("Cannot discard durable purge attempt accounting")
    op.drop_table("document_purge_attempts")
