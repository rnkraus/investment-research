"""Bind evidence to the locator of its immutable block, including SEC HTML."""

from alembic import op

revision = "0038_html_evidence"
down_revision = "0037_sec_html_extractions"
branch_labels = None
depends_on = None


def _check(table: str, rule: str) -> None:
    name = op.f(f"ck_{table}_valid_source_locator")
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, rule)


_BLOCK = (
    "(source_locator_kind = 'PDF_PAGE' AND page_number > 0) OR "
    "(source_locator_kind IN ('TEXT_PASSAGE','HTML_BLOCK') AND page_number IS NULL)"
)
_SPAN = (
    "(source_locator_kind = 'PDF_PAGE' AND page_number > 0 "
    "AND source_start_character IS NULL AND source_end_character IS NULL) OR "
    "(source_locator_kind = 'TEXT_PASSAGE' AND page_number IS NULL "
    "AND source_start_character >= 0 "
    "AND source_end_character > source_start_character "
    "AND source_end_character - source_start_character = char_length(exact_text))"
)


def upgrade() -> None:
    # SQL CHECK accepts UNKNOWN. Require true even for nullable location columns.
    _check("structure_blocks", f"({_BLOCK}) IS TRUE")
    _check(
        "evidence_spans",
        f"({_SPAN}) IS TRUE OR (source_locator_kind = 'HTML_BLOCK' AND page_number IS NULL "
        "AND source_start_character IS NULL AND source_end_character IS NULL)",
    )
    op.create_unique_constraint(
        "uq_structure_blocks_id_locator", "structure_blocks", ["id", "source_locator_kind"]
    )
    op.create_foreign_key(
        "fk_evidence_spans_block_locator",
        "evidence_spans",
        "structure_blocks",
        ["structure_block_id", "source_locator_kind"],
        ["id", "source_locator_kind"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    # Restoring the previous check refuses a lossy downgrade if HTML spans exist.
    _check("evidence_spans", _SPAN)
    _check("structure_blocks", _BLOCK)
    op.drop_constraint("fk_evidence_spans_block_locator", "evidence_spans", type_="foreignkey")
    op.drop_constraint("uq_structure_blocks_id_locator", "structure_blocks", type_="unique")
