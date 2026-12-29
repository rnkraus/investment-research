"""SQLAlchemy mapping that binds a citable reading to the page image it was read from."""

from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ColumnExpressionArgument,
    ForeignKeyConstraint,
    Index,
    Select,
    String,
    and_,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, aliased, mapped_column

from investment_research.infrastructure.database.base import Base

from .domain import ProcessingState
from .page_view import MAX_PAGE_IMAGE_BYTES, PAGE_VIEW_PIXELS
from .pdf_table_units import PDF_TABLE_UNIT_HEADER_LIMIT
from .persistence import ChunkSetRow, ProcessingRunRow


class ImageEvidenceRow(Base):
    """The source of one block that was read from an image.

    Reader and renderer are recorded in the processing run of the block. The storage key follows
    from the run and the page.
    """

    __tablename__ = "image_evidence"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "structure_block_id"],
            ["structure_blocks.workspace_id", "structure_blocks.id"],
            name="fk_image_evidence_block",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "image_text_run_id", "page_number"],
            [
                "image_text_pages.workspace_id",
                "image_text_pages.run_id",
                "image_text_pages.page_number",
            ],
            name="fk_image_evidence_page",
            ondelete="CASCADE",
        ),
        CheckConstraint("image_sha256 ~ '^[a-f0-9]{64}$'", name="image_sha256"),
        CheckConstraint(
            f"image_bytes BETWEEN 1 AND {MAX_PAGE_IMAGE_BYTES} "
            f"AND image_width BETWEEN 1 AND {PAGE_VIEW_PIXELS} "
            f"AND image_height BETWEEN 1 AND {PAGE_VIEW_PIXELS}",
            name="image_size",
        ),
        CheckConstraint(
            "jsonb_typeof(marks) = 'array' AND jsonb_array_length(marks) > 0", name="marks"
        ),
        Index("ix_image_evidence_page", "workspace_id", "image_text_run_id", "page_number"),
    )

    workspace_id: Mapped[UUID] = mapped_column(primary_key=True)
    structure_block_id: Mapped[UUID] = mapped_column(primary_key=True)
    image_text_run_id: Mapped[UUID]
    page_number: Mapped[int]
    # The characters of each value in the block, with its place on the page.
    marks: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    unit_header: Mapped[str | None] = mapped_column(String(PDF_TABLE_UNIT_HEADER_LIMIT))
    image_sha256: Mapped[str] = mapped_column(String(64))
    image_bytes: Mapped[int]
    image_width: Mapped[int]
    image_height: Mapped[int]


def text_layer_run(
    workspace_id: ColumnExpressionArgument[UUID] | UUID,
    document_version_id: ColumnExpressionArgument[UUID] | UUID,
    *,
    lexical_config_version: str,
    embedding_config_version: str,
    dense_index_config_version: str,
) -> Select[tuple[UUID]]:
    """Select the active run of the text layer that a search uses.

    A reading of an image is only an addition. Without this run, it cannot be evidence.
    """
    run, active = aliased(ProcessingRunRow), aliased(ChunkSetRow)
    return (
        select(run.id)
        .join(
            active,
            and_(
                active.workspace_id == run.workspace_id,
                active.document_version_id == run.document_version_id,
                active.processing_run_id == run.id,
            ),
        )
        .where(
            run.workspace_id == workspace_id,
            run.document_version_id == document_version_id,
            run.state == ProcessingState.SEARCHABLE,
            run.lexical_config_version == lexical_config_version,
            run.embedding_config_version == embedding_config_version,
            run.dense_index_config_version == dense_index_config_version,
            active.is_active.is_(True),
            active.lexical_config_version == lexical_config_version,
        )
    )
