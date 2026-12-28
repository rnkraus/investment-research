"""SQLAlchemy mappings for text read from PDF images. Answers must never import this module."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import Enum as SqlEnum
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from investment_research.infrastructure.database.base import Base
from investment_research.modules.processing.image_text_runs import (
    MAX_TRIES_IN_A_ROW,
    ImageTextPageState,
    ImageTextRun,
    ImageTextRunState,
)

# A gap is longer than the digit it replaces, so the stored text can exceed the OCR limit.
MAX_STORED_CHARACTERS = 200_000


def _state(kind: type[ImageTextRunState] | type[ImageTextPageState]) -> SqlEnum:
    return SqlEnum(kind, native_enum=False, create_constraint=False, length=16)


class ImageTextRunRow(Base):
    """The progress of reading one document version. It is removed with the version."""

    __tablename__ = "image_text_runs"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_image_text_run"),
        UniqueConstraint(
            "workspace_id", "document_version_id", "reader", "renderer", name="uq_image_text_reader"
        ),
        ForeignKeyConstraint(
            ["workspace_id", "document_version_id"],
            ["document_versions.workspace_id", "document_versions.id"],
            name="fk_image_text_run_version",
            ondelete="CASCADE",
        ),
        CheckConstraint("state IN ('PENDING', 'READING', 'COMPLETED', 'FAILED')", name="state"),
        CheckConstraint(f"tries BETWEEN 0 AND {MAX_TRIES_IN_A_ROW}", name="tries"),
        CheckConstraint(
            "(state IN ('PENDING', 'READING')) = (due_at IS NOT NULL) AND "
            "(due_at IS NULL) = (completed_at IS NOT NULL) AND "
            "(lease_id IS NULL OR due_at IS NOT NULL)",
            name="open_run",
        ),
        Index("ix_image_text_runs_due", "workspace_id", "due_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    document_version_id: Mapped[UUID]
    reader: Mapped[str] = mapped_column(String(100))
    renderer: Mapped[str] = mapped_column(String(100))
    state: Mapped[ImageTextRunState] = mapped_column(_state(ImageTextRunState))
    tries: Mapped[int]
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_id: Mapped[UUID | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def to_domain(self) -> ImageTextRun:
        return ImageTextRun.model_validate(
            {field: getattr(self, field) for field in ImageTextRun.model_fields}
        )

    def apply(self, run: ImageTextRun) -> None:
        """Take over the fields that a step may change."""
        for field in ("state", "tries", "due_at", "lease_id", "completed_at"):
            setattr(self, field, getattr(run, field))


class ImageTextPageRow(Base):
    """One page with unread images. Its text is a reading that can be wrong, not a source."""

    __tablename__ = "image_text_pages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "run_id"],
            ["image_text_runs.workspace_id", "image_text_runs.id"],
            name="fk_image_text_page_run",
            ondelete="CASCADE",
        ),
        CheckConstraint("page_number > 0", name="page_number"),
        CheckConstraint("state IN ('PENDING', 'READ', 'FAILED', 'SKIPPED')", name="state"),
        CheckConstraint(
            "(state = 'READ') = (text IS NOT NULL) AND (state = 'READ') = (reading IS NOT NULL)",
            name="read_page",
        ),
        CheckConstraint(f"char_length(text) <= {MAX_STORED_CHARACTERS}", name="text_length"),
    )

    workspace_id: Mapped[UUID] = mapped_column(primary_key=True)
    run_id: Mapped[UUID] = mapped_column(primary_key=True)
    page_number: Mapped[int] = mapped_column(primary_key=True)
    state: Mapped[ImageTextPageState] = mapped_column(_state(ImageTextPageState))
    # Parts of the displayed page that hold images without native text.
    regions: Mapped[list[dict[str, float]]] = mapped_column(JSONB)
    text: Mapped[str | None] = mapped_column(Text)
    # The checked lines with their boxes and the linked table values.
    reading: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    # No index. The search needs the frequency of each word and therefore looks at all pages.
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('english'::regconfig, COALESCE(text, ''::text))", persisted=True),
    )
