"""Bind SEC filing delivery to the confirmed workspace filing."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0032_sec_outbox"
down_revision = "0031_sec_imports"
branch_labels = None
depends_on = None

TABLE = "outbox_events"


def _checks(kinds: str, targets: str) -> None:
    for name, expression in (("supported_kind", kinds), ("scoped_target_binding", targets)):
        constraint = op.f(f"ck_outbox_events_{name}")
        op.drop_constraint(constraint, TABLE, type_="check")
        op.create_check_constraint(constraint, TABLE, expression)


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("sec_filing_id", postgresql.UUID(as_uuid=True)))
    op.create_foreign_key(
        "fk_outbox_sec_filing",
        TABLE,
        "sec_import_filings",
        ["workspace_id", "sec_filing_id"],
        ["workspace_id", "id"],
        ondelete="RESTRICT",
    )
    _checks(
        "kind IN ('PROCESS_DOCUMENT', 'PURGE_DOCUMENT', 'SEC_FILING')",
        "(kind = 'PROCESS_DOCUMENT' AND sec_filing_id IS NULL AND purge_document_id IS "
        "NULL AND ((state = 'CANCELLED' AND processing_run_id IS NULL) OR "
        "(processing_run_id IS NOT NULL AND processing_run_id = target_id))) OR (kind = "
        "'PURGE_DOCUMENT' AND sec_filing_id IS NULL AND processing_run_id IS NULL AND "
        "purge_document_id IS NOT NULL AND purge_document_id = target_id) OR (kind = "
        "'SEC_FILING' AND processing_run_id IS NULL AND purge_document_id IS NULL AND "
        "((state = 'CANCELLED' AND sec_filing_id IS NULL) OR (sec_filing_id IS NOT NULL "
        "AND sec_filing_id = target_id)))",
    )


def downgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM outbox_events WHERE kind = 'SEC_FILING') THEN
                RAISE EXCEPTION 'Cannot discard SEC filing delivery history';
            END IF;
        END $$;
    """)
    _checks(
        "kind IN ('PROCESS_DOCUMENT', 'PURGE_DOCUMENT')",
        "(kind = 'PROCESS_DOCUMENT' AND purge_document_id IS NULL AND "
        "((state = 'CANCELLED' AND processing_run_id IS NULL) OR "
        "(processing_run_id IS NOT NULL AND processing_run_id = target_id))) OR "
        "(kind = 'PURGE_DOCUMENT' AND processing_run_id IS NULL AND "
        "purge_document_id IS NOT NULL AND purge_document_id = target_id)",
    )
    op.drop_constraint("fk_outbox_sec_filing", TABLE, type_="foreignkey")
    op.drop_column(TABLE, "sec_filing_id")
