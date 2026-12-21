"""Preserve parenthesized SEC exhibit designators on selections and sources."""

from alembic import op

revision = "0035_sec_exhibit_labels"
down_revision = "0034_sec_purge"
branch_labels = None
depends_on = None

_OLD = r"^EX-[0-9]+([.-][A-Za-z0-9]+)*$"
_NEW = r"^EX-[0-9]+([.-][A-Za-z0-9]+)*([.]?([(][A-Za-z0-9]+[)])+)?$"


def _replace(pattern: str) -> None:
    for table in ("sec_document_sources", "sec_import_items"):
        name = op.f(f"ck_{table}_document_type")
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(
            name,
            table,
            f"document_type IN ('10-K','10-Q','8-K','6-K','20-F') OR document_type ~ '{pattern}'",
        )


def upgrade() -> None:
    _replace(_NEW)


def downgrade() -> None:
    # PostgreSQL validates both constraints transactionally. Refuse an
    # incompatible downgrade rather than rewriting any source identity.
    _replace(_OLD)
