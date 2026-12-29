"""Cite table values read from an image, always apart from the text of the document."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0047_image_evidence"
down_revision = "0046_image_text"
branch_labels = None
depends_on = None


_NO_OFFSETS = "source_start_character IS NULL AND source_end_character IS NULL"


def _locators(pages: str) -> None:
    """Allow the given kinds with a page. A reading of an image is never stored as PDF_PAGE."""
    rules = {
        "structure_blocks": (
            f"(source_locator_kind IN ({pages}) AND page_number > 0) OR "
            "(source_locator_kind IN ('TEXT_PASSAGE','HTML_BLOCK') AND page_number IS NULL)"
        ),
        "evidence_spans": (
            f"(source_locator_kind IN ({pages}) AND page_number > 0 AND {_NO_OFFSETS}) OR "
            f"(source_locator_kind = 'HTML_BLOCK' AND page_number IS NULL AND {_NO_OFFSETS}) OR "
            "(source_locator_kind = 'TEXT_PASSAGE' AND page_number IS NULL "
            "AND source_start_character >= 0 "
            "AND source_end_character > source_start_character "
            "AND source_end_character - source_start_character = char_length(exact_text))"
        ),
    }
    for table, rule in rules.items():
        name = op.f(f"ck_{table}_valid_source_locator")
        op.drop_constraint(name, table, type_="check")
        # SQL CHECK accepts UNKNOWN. Require true even for nullable location columns.
        op.create_check_constraint(name, table, f"({rule}) IS TRUE")


def upgrade() -> None:
    _locators("'PDF_PAGE','PDF_IMAGE_REGION'")
    op.create_table(
        "image_evidence",
        sa.Column("workspace_id", sa.Uuid(), primary_key=True),
        sa.Column("structure_block_id", sa.Uuid(), primary_key=True),
        sa.Column("image_text_run_id", sa.Uuid(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("marks", JSONB(), nullable=False),
        sa.Column("unit_header", sa.String(120)),
        sa.Column("image_sha256", sa.String(64), nullable=False),
        sa.Column("image_bytes", sa.Integer(), nullable=False),
        sa.Column("image_width", sa.Integer(), nullable=False),
        sa.Column("image_height", sa.Integer(), nullable=False),
        # Deleting the block or the reading removes the row in the same statement.
        sa.ForeignKeyConstraint(
            ["workspace_id", "structure_block_id"],
            ["structure_blocks.workspace_id", "structure_blocks.id"],
            name="fk_image_evidence_block",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "image_text_run_id", "page_number"],
            [
                "image_text_pages.workspace_id",
                "image_text_pages.run_id",
                "image_text_pages.page_number",
            ],
            name="fk_image_evidence_page",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("image_sha256 ~ '^[a-f0-9]{64}$'", name="image_sha256"),
        sa.CheckConstraint(
            "image_bytes BETWEEN 1 AND 8388608 AND image_width BETWEEN 1 AND 1600 "
            "AND image_height BETWEEN 1 AND 1600",
            name="image_size",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(marks) = 'array' AND jsonb_array_length(marks) > 0", name="marks"
        ),
    )
    op.create_index(
        "ix_image_evidence_page",
        "image_evidence",
        ["workspace_id", "image_text_run_id", "page_number"],
    )


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS(SELECT 1 FROM structure_blocks
                  WHERE source_locator_kind = 'PDF_IMAGE_REGION') THEN
          RAISE EXCEPTION 'Cannot discard evidence read from images' USING ERRCODE='23514';
        END IF;
        END $$""")
    op.drop_table("image_evidence")
    _locators("'PDF_PAGE'")
