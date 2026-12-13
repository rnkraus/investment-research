"""Bind new purge intents to scoped deletion receipts without replaying older requests."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0024_purge_outbox"
down_revision: str | Sequence[str] | None = "0023_source_username"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "outbox_events"


def _drop_checks() -> None:
    for name in ("supported_kind", "scoped_target_binding"):
        op.drop_constraint(op.f(f"ck_outbox_events_{name}"), TABLE, type_="check")


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("purge_document_id", postgresql.UUID(as_uuid=True)))
    op.create_foreign_key(
        "fk_outbox_purge_receipt",
        TABLE,
        "document_deletions",
        ["workspace_id", "purge_document_id"],
        ["workspace_id", "document_id"],
        ondelete="RESTRICT",
    )
    _drop_checks()
    op.create_check_constraint(
        op.f("ck_outbox_events_supported_kind"),
        TABLE,
        "kind IN ('PROCESS_DOCUMENT', 'PURGE_DOCUMENT')",
    )
    op.create_check_constraint(
        op.f("ck_outbox_events_scoped_target_binding"),
        TABLE,
        "(kind = 'PROCESS_DOCUMENT' AND purge_document_id IS NULL AND "
        "((state = 'CANCELLED' AND processing_run_id IS NULL) OR "
        "(processing_run_id IS NOT NULL AND processing_run_id = target_id))) OR "
        "(kind = 'PURGE_DOCUMENT' AND processing_run_id IS NULL AND "
        "purge_document_id IS NOT NULL AND purge_document_id = target_id)",
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM outbox_events WHERE kind = 'PURGE_DOCUMENT') THEN
                RAISE EXCEPTION 'cannot discard durable deletion delivery history';
            END IF;
        END $$;
        """
    )
    _drop_checks()
    op.drop_constraint("fk_outbox_purge_receipt", TABLE, type_="foreignkey")
    op.drop_column(TABLE, "purge_document_id")
    op.create_check_constraint(
        op.f("ck_outbox_events_supported_kind"), TABLE, "kind = 'PROCESS_DOCUMENT'"
    )
    op.create_check_constraint(
        op.f("ck_outbox_events_scoped_target_binding"),
        TABLE,
        "(state = 'CANCELLED' AND processing_run_id IS NULL) OR "
        "(processing_run_id IS NOT NULL AND processing_run_id = target_id)",
    )
