"""Printed position of words that can name the columns of a PDF table."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0051_word_spans"
down_revision = "0050_removed_vectors"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing blocks keep no positions. Only a new parser run can add them.
    op.add_column("structure_blocks", sa.Column("word_spans", ARRAY(sa.Integer()), nullable=True))
    op.create_check_constraint(
        op.f("ck_structure_blocks_valid_word_spans"),
        "structure_blocks",
        "word_spans IS NULL OR (source_locator_kind = 'PDF_PAGE' "
        "AND cardinality(word_spans) > 0 AND array_ndims(word_spans) = 2 "
        "AND array_length(word_spans, 2) = 3)",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_structure_blocks_valid_word_spans"), "structure_blocks", type_="check"
    )
    op.drop_column("structure_blocks", "word_spans")
