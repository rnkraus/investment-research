"""Retain review-only statement warnings alongside saved chat answers."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0030_support_warnings"
down_revision: str | Sequence[str] | None = "0029_follow_up_rewrite"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("answers", sa.Column("support_warnings", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("answers", "support_warnings")
