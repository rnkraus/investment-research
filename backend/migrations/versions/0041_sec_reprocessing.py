"""Keep one unfinished SEC replacement per current version."""

import sqlalchemy as sa
from alembic import op

revision = "0041_sec_reprocessing"
down_revision = "0040_sec_company_groups"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("processing_runs", sa.Column("replaces_run_id", sa.Uuid()))
    op.create_foreign_key(
        "fk_processing_predecessor",
        "processing_runs",
        "processing_runs",
        ["workspace_id", "document_version_id", "replaces_run_id"],
        ["workspace_id", "document_version_id", "id"],
    )
    op.create_index(
        "uq_processing_pending_replacement",
        "processing_runs",
        ["workspace_id", "document_version_id"],
        unique=True,
        postgresql_where=sa.text(
            "replaces_run_id IS NOT NULL AND state NOT IN ('FAILED','SEARCHABLE')"
        ),
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE processing_runs ADD CONSTRAINT ck_no_replacements "
        "CHECK (replaces_run_id IS NULL)"
    )
    op.drop_constraint(op.f("ck_no_replacements"), "processing_runs", type_="check")
    op.drop_index("uq_processing_pending_replacement", table_name="processing_runs")
    op.drop_constraint("fk_processing_predecessor", "processing_runs", type_="foreignkey")
    op.drop_column("processing_runs", "replaces_run_id")
