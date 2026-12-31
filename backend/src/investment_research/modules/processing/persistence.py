"""SQLAlchemy mappings and scoped repository for document processing."""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Self
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ColumnElement,
    Computed,
    DateTime,
    FetchedValue,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    and_,
    case,
    func,
    or_,
    select,
    text,
)
from sqlalchemy import Enum as SqlEnum
from sqlalchemy.dialects.postgresql import ARRAY, TSVECTOR
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, Session, mapped_column

from investment_research.infrastructure.database.base import Base
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.contracts import ProcessingStatusQuery
from investment_research.modules.processing.domain import (
    M0_DISABLED_DENSE_INDEX_CONFIG_VERSION,
    M0_DISABLED_EMBEDDING_CONFIG_VERSION,
    SEARCH_CONTEXT_LIMIT,
    Chunk,
    ChunkSet,
    ProcessingRelationshipError,
    ProcessingRun,
    ProcessingScopeError,
    ProcessingState,
    StructureBlock,
    StructureBlockType,
)
from investment_research.modules.processing.html_chunking import HTML_CHUNKER
from investment_research.modules.processing.image_evidence import IMAGE_EVIDENCE_CHUNKER
from investment_research.modules.processing.pdf_reread import RereadAllowance, reread_allowance
from investment_research.modules.processing.preview_layout import PREVIEW_CHUNKER


