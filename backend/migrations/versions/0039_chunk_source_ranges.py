"""Preserve ordered source membership for SEC HTML chunks."""

import sqlalchemy as sa
from alembic import op

revision = "0039_chunk_source_ranges"
down_revision = "0038_html_evidence"
branch_labels = None
depends_on = None

_SCOPE = ["workspace_id", "processing_run_id", "document_version_id"]
_PARENT = [*_SCOPE, "chunk_set_id", "id"]
_TABLE = "chunk_source_ranges"


def upgrade() -> None:
    op.create_unique_constraint("uq_chunks_scoped_set_id", "chunks", _PARENT)
    op.create_table(
        _TABLE,
        *(
            sa.Column(key, sa.Uuid(), nullable=False)
            for key in [*_SCOPE, "chunk_set_id", "chunk_id", "structure_block_id"]
        ),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("chunk_start", sa.Integer(), nullable=False),
        sa.Column("chunk_end", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("workspace_id", "chunk_id", "ordinal"),
        sa.UniqueConstraint(
            "workspace_id", "chunk_set_id", "structure_block_id", name="uq_range_set_block"
        ),
        sa.ForeignKeyConstraint(
            [*_SCOPE, "chunk_set_id", "chunk_id"],
            [f"chunks.{k}" for k in _PARENT],
            name="fk_range_chunk",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            [*_SCOPE, "structure_block_id"],
            [f"structure_blocks.{k}" for k in [*_SCOPE, "id"]],
            name="fk_range_block",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("ordinal BETWEEN 0 AND 63", name="member"),
        sa.CheckConstraint(
            "chunk_start >= 0 AND chunk_end > chunk_start AND chunk_end <= 4000", name="bounds"
        ),
    )


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM chunk_source_ranges)
           OR EXISTS (SELECT FROM chunk_sets WHERE chunker_version = 'sec-html-blocks-v1')
        THEN RAISE EXCEPTION 'Cannot discard chunk source mappings' USING ERRCODE='23514';
        END IF;
    END $$""")
    op.drop_table(_TABLE)
    op.drop_constraint("uq_chunks_scoped_set_id", "chunks", type_="unique")
