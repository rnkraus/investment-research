"""Remember explicit SEC issuer group choices independently of document lifetimes."""

import sqlalchemy as sa
from alembic import op

revision = "0040_sec_company_groups"
down_revision = "0039_chunk_source_ranges"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sec_company_groups",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("cik", sa.String(10), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("reviewed_by", sa.Uuid(), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("workspace_id", "cik"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "company_id"],
            ["companies.workspace_id", "companies.id"],
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("cik ~ '^[0-9]{10}$' AND cik <> '0000000000'", name="cik"),
    )


def downgrade() -> None:
    op.drop_table("sec_company_groups")