class ProcessingRunRow(Base):
    """Persisted processing intent and lifecycle state."""

    # Legacy migrations seed runs through this mapping before the optional
    # predecessor exists. Ordinary inserts and reads need no such column.
    __mapper_args__ = {"eager_defaults": False}  # noqa: RUF012 - SQLAlchemy mapper directive
    replaces_run_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), deferred=True, server_default=FetchedValue()
    )
    # Receipt of the vector cleanup. Only it writes and reads this column.
    vectors_removed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), deferred=True, server_default=FetchedValue()
    )

    __tablename__ = "processing_runs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_version_id", "replaces_run_id"],
            [
                "processing_runs.workspace_id",
                "processing_runs.document_version_id",
                "processing_runs.id",
            ],
            name="fk_processing_predecessor",
        ),
        Index(
            "uq_processing_pending_replacement",
            "workspace_id",
            "document_version_id",
            unique=True,
            postgresql_where=text(
                "replaces_run_id IS NOT NULL AND state NOT IN ('FAILED','SEARCHABLE')"
            ),
        ),
        UniqueConstraint("workspace_id", "id"),
        UniqueConstraint("workspace_id", "document_version_id", "id"),
        ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["workspace_id", "document_version_id"],
            ["document_versions.workspace_id", "document_versions.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "char_length(btrim(parser_version)) > 0 "
            "AND char_length(btrim(parser_config_version)) > 0 "
            "AND char_length(btrim(chunker_version)) > 0 "
            "AND char_length(btrim(chunking_config_version)) > 0 "
            "AND char_length(btrim(lexical_config_version)) > 0 "
            "AND char_length(btrim(embedding_config_version)) > 0 "
            "AND char_length(btrim(dense_index_config_version)) > 0",
            name="non_empty_configuration_versions",
        ),
        CheckConstraint(
            "(embedding_config_version = "
            f"'{M0_DISABLED_EMBEDDING_CONFIG_VERSION}' AND "
            "dense_index_config_version = "
            f"'{M0_DISABLED_DENSE_INDEX_CONFIG_VERSION}') OR "
            "(embedding_config_version <> "
            f"'{M0_DISABLED_EMBEDDING_CONFIG_VERSION}' AND "
            "dense_index_config_version <> "
            f"'{M0_DISABLED_DENSE_INDEX_CONFIG_VERSION}')",
            name="coherent_dense_index_configuration",
        ),
        CheckConstraint(
            "started_at IS NULL OR started_at >= created_at",
            name="ordered_start_time",
        ),
        CheckConstraint(
            "completed_at IS NULL OR (started_at IS NOT NULL AND completed_at >= started_at)",
            name="ordered_completion_time",
        ),
        CheckConstraint(
            "lease_expires_at IS NULL OR "
            "(started_at IS NOT NULL AND lease_expires_at > started_at)",
            name="ordered_lease_expiry",
        ),
        CheckConstraint("attempt_count >= 0", name="non_negative_attempt_count"),
        CheckConstraint(
            "(state = 'CAPTURED' AND started_at IS NULL AND completed_at IS NULL "
            "AND error_summary IS NULL AND attempt_count = 0 "
            "AND lease_id IS NULL AND lease_expires_at IS NULL) OR "
            "(state = 'PARSING' AND started_at IS NOT NULL AND completed_at IS NULL "
            "AND error_summary IS NULL AND attempt_count > 0 "
            "AND lease_id IS NOT NULL AND lease_expires_at IS NOT NULL) OR "
            "(state = 'LEXICAL_READY' AND started_at IS NOT NULL "
            "AND error_summary IS NULL AND attempt_count > 0 AND ((completed_at IS NOT NULL "
            "AND lease_id IS NULL AND lease_expires_at IS NULL) OR "
            "(completed_at IS NULL AND lease_id IS NOT NULL AND lease_expires_at IS NOT NULL "
            "AND embedding_config_version <> "
            f"'{M0_DISABLED_EMBEDDING_CONFIG_VERSION}' AND dense_index_config_version <> "
            f"'{M0_DISABLED_DENSE_INDEX_CONFIG_VERSION}'))) OR "
            "(state = 'INDEXING' AND started_at IS NOT NULL AND completed_at IS NULL "
            "AND error_summary IS NULL AND attempt_count > 0 "
            "AND lease_id IS NOT NULL AND lease_expires_at IS NOT NULL "
            "AND embedding_config_version <> "
            f"'{M0_DISABLED_EMBEDDING_CONFIG_VERSION}' AND dense_index_config_version <> "
            f"'{M0_DISABLED_DENSE_INDEX_CONFIG_VERSION}') OR "
            "(state = 'SEARCHABLE' AND started_at IS NOT NULL AND completed_at IS NOT NULL "
            "AND error_summary IS NULL AND attempt_count > 0 "
            "AND lease_id IS NULL AND lease_expires_at IS NULL "
            "AND embedding_config_version <> "
            f"'{M0_DISABLED_EMBEDDING_CONFIG_VERSION}' AND dense_index_config_version <> "
            f"'{M0_DISABLED_DENSE_INDEX_CONFIG_VERSION}') OR "
            "(state = 'FAILED' AND started_at IS NOT NULL AND completed_at IS NOT NULL "
            "AND char_length(btrim(error_summary)) > 0 AND attempt_count > 0 "
            "AND lease_id IS NULL AND lease_expires_at IS NULL)",
            name="consistent_state",
        ),
        CheckConstraint(
            "state IN ('CAPTURED', 'PARSING', 'LEXICAL_READY', 'INDEXING', 'SEARCHABLE', 'FAILED')",
            name="processing_state",
        ),
        CheckConstraint(
            "vectors_removed_at IS NULL OR state IN ('SEARCHABLE', 'FAILED')",
            name="finished_before_vector_removal",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    state: Mapped[ProcessingState] = mapped_column(
        SqlEnum(
            ProcessingState,
            name="processing_state",
            native_enum=False,
            create_constraint=False,
            validate_strings=True,
            values_callable=lambda enum_type: [member.value for member in enum_type],
            length=32,
        ),
        nullable=False,
    )
    parser_version: Mapped[str] = mapped_column(String(128), nullable=False)
    parser_config_version: Mapped[str] = mapped_column(String(128), nullable=False)
    chunker_version: Mapped[str] = mapped_column(String(128), nullable=False)
    chunking_config_version: Mapped[str] = mapped_column(String(128), nullable=False)
    lexical_config_version: Mapped[str] = mapped_column(String(128), nullable=False)
    embedding_config_version: Mapped[str] = mapped_column(String(128), nullable=False)
    dense_index_config_version: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    lease_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_summary: Mapped[str | None] = mapped_column(String(500))

    @classmethod
    def from_domain(cls, run: ProcessingRun) -> Self:
        """Translate a processing run snapshot into a pending database row."""

        return cls(
            id=run.id,
            workspace_id=run.workspace_id,
            document_version_id=run.document_version_id,
            state=run.state,
            parser_version=run.parser_version,
            parser_config_version=run.parser_config_version,
            chunker_version=run.chunker_version,
            chunking_config_version=run.chunking_config_version,
            lexical_config_version=run.lexical_config_version,
            embedding_config_version=run.embedding_config_version,
            dense_index_config_version=run.dense_index_config_version,
            created_at=run.created_at,
            attempt_count=run.attempt_count,
            lease_id=run.lease_id,
            lease_expires_at=run.lease_expires_at,
            started_at=run.started_at,
            completed_at=run.completed_at,
            error_summary=run.error_summary,
        )

    def apply_state(self, run: ProcessingRun) -> None:
        """Apply mutable lifecycle fields after immutable identity checks."""

        self.state = run.state
        self.attempt_count = run.attempt_count
        self.lease_id = run.lease_id
        self.lease_expires_at = run.lease_expires_at
        self.started_at = run.started_at
        self.completed_at = run.completed_at
        self.error_summary = run.error_summary

    def to_domain(self) -> ProcessingRun:
        """Translate a loaded row into a validated processing run snapshot."""

        return ProcessingRun(
            id=self.id,
            workspace_id=self.workspace_id,
            document_version_id=self.document_version_id,
            state=self.state,
            parser_version=self.parser_version,
            parser_config_version=self.parser_config_version,
            chunker_version=self.chunker_version,
            chunking_config_version=self.chunking_config_version,
            lexical_config_version=self.lexical_config_version,
            embedding_config_version=self.embedding_config_version,
            dense_index_config_version=self.dense_index_config_version,
            created_at=self.created_at,
            attempt_count=self.attempt_count,
            lease_id=self.lease_id,
            lease_expires_at=self.lease_expires_at,
            started_at=self.started_at,
            completed_at=self.completed_at,
            error_summary=self.error_summary,
        )


class StructureBlockRow(Base):
    """Persisted canonical parsed block anchored to source offsets."""

    __tablename__ = "structure_blocks"
    # Migration tests fill older schemas through this mapping. Without positions, an insert must
    # not name the column of revision 0049.
    __mapper_args__ = {"eager_defaults": False}  # noqa: RUF012 - SQLAlchemy mapper directive
    __table_args__ = (
        UniqueConstraint("id", "source_locator_kind", name="uq_structure_blocks_id_locator"),
        UniqueConstraint("workspace_id", "id"),
        UniqueConstraint("workspace_id", "document_version_id", "id"),
        UniqueConstraint("workspace_id", "processing_run_id", "document_version_id", "id"),
        UniqueConstraint("workspace_id", "processing_run_id", "ordinal"),
        ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["workspace_id", "document_version_id"],
            ["document_versions.workspace_id", "document_versions.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "document_version_id", "processing_run_id"],
            [
                "processing_runs.workspace_id",
                "processing_runs.document_version_id",
                "processing_runs.id",
            ],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "(source_locator_kind IN ('PDF_PAGE','PDF_IMAGE_REGION') AND page_number IS NOT NULL "
            "AND page_number > 0) OR "
            "(source_locator_kind IN ('TEXT_PASSAGE','HTML_BLOCK') AND page_number IS NULL)",
            name="valid_source_locator",
        ),
        CheckConstraint("ordinal >= 0", name="non_negative_ordinal"),
        CheckConstraint("text ~ '[^[:space:]]'", name="non_empty_text"),
        CheckConstraint(
            "start_character >= 0 AND end_character > start_character",
            name="ordered_source_offsets",
        ),
        CheckConstraint(
            "char_length(text) = end_character - start_character",
            name="matching_text_length",
        ),
        CheckConstraint(
            "block_type IN ('HEADING', 'PARAGRAPH', 'LIST_ITEM', 'TABLE')",
            name="structure_block_type",
        ),
        CheckConstraint(
            "value_edges IS NULL OR (source_locator_kind = 'PDF_PAGE' "
            "AND cardinality(value_edges) > 0)",
            name="valid_value_edges",
        ),
        CheckConstraint(
            "word_spans IS NULL OR (source_locator_kind = 'PDF_PAGE' "
            "AND cardinality(word_spans) > 0 AND array_ndims(word_spans) = 2 "
            "AND array_length(word_spans, 2) = 3)",
            name="valid_word_spans",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    processing_run_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    source_locator_kind: Mapped[SourceLocatorKind] = mapped_column(
        SqlEnum(
            SourceLocatorKind,
            native_enum=False,
            create_constraint=False,
            validate_strings=True,
            length=32,
        ),
        nullable=False,
    )
    page_number: Mapped[int | None] = mapped_column(Integer)
    block_type: Mapped[StructureBlockType] = mapped_column(
        SqlEnum(
            StructureBlockType,
            name="structure_block_type",
            native_enum=False,
            create_constraint=False,
            validate_strings=True,
            values_callable=lambda enum_type: [member.value for member in enum_type],
            length=32,
        ),
        nullable=False,
    )
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    start_character: Mapped[int] = mapped_column(Integer, nullable=False)
    end_character: Mapped[int] = mapped_column(Integer, nullable=False)
    # Printed position of every number, only from PDFium. Older blocks have none.
    value_edges: Mapped[tuple[int, ...] | None] = mapped_column(
        ARRAY(Integer, as_tuple=True), server_default=FetchedValue()
    )
    # Printed groups of words that can name table columns: position in the text, left, right.
    word_spans: Mapped[tuple[tuple[int, int, int], ...] | None] = mapped_column(
        ARRAY(Integer, as_tuple=True, dimensions=2), server_default=FetchedValue()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    @classmethod
    def from_domain(cls, block: StructureBlock) -> Self:
        """Translate an immutable structure block into a pending row."""

        return cls(**block.model_dump())


class ChunkSetRow(Base):
    """Persisted versioned chunking result and active-profile marker."""

    __tablename__ = "chunk_sets"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        UniqueConstraint("workspace_id", "processing_run_id", "document_version_id", "id"),
        ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["workspace_id", "document_version_id"],
            ["document_versions.workspace_id", "document_versions.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "document_version_id", "processing_run_id"],
            [
                "processing_runs.workspace_id",
                "processing_runs.document_version_id",
                "processing_runs.id",
            ],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "char_length(btrim(chunker_version)) > 0 "
            "AND char_length(btrim(chunking_config_version)) > 0 "
            "AND char_length(btrim(lexical_config_version)) > 0",
            name="non_empty_configuration_versions",
        ),
        Index(
            "ux_chunk_sets_active_profile",
            "workspace_id",
            "document_version_id",
            "lexical_config_version",
            unique=True,
            postgresql_where=text("is_active IS TRUE"),
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    processing_run_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    chunker_version: Mapped[str] = mapped_column(String(128), nullable=False)
    chunking_config_version: Mapped[str] = mapped_column(String(128), nullable=False)
    lexical_config_version: Mapped[str] = mapped_column(String(128), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    @classmethod
    def from_domain(cls, chunk_set: ChunkSet) -> Self:
        """Translate an immutable chunk set into a pending row."""

        return cls(**chunk_set.model_dump())


class ChunkRow(Base):
    """Persisted retrieval chunk with a generated English search vector."""

    __tablename__ = "chunks"
    # Migration tests fill older schemas through this mapping. Without added words, an insert
    # must not name the columns of revision 0045.
    __mapper_args__ = {"eager_defaults": False}  # noqa: RUF012 - SQLAlchemy mapper directive
    __table_args__ = (
        UniqueConstraint(
            "workspace_id",
            "processing_run_id",
            "document_version_id",
            "chunk_set_id",
            "id",
            name="uq_chunks_scoped_set_id",
        ),
        UniqueConstraint("workspace_id", "id"),
        UniqueConstraint("workspace_id", "chunk_set_id", "ordinal"),
        ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["workspace_id", "document_version_id"],
            ["document_versions.workspace_id", "document_versions.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "processing_run_id", "document_version_id", "chunk_set_id"],
            [
                "chunk_sets.workspace_id",
                "chunk_sets.processing_run_id",
                "chunk_sets.document_version_id",
                "chunk_sets.id",
            ],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "processing_run_id", "document_version_id", "structure_block_id"],
            [
                "structure_blocks.workspace_id",
                "structure_blocks.processing_run_id",
                "structure_blocks.document_version_id",
                "structure_blocks.id",
            ],
            ondelete="RESTRICT",
        ),
        CheckConstraint("ordinal >= 0", name="non_negative_ordinal"),
        CheckConstraint("text ~ '[^[:space:]]'", name="non_empty_text"),
        CheckConstraint("token_count > 0", name="positive_token_count"),
        CheckConstraint(
            f"char_length(search_context) BETWEEN 1 AND {SEARCH_CONTEXT_LIMIT}",
            name="search_context_length",
        ),
        Index("ix_chunks_search_vector", "search_vector", postgresql_using="gin"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    processing_run_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    chunk_set_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    structure_block_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('english'::regconfig, text)", persisted=True),
        nullable=False,
    )
    search_context: Mapped[str | None] = mapped_column(Text, server_default=FetchedValue())
    context_vector: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('english'::regconfig, COALESCE(search_context, ''::text))", persisted=True
        ),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    @classmethod
    def from_domain(cls, chunk: Chunk) -> Self:
        """Translate an immutable chunk into a row without writing its generated vectors."""

        return cls(**chunk.model_dump())

    def to_domain(self) -> Chunk:
        """Translate a loaded row into one immutable canonical chunk."""

        return Chunk(
            id=self.id,
            workspace_id=self.workspace_id,
            processing_run_id=self.processing_run_id,
            document_version_id=self.document_version_id,
            chunk_set_id=self.chunk_set_id,
            structure_block_id=self.structure_block_id,
            ordinal=self.ordinal,
            text=self.text,
            search_context=self.search_context,
            token_count=self.token_count,
            created_at=self.created_at,
        )


def latest_processing_run_order() -> tuple[
    ColumnElement[int], ColumnElement[datetime], ColumnElement[UUID]
]:
    """Choose the same latest run in catalog and batched status reads."""

    # Pending and failed replacements never displace the public status. Text read from images
    # is an addition to the document and never its status.
    shadow = or_(
        and_(
            ProcessingRunRow.replaces_run_id.is_not(None),
            ProcessingRunRow.state != ProcessingState.SEARCHABLE,
        ),
        ProcessingRunRow.chunker_version == IMAGE_EVIDENCE_CHUNKER,
    )
    return (
        case((shadow, 1), else_=0),
        ProcessingRunRow.created_at.desc(),
        ProcessingRunRow.id.desc(),
    )


class ChunkSourceRangeRow(Base):
    """One immutable whole-block member of a scoped retrieval chunk."""

    __tablename__ = "chunk_source_ranges"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "chunk_set_id", "structure_block_id", name="uq_range_set_block"
        ),
        ForeignKeyConstraint(
            [
                "workspace_id",
                "processing_run_id",
                "document_version_id",
                "chunk_set_id",
                "chunk_id",
            ],
            [
                "chunks.workspace_id",
                "chunks.processing_run_id",
                "chunks.document_version_id",
                "chunks.chunk_set_id",
                "chunks.id",
            ],
            name="fk_range_chunk",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "processing_run_id", "document_version_id", "structure_block_id"],
            [
                "structure_blocks.workspace_id",
                "structure_blocks.processing_run_id",
                "structure_blocks.document_version_id",
                "structure_blocks.id",
            ],
            name="fk_range_block",
            ondelete="RESTRICT",
        ),
        CheckConstraint("ordinal BETWEEN 0 AND 63", name="member"),
        CheckConstraint(
            "chunk_start >= 0 AND chunk_end > chunk_start AND chunk_end <= 4000", name="bounds"
        ),
    )
    workspace_id: Mapped[UUID] = mapped_column(primary_key=True)
    chunk_id: Mapped[UUID] = mapped_column(primary_key=True)
    ordinal: Mapped[int] = mapped_column(primary_key=True)
    processing_run_id: Mapped[UUID]
    document_version_id: Mapped[UUID]
    chunk_set_id: Mapped[UUID]
    structure_block_id: Mapped[UUID]
    chunk_start: Mapped[int]
    chunk_end: Mapped[int]


class SqlAlchemyProcessingRepository:
    """Processing repository bound to one caller-owned SQLAlchemy session."""

    def __init__(
        self, session: Session, *, lock_current: Callable[[ProcessingRun], bool] | None = None
    ) -> None:
        self._lock_current = lock_current
        self._session = session

    def add_run(self, context: WorkspaceContext, run: ProcessingRun) -> None:
        """Stage one processing intent inside the active workspace."""

        self._require_scope(context, run.workspace_id)
        self._session.add(ProcessingRunRow.from_domain(run))

    def get_run_by_id(
        self,
        context: WorkspaceContext,
        processing_run_id: UUID,
    ) -> ProcessingRun | None:
        """Return a processing run from the trusted workspace only."""

        row = self._session.scalar(
            select(ProcessingRunRow).where(
                ProcessingRunRow.workspace_id == context.workspace_id,
                ProcessingRunRow.id == processing_run_id,
            )
        )
        return None if row is None else row.to_domain()

    def list_latest_runs_for_versions(
        self,
        context: WorkspaceContext,
        query: ProcessingStatusQuery,
    ) -> tuple[ProcessingRun, ...]:
        """Rank scoped runs once and return the latest snapshot for each requested version."""

        if not query.document_version_ids:
            return ()
        ranked_runs = (
            select(
                ProcessingRunRow.id,
                ProcessingRunRow.workspace_id,
                func.row_number()
                .over(
                    partition_by=ProcessingRunRow.document_version_id,
                    order_by=latest_processing_run_order(),
                )
                .label("position"),
            )
            .where(
                ProcessingRunRow.workspace_id == context.workspace_id,
                ProcessingRunRow.document_version_id.in_(query.document_version_ids),
            )
            .subquery("ranked_processing_runs")
        )
        statement = (
            select(ProcessingRunRow)
            .join(
                ranked_runs,
                and_(
                    ProcessingRunRow.workspace_id == ranked_runs.c.workspace_id,
                    ProcessingRunRow.id == ranked_runs.c.id,
                ),
            )
            .where(
                ProcessingRunRow.workspace_id == context.workspace_id,
                ranked_runs.c.position == 1,
            )
            .order_by(ProcessingRunRow.document_version_id)
        )
        return tuple(row.to_domain() for row in self._session.scalars(statement))

    def get_run_by_id_for_update(
        self,
        context: WorkspaceContext,
        processing_run_id: UUID,
    ) -> ProcessingRun | None:
        """Lock one scoped run until the caller's transaction completes."""

        row = self._session.scalar(
            select(ProcessingRunRow)
            .where(
                ProcessingRunRow.workspace_id == context.workspace_id,
                ProcessingRunRow.id == processing_run_id,
            )
            .with_for_update()
        )
        return None if row is None else row.to_domain()

    def update_run(self, context: WorkspaceContext, run: ProcessingRun) -> bool:
        """Update lifecycle fields without changing immutable run identity or configuration."""

        self._require_scope(context, run.workspace_id)
        row = self._session.scalar(
            select(ProcessingRunRow).where(
                ProcessingRunRow.workspace_id == context.workspace_id,
                ProcessingRunRow.id == run.id,
            )
        )
        if row is None:
            return False
        if (
            row.document_version_id != run.document_version_id
            or row.parser_version != run.parser_version
            or row.parser_config_version != run.parser_config_version
            or row.chunker_version != run.chunker_version
            or row.chunking_config_version != run.chunking_config_version
            or row.lexical_config_version != run.lexical_config_version
            or row.embedding_config_version != run.embedding_config_version
            or row.dense_index_config_version != run.dense_index_config_version
        ):
            raise ProcessingRelationshipError("processing run identity or configuration changed")

        if (
            run.state == ProcessingState.SEARCHABLE
            and row.replaces_run_id is not None
            and row.state != ProcessingState.SEARCHABLE
        ):
            self._promote(row, run)
        row.apply_state(run)
        return True

    def _promote(self, row: ProcessingRunRow, run: ProcessingRun) -> None:
        """Switch only after indexing has verified visibility under the same lease."""
        db = self._session
        if self._lock_current is None or not self._lock_current(run):
            raise ProcessingRelationshipError("Replacement source is not current")
        sets = (
            select(ChunkSetRow)
            .where(
                ChunkSetRow.workspace_id == run.workspace_id,
                ChunkSetRow.document_version_id == run.document_version_id,
                ChunkSetRow.lexical_config_version == run.lexical_config_version,
            )
            .with_for_update()
        )
        old = db.scalars(sets.where(ChunkSetRow.is_active.is_(True))).one_or_none()
        new = db.scalars(sets.where(ChunkSetRow.processing_run_id == run.id)).one_or_none()
        if (
            row.state != ProcessingState.INDEXING
            or row.lease_expires_at is None
            or run.completed_at is None
            or row.lease_expires_at <= run.completed_at
            or row.lease_expires_at <= datetime.now(UTC)
            or old is None
            or old.processing_run_id != row.replaces_run_id
            or new is None
            or new.is_active
            or new.chunker_version != run.chunker_version
            or new.chunking_config_version != run.chunking_config_version
        ):
            raise ProcessingRelationshipError("Replacement no longer eligible")
        old.is_active = False
        db.flush()
        new.is_active = True

    def list_active_chunks(
        self,
        context: WorkspaceContext,
        processing_run_id: UUID,
    ) -> Sequence[Chunk]:
        """Return active canonical chunks for one scoped run in stable order."""

        return self._chunks(context, processing_run_id, indexing=False)

    def list_indexing_chunks(
        self, context: WorkspaceContext, processing_run_id: UUID
    ) -> Sequence[Chunk]:
        return self._chunks(context, processing_run_id, indexing=True)

    def get_reread_allowance(
        self, context: WorkspaceContext, processing_run_id: UUID
    ) -> RereadAllowance | None:
        """Recompute the confirmed limits from the immutable text of the replaced run."""
        r, b, c = ProcessingRunRow, StructureBlockRow, ChunkRow
        replaced = self._session.scalar(
            select(r.replaces_run_id).where(
                r.workspace_id == context.workspace_id,
                r.id == processing_run_id,
                # These replacements have their own rules.
                r.chunker_version.not_in((HTML_CHUNKER, PREVIEW_CHUNKER)),
            )
        )
        if replaced is None:
            return None
        stored = self._session.scalar(
            select(func.sum(func.octet_length(b.text))).where(
                b.workspace_id == context.workspace_id, b.processing_run_id == replaced
            )
        )
        chunks = self._session.scalar(
            select(func.count(c.id)).where(
                c.workspace_id == context.workspace_id, c.processing_run_id == replaced
            )
        )
        return reread_allowance(stored or 0, chunks or 0)

    def _chunks(
        self, context: WorkspaceContext, processing_run_id: UUID, *, indexing: bool
    ) -> Sequence[Chunk]:
        eligible: ColumnElement[bool] = ChunkSetRow.is_active.is_(True)
        if indexing:
            eligible = or_(
                eligible,
                and_(
                    ProcessingRunRow.replaces_run_id.is_not(None),
                    ProcessingRunRow.state == ProcessingState.INDEXING,
                ),
            )
        rows = self._session.scalars(
            select(ChunkRow)
            .join(
                ChunkSetRow,
                and_(
                    ChunkSetRow.workspace_id == ChunkRow.workspace_id,
                    ChunkSetRow.processing_run_id == ChunkRow.processing_run_id,
                    ChunkSetRow.document_version_id == ChunkRow.document_version_id,
                    ChunkSetRow.id == ChunkRow.chunk_set_id,
                ),
            )
            .join(
                ProcessingRunRow,
                and_(
                    ProcessingRunRow.workspace_id == ChunkRow.workspace_id,
                    ProcessingRunRow.id == ChunkRow.processing_run_id,
                    ProcessingRunRow.document_version_id == ChunkRow.document_version_id,
                ),
            )
            .where(
                ChunkRow.workspace_id == context.workspace_id,
                ChunkRow.processing_run_id == processing_run_id,
                eligible,
                ChunkSetRow.lexical_config_version == ProcessingRunRow.lexical_config_version,
            )
            .order_by(ChunkRow.ordinal, ChunkRow.id)
        ).all()
        return tuple(row.to_domain() for row in rows)

    def add_lexical_output(
        self,
        context: WorkspaceContext,
        blocks: Sequence[StructureBlock],
        chunk_set: ChunkSet,
        chunks: Sequence[Chunk],
    ) -> None:
        """Stage parsed blocks and chunks only when every relationship is consistent."""

        if not blocks or not chunks:
            raise ProcessingRelationshipError("lexical output requires blocks and chunks")

        workspace_ids = {
            chunk_set.workspace_id,
            *(block.workspace_id for block in blocks),
            *(chunk.workspace_id for chunk in chunks),
        }
        if workspace_ids != {context.workspace_id}:
            raise ProcessingScopeError("processing output is outside the active workspace")

        block_ids = {block.id for block in blocks}
        if len(block_ids) != len(blocks):
            raise ProcessingRelationshipError("structure block identifiers must be unique")
        if any(
            block.processing_run_id != chunk_set.processing_run_id
            or block.document_version_id != chunk_set.document_version_id
            for block in blocks
        ):
            raise ProcessingRelationshipError("structure blocks do not match the chunk set source")
        if any(
            chunk.processing_run_id != chunk_set.processing_run_id
            or chunk.document_version_id != chunk_set.document_version_id
            or chunk.chunk_set_id != chunk_set.id
            or chunk.structure_block_id not in block_ids
            for chunk in chunks
        ):
            raise ProcessingRelationshipError("chunks do not match the chunk set and source blocks")

        self._session.add_all(
            [
                *(StructureBlockRow.from_domain(block) for block in blocks),
                ChunkSetRow.from_domain(chunk_set),
            ]
        )
        self._session.flush()
        self._session.add_all([ChunkRow.from_domain(chunk) for chunk in chunks])

    @staticmethod
    def _require_scope(context: WorkspaceContext, workspace_id: UUID) -> None:
        """Reject a cross-workspace write before accessing persistence state."""

        if workspace_id != context.workspace_id:
            raise ProcessingScopeError("processing write is outside the active workspace")


class PdfBatchMemberRow(Base):
    """Processing-owned membership, removed together with the underlying run."""

    __tablename__ = "pdf_batch_members"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_version_id", "processing_run_id"],
            [
                "processing_runs.workspace_id",
                "processing_runs.document_version_id",
                "processing_runs.id",
            ],
            name="fk_pdf_batch_run",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "workspace_id", "request_id", "document_version_id", name="uq_pdf_batch_version"
        ),
        CheckConstraint("position >= 0 AND position < 20", name="position"),
    )
    workspace_id: Mapped[UUID] = mapped_column(primary_key=True)
    request_id: Mapped[UUID] = mapped_column(primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    document_version_id: Mapped[UUID]
    processing_run_id: Mapped[UUID] = mapped_column(unique=True)
    selection_digest: Mapped[str] = mapped_column(String(64))
