"""Track wording inherited from the preceding turn without copying its text."""

import sqlalchemy as sa
from alembic import op

revision = "0028_follow_up"
down_revision = "0027_conversations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "conversation_turns",
        sa.Column("inherits_question", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_check_constraint(
        op.f("ck_conversation_turns_valid_question_origin"),
        "conversation_turns",
        "NOT inherits_question OR (ordinal > 0 AND research_request_id IS NOT NULL)",
    )


def downgrade() -> None:
    connection = op.get_bind()
    connection.execute(sa.text("LOCK TABLE conversation_turns IN ACCESS EXCLUSIVE MODE"))
    if connection.scalar(
        sa.text("SELECT 1 FROM conversation_turns WHERE inherits_question LIMIT 1")
    ):
        raise RuntimeError("Cannot downgrade: follow-up dependencies exist")
    op.drop_constraint(op.f("ck_conversation_turns_valid_question_origin"), "conversation_turns")
    op.drop_column("conversation_turns", "inherits_question")
