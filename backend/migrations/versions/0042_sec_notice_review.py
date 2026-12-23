"""Account for at most one SEC notice review per processing run."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0042_sec_notice_review"
down_revision: str | Sequence[str] | None = "0041_sec_reprocessing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _replace_checks(*, allow_notice: bool) -> None:
    research_kinds = (
        "'QUERY_EMBEDDING', 'ANSWER_GENERATION', 'STATEMENT_SUPPORT', 'RERANKING', 'QUERY_PLANNING'"
    )
    workspace_kinds = "'ARCHIVE_QUERY_EMBEDDING', 'FOLLOW_UP_REWRITE'"
    processing_kinds = "'DOCUMENT_EMBEDDING'"
    if allow_notice:
        processing_kinds += ", 'SEC_NOTICE_REVIEW'"
    allowed_kinds = f"{processing_kinds}, {research_kinds}, {workspace_kinds}"
    no_owner = "research_request_id IS NULL AND processing_run_id IS NULL"
    detached = f"owner_deleted IS TRUE AND operation NOT IN ({workspace_kinds}) AND {no_owner}"
    live = (
        f"(operation IN ({processing_kinds}) "
        "AND processing_run_id IS NOT NULL AND research_request_id IS NULL) OR "
        f"(operation IN ({research_kinds}) "
        "AND research_request_id IS NOT NULL AND processing_run_id IS NULL) OR "
        f"(operation IN ({workspace_kinds}) AND {no_owner})"
    )
    for name in ("ck_provider_operations_operation", "ck_provider_operations_coherent_owner"):
        op.drop_constraint(op.f(name), "provider_operations", type_="check")
    op.create_check_constraint(
        op.f("ck_provider_operations_operation"),
        "provider_operations",
        f"operation IN ({allowed_kinds})",
    )
    op.create_check_constraint(
        op.f("ck_provider_operations_coherent_owner"),
        "provider_operations",
        f"({detached}) OR (owner_deleted IS FALSE AND ({live}))",
    )


def upgrade() -> None:
    _replace_checks(allow_notice=True)
    op.create_index(
        "uq_provider_sec_notice_run",
        "provider_operations",
        ["workspace_id", "processing_run_id"],
        unique=True,
        postgresql_where=sa.text("operation = 'SEC_NOTICE_REVIEW'"),
    )


def downgrade() -> None:
    """Refuse to discard accounting if any notice operations exist."""
    op.drop_index("uq_provider_sec_notice_run", table_name="provider_operations")
    _replace_checks(allow_notice=False)
