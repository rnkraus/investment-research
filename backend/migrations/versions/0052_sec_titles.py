"""Short title of a SEC document without the name of its company."""

import sqlalchemy as sa
from alembic import op

revision = "0052_sec_titles"
down_revision = "0051_word_spans"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing filings keep their present title until the owner runs assign_sec_titles.
    op.add_column("sec_document_sources", sa.Column("title", sa.String(250), nullable=True))
    op.add_column("sec_document_sources", sa.Column("title_rules", sa.String(32), nullable=True))
    op.create_check_constraint(
        op.f("ck_sec_document_sources_title"),
        "sec_document_sources",
        "(title IS NULL) = (title_rules IS NULL) AND title = btrim(title) AND title <> '' "
        "AND (title IS NULL OR document_version_id IS NOT NULL)",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_sec_document_sources_title"), "sec_document_sources", type_="check")
    op.drop_column("sec_document_sources", "title_rules")
    op.drop_column("sec_document_sources", "title")
