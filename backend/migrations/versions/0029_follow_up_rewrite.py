"""Track optional follow-up rewriting in the workspace provider cost ledger."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0029_follow_up_rewrite"
down_revision: str | Sequence[str] | None = "0028_follow_up"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _replace_checks(*, allow_rewrite: bool) -> None:
    research_kinds = (
        "'QUERY_EMBEDDING', 'ANSWER_GENERATION', 'STATEMENT_SUPPORT', 'RERANKING', 'QUERY_PLANNING'"
    )
    workspace_kinds = "'ARCHIVE_QUERY_EMBEDDING'"
    if allow_rewrite:
        workspace_kinds += ", 'FOLLOW_UP_REWRITE'"
    allowed_kinds = f"'DOCUMENT_EMBEDDING', {research_kinds}, {workspace_kinds}"
    no_owner = "research_request_id IS NULL AND processing_run_id IS NULL"
    detached = f"owner_deleted IS TRUE AND operation NOT IN ({workspace_kinds}) AND {no_owner}"
    live = (
        "(operation = 'DOCUMENT_EMBEDDING' "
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
    _replace_checks(allow_rewrite=True)
    op.create_index(
        "uq_provider_follow_up_submission",
        "provider_operations",
        ["workspace_id", "correlation_id"],
        unique=True,
        postgresql_where=sa.text("operation = 'FOLLOW_UP_REWRITE'"),
    )


def downgrade() -> None:
    """Old checks reject existing rewrite operations and preserve their accounting."""

    op.drop_index("uq_provider_follow_up_submission", table_name="provider_operations")
    _replace_checks(allow_rewrite=False)
