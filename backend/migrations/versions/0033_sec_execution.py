"""Separate SEC filing continuations from bounded broker redelivery."""

import sqlalchemy as sa
from alembic import op

revision = "0033_sec_execution"
down_revision = "0032_sec_outbox"
branch_labels = None
depends_on = None


def _limit(expression: str) -> None:
    name = op.f("ck_outbox_events_bounded_generation")
    op.drop_constraint(name, "outbox_events", type_="check")
    op.create_check_constraint(name, "outbox_events", expression)


def upgrade() -> None:
    op.add_column(
        "sec_import_filings",
        sa.Column("delivery_start", sa.Integer(), server_default="1", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_sec_import_filings_delivery_start"),
        "sec_import_filings",
        "delivery_start BETWEEN 1 AND generation",
    )
    _limit("generation BETWEEN 0 AND 2 OR (kind = 'SEC_FILING' AND generation BETWEEN 3 AND 1199)")


def downgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM sec_import_filings WHERE delivery_start <> 1
                       OR lease_token IS NOT NULL)
               OR EXISTS (SELECT 1 FROM outbox_events WHERE generation > 2) THEN
                RAISE EXCEPTION 'Cannot discard SEC execution state';
            END IF;
        END $$;
    """)
    _limit("generation BETWEEN 0 AND 2")
    op.drop_column("sec_import_filings", "delivery_start")
