"""Printed position of every number of a PDF block, to assign the values of its tables."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0049_value_edges"
down_revision = "0048_display_names"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing blocks keep no positions. Only a new parser run can add them.
    op.add_column("structure_blocks", sa.Column("value_edges", ARRAY(sa.Integer()), nullable=True))
    op.create_check_constraint(
        op.f("ck_structure_blocks_valid_value_edges"),
        "structure_blocks",
        "value_edges IS NULL OR (source_locator_kind = 'PDF_PAGE' "
        "AND cardinality(value_edges) > 0)",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_structure_blocks_valid_value_edges"), "structure_blocks", type_="check"
    )
    op.drop_column("structure_blocks", "value_edges")
