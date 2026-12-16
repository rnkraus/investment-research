"""Order existing research requests into workspace-scoped conversations.

Legacy requests stay standalone; no historical conversation is fabricated.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0027_conversations"
down_revision: str | Sequence[str] | None = "0026_purge_start"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _enum(name: str, *values: str) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, length=32)


def upgrade() -> None:
    op.create_table(
        "conversations",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column(
            "title_source",
            _enum("conversation_title_source", "DERIVED", "EDITED", "USER", "NEUTRAL"),
            nullable=False,
        ),
        sa.Column("status", _enum("conversation_status", "ACTIVE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "title ~ '[^[:space:]]' AND char_length(title) <= 120",
            name=op.f("ck_conversations_bounded_title"),
        ),
        sa.CheckConstraint(
            "title_source IN ('DERIVED', 'EDITED', 'USER', 'NEUTRAL')",
            name=op.f("ck_conversations_conversation_title_source"),
        ),
        sa.CheckConstraint(
            "status IN ('ACTIVE')", name=op.f("ck_conversations_conversation_status")
        ),
        sa.CheckConstraint(
            "last_activity_at >= created_at", name=op.f("ck_conversations_ordered_activity_time")
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_conversations_workspace_id_workspaces"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_conversations")),
        sa.UniqueConstraint("workspace_id", "id", name=op.f("uq_conversations_workspace_id_id")),
    )
    op.create_index(
        "ix_conversations_workspace_activity",
        "conversations",
        ["workspace_id", "last_activity_at", "id"],
    )
    op.create_table(
        "conversation_turns",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("conversation_id", sa.UUID(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column(
            "mode",
            _enum("conversation_turn_mode", "answer", "prompt_export", "sources_only"),
            nullable=False,
        ),
        sa.Column(
            "state",
            _enum("conversation_turn_state", "PENDING", "COMPLETED", "FAILED", "REMOVED"),
            nullable=False,
        ),
        sa.Column(
            "failure",
            _enum(
                "conversation_turn_failure",
                "PROVIDER_UNAVAILABLE",
                "CONTEXT_LIMIT",
                "SOURCE_CONFLICT",
                "INTERRUPTED",
                "INTERNAL_ERROR",
            ),
            nullable=True,
        ),
        sa.Column("research_request_id", sa.UUID(), nullable=True),
        sa.Column("submission_key", sa.UUID(), nullable=False),
        sa.Column("input_fingerprint", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("ordinal >= 0", name=op.f("ck_conversation_turns_non_negative_ordinal")),
        sa.CheckConstraint(
            "mode IN ('answer', 'prompt_export', 'sources_only')",
            name=op.f("ck_conversation_turns_conversation_turn_mode"),
        ),
        sa.CheckConstraint(
            "state IN ('PENDING', 'COMPLETED', 'FAILED', 'REMOVED')",
            name=op.f("ck_conversation_turns_conversation_turn_state"),
        ),
        sa.CheckConstraint(
            "failure IS NULL OR failure IN ('PROVIDER_UNAVAILABLE', 'CONTEXT_LIMIT', "
            "'SOURCE_CONFLICT', 'INTERRUPTED', 'INTERNAL_ERROR')",
            name=op.f("ck_conversation_turns_conversation_turn_failure"),
        ),
        sa.CheckConstraint(
            "input_fingerprint IS NULL OR input_fingerprint ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_conversation_turns_input_fingerprint_format"),
        ),
        sa.CheckConstraint(
            "(state = 'REMOVED' AND research_request_id IS NULL "
            "AND input_fingerprint IS NULL) OR "
            "(state <> 'REMOVED' AND research_request_id IS NOT NULL "
            "AND input_fingerprint IS NOT NULL)",
            name=op.f("ck_conversation_turns_removed_turn_is_content_free"),
        ),
        sa.CheckConstraint(
            "(state = 'PENDING' AND completed_at IS NULL AND failure IS NULL) OR "
            "(state = 'COMPLETED' AND completed_at IS NOT NULL AND failure IS NULL) OR "
            "(state = 'FAILED' AND completed_at IS NOT NULL AND failure IS NOT NULL) OR "
            "state = 'REMOVED'",
            name=op.f("ck_conversation_turns_consistent_turn_completion"),
        ),
        sa.CheckConstraint(
            "completed_at IS NULL OR completed_at >= created_at",
            name=op.f("ck_conversation_turns_ordered_turn_completion"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_conversation_turns_workspace_id_workspaces"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "conversation_id"],
            ["conversations.workspace_id", "conversations.id"],
            name=op.f("fk_conversation_turns_workspace_id_conversation_id_conv_860f"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "research_request_id"],
            ["research_requests.workspace_id", "research_requests.id"],
            name=op.f("fk_conversation_turns_workspace_id_research_request_id__57dc"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_conversation_turns")),
        sa.UniqueConstraint(
            "workspace_id", "id", name=op.f("uq_conversation_turns_workspace_id_id")
        ),
        sa.UniqueConstraint(
            "workspace_id",
            "conversation_id",
            "ordinal",
            name=op.f("uq_conversation_turns_workspace_id_conversation_id_ordinal"),
        ),
        sa.UniqueConstraint(
            "workspace_id",
            "submission_key",
            name=op.f("uq_conversation_turns_workspace_id_submission_key"),
        ),
        sa.UniqueConstraint(
            "workspace_id",
            "research_request_id",
            name=op.f("uq_conversation_turns_workspace_id_research_request_id"),
        ),
    )


def downgrade() -> None:
    connection = op.get_bind()
    connection.execute(sa.text("LOCK TABLE conversation_turns IN ACCESS EXCLUSIVE MODE"))
    connection.execute(sa.text("LOCK TABLE conversations IN ACCESS EXCLUSIVE MODE"))
    if connection.scalar(sa.text("SELECT 1 FROM conversations LIMIT 1")):
        raise RuntimeError("Cannot downgrade: conversations exist")
    op.drop_table("conversation_turns")
    op.drop_index("ix_conversations_workspace_activity", table_name="conversations")
    op.drop_table("conversations")
