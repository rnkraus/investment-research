"""Receipt for processing runs whose vectors were removed from the dense index."""

import sqlalchemy as sa
from alembic import op

revision = "0050_removed_vectors"
down_revision = "0049_value_edges"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing runs start without a receipt, so the cleanup also covers earlier replacements.
    op.add_column(
        "processing_runs",
        sa.Column("vectors_removed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_processing_runs_finished_before_vector_removal"),
        "processing_runs",
        "vectors_removed_at IS NULL OR state IN ('SEARCHABLE', 'FAILED')",
    )


def downgrade() -> None:
    # Without receipts a later upgrade repeats the removal, which changes nothing.
    op.drop_constraint(
        op.f("ck_processing_runs_finished_before_vector_removal"), "processing_runs", type_="check"
    )
    op.drop_column("processing_runs", "vectors_removed_at")
