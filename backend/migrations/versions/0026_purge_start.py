"""Record the latest cleanup start without scheduling historical attempts."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026_purge_start"
down_revision: str | Sequence[str] | None = "0025_purge_attempts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "document_purge_attempts",
        sa.Column("last_started_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("SELECT 1 FROM document_purge_attempts WHERE last_started_at IS NOT NULL LIMIT 1")
    ):
        raise RuntimeError("Cannot discard recorded purge execution times")
    op.drop_column("document_purge_attempts", "last_started_at")
