"""Retire SEC confirmation keys without retaining purged source data."""

import sqlalchemy as sa
from alembic import op

revision = "0034_sec_purge"
down_revision = "0033_sec_execution"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sec_import_tombstones",
        sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id"), primary_key=True),
        sa.Column("request_id", sa.Uuid(), primary_key=True),
        sa.Column("purged_at", sa.DateTime(timezone=True), nullable=False),
    )
    for column in ("request_id", "fingerprint"):
        op.alter_column("sec_import_jobs", column, nullable=True)
    op.create_check_constraint(
        op.f("ck_sec_import_jobs_replay_pair"),
        "sec_import_jobs",
        "(request_id IS NULL) = (fingerprint IS NULL)",
    )


def downgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM sec_import_tombstones)
                OR EXISTS (SELECT 1 FROM sec_import_jobs WHERE request_id IS NULL) THEN
                RAISE EXCEPTION 'Cannot discard SEC replay protection';
            END IF;
        END $$;
    """)
    op.drop_constraint(op.f("ck_sec_import_jobs_replay_pair"), "sec_import_jobs", type_="check")
    for column in ("request_id", "fingerprint"):
        op.alter_column("sec_import_jobs", column, nullable=False)
    op.drop_table("sec_import_tombstones")
