"""Persist SEC extraction manifests and page-free HTML blocks."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0037_sec_html_extractions"
down_revision = "0036_sec_html_capture"
branch_labels = None
depends_on = None

_TABLE = "sec_html_extractions"
_CHECK = """
status IN ('SUCCESS','SUCCESS_WITH_WARNINGS','REVIEW_REQUIRED')
AND original_sha256 ~ '^[0-9a-f]{64}$'
AND jsonb_typeof(diagnostics) = 'object'
AND jsonb_typeof(block_manifest) = 'array'
AND jsonb_array_length(block_manifest) BETWEEN 0 AND 20000
AND (status = 'REVIEW_REQUIRED') = (jsonb_array_length(block_manifest) = 0)
"""


def _locators(allowed: str) -> None:
    name = op.f("ck_structure_blocks_valid_source_locator")
    op.drop_constraint(name, "structure_blocks", type_="check")
    op.create_check_constraint(
        name,
        "structure_blocks",
        "(source_locator_kind = 'PDF_PAGE' AND page_number > 0) OR "
        f"(source_locator_kind IN ({allowed}) AND page_number IS NULL)",
    )


def upgrade() -> None:
    _locators("'TEXT_PASSAGE','HTML_BLOCK'")
    op.create_table(
        _TABLE,
        sa.Column("workspace_id", sa.Uuid(), primary_key=True),
        sa.Column("processing_run_id", sa.Uuid(), primary_key=True),
        sa.Column("document_version_id", sa.Uuid(), nullable=False),
        sa.Column("original_sha256", sa.String(64), nullable=False),
        sa.Column("parser_version", sa.String(128), nullable=False),
        sa.Column("normalization_version", sa.String(128), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("diagnostics", JSONB(), nullable=False),
        sa.Column("block_manifest", JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_version_id", "processing_run_id"],
            [
                "processing_runs.workspace_id",
                "processing_runs.document_version_id",
                "processing_runs.id",
            ],
            ondelete="CASCADE",
            name="fk_sec_html_extraction_run",
        ),
        sa.CheckConstraint(_CHECK, name=op.f("ck_sec_html_extractions_valid_manifest")),
    )
    op.execute("""CREATE TRIGGER immutable_sec_html_extraction
        BEFORE UPDATE OR DELETE ON sec_html_extractions
        FOR EACH ROW EXECUTE FUNCTION reject_m0_0_immutable_row_change()""")
    op.execute("""CREATE TRIGGER immutable_sec_html_block
        BEFORE UPDATE OR DELETE ON structure_blocks
        FOR EACH ROW WHEN (OLD.source_locator_kind = 'HTML_BLOCK')
        EXECUTE FUNCTION reject_m0_0_immutable_row_change()""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS(SELECT 1 FROM sec_html_extractions) THEN
          RAISE EXCEPTION 'Cannot discard stored SEC extractions' USING ERRCODE='23514';
        END IF;
        END $$""")
    _locators("'TEXT_PASSAGE'")
    op.execute("DROP TRIGGER immutable_sec_html_block ON structure_blocks")
    op.drop_table(_TABLE)
