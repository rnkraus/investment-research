"""Further names of a company and an own display name for a document."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0048_display_names"
down_revision = "0047_image_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "company_aliases",
        sa.Column("workspace_id", UUID(as_uuid=True), nullable=False),
        sa.Column("normalized_name", sa.String(600, collation="C"), nullable=False),
        sa.Column("company_id", UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.CheckConstraint(
            "char_length(name) > 1 AND name = btrim(name)",
            name=op.f("ck_company_aliases_valid_name"),
        ),
        sa.CheckConstraint("position >= 0", name=op.f("ck_company_aliases_valid_position")),
        sa.ForeignKeyConstraint(
            ["workspace_id", "company_id"],
            ["companies.workspace_id", "companies.id"],
            name=op.f("fk_company_aliases_workspace_id_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("workspace_id", "normalized_name", name=op.f("pk_company_aliases")),
    )
    op.create_index(
        op.f("ix_company_aliases_workspace_id_company_id"),
        "company_aliases",
        ["workspace_id", "company_id"],
    )
    # The captured title of a version never changes. This name only replaces it on screen.
    op.add_column("documents", sa.Column("display_name", sa.String(300), nullable=True))
    op.create_check_constraint(
        op.f("ck_documents_valid_display_name"),
        "documents",
        "char_length(display_name) > 0 AND display_name = btrim(display_name)",
    )


def downgrade() -> None:
    connection = op.get_bind()
    connection.execute(sa.text("LOCK TABLE documents, company_aliases IN ACCESS EXCLUSIVE MODE"))
    if connection.scalar(sa.text("SELECT 1 FROM company_aliases LIMIT 1")):
        raise RuntimeError("Cannot downgrade: further company names exist")
    if connection.scalar(sa.text("SELECT 1 FROM documents WHERE display_name IS NOT NULL LIMIT 1")):
        raise RuntimeError("Cannot downgrade: document display names exist")
    op.drop_constraint(op.f("ck_documents_valid_display_name"), "documents", type_="check")
    op.drop_column("documents", "display_name")
    op.drop_table("company_aliases")
