"""Search words of a chunk that are not part of its source text."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import TSVECTOR

revision = "0045_chunk_search_context"
down_revision = "0044_document_embedding_cache"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing chunks keep an empty context, so their ranking does not change.
    op.add_column("chunks", sa.Column("search_context", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_chunks_search_context_length"),
        "chunks",
        "char_length(search_context) BETWEEN 1 AND 800",
    )
    op.add_column(
        "chunks",
        sa.Column(
            "context_vector",
            TSVECTOR(),
            sa.Computed(
                "to_tsvector('english'::regconfig, COALESCE(search_context, ''::text))",
                persisted=True,
            ),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("chunks", "context_vector")
    op.drop_constraint(op.f("ck_chunks_search_context_length"), "chunks", type_="check")
    op.drop_column("chunks", "search_context")
