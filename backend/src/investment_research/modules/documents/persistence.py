"""SQLAlchemy mappings and scoped repository for archive documents."""

from datetime import UTC, datetime
from typing import Self
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ColumnElement,
    DateTime,
    FetchedValue,
    ForeignKeyConstraint,
    Index,
    Integer,
    Select,
    String,
    UniqueConstraint,
    and_,
    case,
    func,
    literal,
    or_,
    select,
)
from sqlalchemy import Enum as SqlEnum
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, Session, mapped_column

from investment_research.infrastructure.database.base import Base
from investment_research.modules.documents.deletion_contracts import (
    PURGE_MAX_AUTOMATIC_ATTEMPTS,
    DocumentDeletionReceipt,
    DocumentDeletionState,
)
from investment_research.modules.documents.domain import (
    Document,
    DocumentLifecycleState,
    DocumentRelationshipError,
    DocumentScopeError,
    DocumentVersion,
    OriginalArtifact,
    OriginalMediaType,
    SourceAttributionScope,
)
from investment_research.modules.documents.publication import PublicationDateBounds
from investment_research.modules.identity.domain import WorkspaceContext


class DocumentRow(Base):
    """Persisted logical archive item and current-version pointer."""

    __tablename__ = "documents"
    # Migration tests fill older schemas through this mapping. Without a display name, an insert
    # or read must not name the column of revision 0048.
    __mapper_args__ = {"eager_defaults": False}  # noqa: RUF012 - SQLAlchemy mapper directive
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["workspace_id", "id", "current_version_id"],
            [
                "document_versions.workspace_id",
                "document_versions.document_id",
                "document_versions.id",
            ],
            name="fk_documents_current_version",
            ondelete="NO ACTION",
            use_alter=True,
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint(
            "document_type ~ '^[a-z][a-z0-9]*(_[a-z0-9]+)*$'",
            name="valid_document_type",
        ),
        CheckConstraint(
            "lifecycle_state IN ('ACTIVE', 'PURGE_PENDING')", name="document_lifecycle_state"
        ),
        CheckConstraint(
            "char_length(display_name) > 0 AND display_name = btrim(display_name)",
            name="valid_display_name",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    document_type: Mapped[str] = mapped_column(String(64), nullable=False)
    lifecycle_state: Mapped[DocumentLifecycleState] = mapped_column(
        SqlEnum(
            DocumentLifecycleState,
            name="document_lifecycle_state",
            native_enum=False,
            create_constraint=False,
            validate_strings=True,
            values_callable=lambda enum_type: [member.value for member in enum_type],
            length=32,
        ),
        nullable=False,
    )
    current_version_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    # Shown instead of the captured title, which stays the reference for models and rules.
    display_name: Mapped[str | None] = mapped_column(
        String(300), deferred=True, server_default=FetchedValue()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    @classmethod
    def from_domain(cls, document: Document) -> Self:
        """Translate an immutable document into a pending database row."""

        return cls(
            id=document.id,
            workspace_id=document.workspace_id,
            document_type=document.document_type,
            lifecycle_state=document.lifecycle_state,
            current_version_id=document.current_version_id,
            created_at=document.created_at,
        )

    def to_domain(self) -> Document:
        """Translate a loaded database row into an immutable document."""

        return Document(
            id=self.id,
            workspace_id=self.workspace_id,
            document_type=self.document_type,
            lifecycle_state=self.lifecycle_state,
            current_version_id=self.current_version_id,
            created_at=self.created_at,
        )


class DocumentCompanyRow(Base):
    """A manually reviewed company association owned by one logical document."""

    __tablename__ = "document_companies"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "company_id"],
            ["companies.workspace_id", "companies.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("method = 'MANUAL'", name="manual_method"),
        CheckConstraint("review_status = 'REVIEWED'", name="reviewed_status"),
    )

    workspace_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    document_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    company_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    method: Mapped[str] = mapped_column(String(16), server_default="MANUAL", nullable=False)
    review_status: Mapped[str] = mapped_column(
        String(16), server_default="REVIEWED", nullable=False
    )
    reviewed_by: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    reviewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


def document_has_company(
    company_id: UUID | ColumnElement[UUID] | tuple[UUID, ...],
) -> ColumnElement[bool]:
    """Match a canonical reviewed link against the outer document's trusted scope."""

    return (
        select(DocumentCompanyRow.company_id)
        .where(
            DocumentCompanyRow.workspace_id == DocumentRow.workspace_id,
            DocumentCompanyRow.document_id == DocumentRow.id,
            DocumentCompanyRow.company_id.in_(company_id)
            if isinstance(company_id, tuple)
            else DocumentCompanyRow.company_id == company_id,
        )
        .correlate_except(DocumentCompanyRow)
        .exists()
    )


class DocumentCompanyRevisionRow(Base):
    """Preserve the edit revision when a document's last company link is removed."""

    __tablename__ = "document_company_revisions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("revision > 0", name="positive_revision"),
    )

    workspace_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    document_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    revision: Mapped[int] = mapped_column(BigInteger, nullable=False)


class DocumentDeletionRow(Base):
    """Durable content-free deletion intent that survives removal of the document."""

    __tablename__ = "document_deletions"
    __table_args__ = (
        ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="RESTRICT"),
        CheckConstraint("state IN ('PENDING', 'COMPLETED')", name="deletion_state"),
        CheckConstraint(
            "(state = 'PENDING' AND completed_at IS NULL) OR "
            "(state = 'COMPLETED' AND completed_at IS NOT NULL AND completed_at >= requested_at)",
            name="deletion_completion",
        ),
        Index(None, "state", "requested_at"),
    )

    # Deliberately no document FK: this receipt outlives its physically purged target.
    workspace_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    document_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    state: Mapped[DocumentDeletionState] = mapped_column(
        SqlEnum(
            DocumentDeletionState,
            native_enum=False,
            create_constraint=False,
            validate_strings=True,
            length=16,
            values_callable=lambda enum_type: [member.value for member in enum_type],
        ),
        nullable=False,
    )
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def to_contract(self) -> DocumentDeletionReceipt:
        """Return the content-free receipt without ORM identity or persistence details."""

        return DocumentDeletionReceipt(
            workspace_id=self.workspace_id,
            document_id=self.document_id,
            state=self.state,
            requested_at=self.requested_at,
            completed_at=self.completed_at,
        )


class DocumentPurgeAttemptsRow(Base):
    """Count external cleanup starts across deliveries, independent of publication attempts."""

    __tablename__ = "document_purge_attempts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["document_deletions.workspace_id", "document_deletions.document_id"],
            name="fk_purge_attempts_receipt",
            ondelete="RESTRICT",
        ),
        CheckConstraint("attempt_count >= 0", name="nonnegative_count"),
        CheckConstraint(
            f"NOT manual_retry_pending OR attempt_count >= {PURGE_MAX_AUTOMATIC_ATTEMPTS}",
            name="manual_after_exhaustion",
        ),
    )

    workspace_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    document_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    attempt_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    manual_retry_pending: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def reserve(self) -> bool:
        """Consume one automatic slot or a single confirmed retry under the row lock."""

        if self.attempt_count >= PURGE_MAX_AUTOMATIC_ATTEMPTS and not self.manual_retry_pending:
            return False
        self.manual_retry_pending = False
        self.attempt_count += 1
        self.last_started_at = datetime.now(UTC)
        return True


class DocumentVersionRow(Base):
    """Persisted immutable content version and publication metadata."""

    __tablename__ = "document_versions"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        UniqueConstraint("workspace_id", "document_id", "id"),
        UniqueConstraint("workspace_id", "document_id", "version_number"),
        ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("version_number > 0", name="positive_version_number"),
        CheckConstraint("char_length(btrim(title)) > 0", name="non_empty_title"),
        CheckConstraint(
            "language ~ '^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$'",
            name="valid_language",
        ),
        CheckConstraint("content_sha256 ~ '^[a-f0-9]{64}$'", name="valid_content_sha256"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    document_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    language: Mapped[str] = mapped_column(String(35), nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    author_name: Mapped[str | None] = mapped_column(String(200))
    username: Mapped[str | None] = mapped_column(String(16))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    @classmethod
    def from_domain(cls, version: DocumentVersion) -> Self:
        """Translate an immutable document version into a pending database row."""

        return cls(
            id=version.id,
            workspace_id=version.workspace_id,
            document_id=version.document_id,
            version_number=version.version_number,
            title=version.title,
            language=version.language,
            content_sha256=version.content_sha256,
            author_name=version.author_name,
            username=version.username,
            published_at=version.published_at,
            available_at=version.available_at,
            captured_at=version.captured_at,
        )

    def to_domain(self) -> DocumentVersion:
        """Translate a loaded database row into an immutable document version."""

        return DocumentVersion(
            id=self.id,
            workspace_id=self.workspace_id,
            document_id=self.document_id,
            version_number=self.version_number,
            title=self.title,
            language=self.language,
            content_sha256=self.content_sha256,
            author_name=self.author_name,
            username=self.username,
            published_at=self.published_at,
            available_at=self.available_at,
            captured_at=self.captured_at,
        )


class DocumentSourceAttributionRow(Base):
    """Version-scoped display override, including explicit removal of captured metadata."""

    __tablename__ = "document_source_attribution_edits"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_version_id"],
            ["document_versions.workspace_id", "document_versions.id"],
            ondelete="CASCADE",
        ),
    )

    workspace_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    document_version_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    author_name: Mapped[str | None] = mapped_column(String(200))
    username: Mapped[str | None] = mapped_column(String(16))


def document_source_attribution_columns() -> tuple[
    ColumnElement[str | None], ColumnElement[str | None]
]:
    """Project owner overrides when present, even when their values are null."""

    edited = DocumentSourceAttributionRow.document_version_id.is_not(None)
    return (
        case(
            (edited, DocumentSourceAttributionRow.author_name),
            else_=DocumentVersionRow.author_name,
        ).label("author_name"),
        case(
            (edited, DocumentSourceAttributionRow.username),
            else_=DocumentVersionRow.username,
        ).label("username"),
    )


def document_matches_source_attribution(
    term: str | ColumnElement[str],
    kind: str | ColumnElement[str] | None = None,
) -> ColumnElement[bool]:
    """Match a literal substring in the effective metadata of an outer-joined version."""

    author_name, username = document_source_attribution_columns()
    query = literal(term) if isinstance(term, str) else term
    handle_only = func.left(query, 1) == "@"
    handle_term = case(
        (handle_only, func.coalesce(func.nullif(func.substr(query, 2), ""), query)),
        else_=query,
    )

    def substring(value: ColumnElement[str]) -> ColumnElement[str]:
        escaped = func.replace(func.replace(func.replace(value, "/", "//"), "%", "/%"), "_", "/_")
        return func.concat("%", escaped, "%")

    partial_match = or_(
        and_(~handle_only, author_name.ilike(substring(query), escape="/")),
        username.ilike(substring(handle_term), escape="/"),
    )
    exact_author = func.lower(author_name) == func.lower(query)
    exact_handle = func.lower(func.ltrim(username, "@")) == func.lower(handle_term)
    if kind is None:
        return partial_match
    if isinstance(kind, str):
        return exact_author if kind == "author" else exact_handle
    return case(
        (kind == "author", exact_author),
        (kind == "handle", exact_handle),
        else_=partial_match,
    )


def matches_attribution_filter(filters: SourceAttributionScope) -> ColumnElement[bool]:
    """Combine exact selected authors and usernames within a single document."""
    if filters.source_attribution is not None:
        return document_matches_source_attribution(
            filters.source_attribution, filters.source_attribution_kind
        )
    return or_(
        *(
            document_matches_source_attribution(author, "author")
            for author in filters.source_authors
        ),
        *(
            document_matches_source_attribution(handle, "handle")
            for handle in filters.source_handles
        ),
    )


def document_selection_predicates(
    filters: SourceAttributionScope,
) -> tuple[ColumnElement[bool], ...]:
    """Keep the company/attribution disjunction inside the other eligibility checks."""
    matches: list[ColumnElement[bool]] = []
    if filters.selected_companies:
        matches.append(document_has_company(filters.selected_companies))
    if filters.has_attribution:
        matches.append(matches_attribution_filter(filters))
    return (or_(*matches),) if matches else ()


def publication_date_predicates(bounds: PublicationDateBounds) -> tuple[ColumnElement[bool], ...]:
    """Apply UTC bounds to the version timestamp while preserving unknown values unfiltered."""

    predicates: list[ColumnElement[bool]] = []
    if (start := bounds.publication_start) is not None:
        predicates.append(DocumentVersionRow.published_at >= start)
    if (end := bounds.publication_end) is not None:
        predicates.append(DocumentVersionRow.published_at <= end)
    return tuple(predicates)


class OriginalArtifactRow(Base):
    """Persisted immutable metadata for one captured source artifact."""

    __tablename__ = "original_artifacts"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        UniqueConstraint("workspace_id", "document_version_id"),
        UniqueConstraint("workspace_id", "storage_key"),
        ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["workspace_id", "document_version_id"],
            ["document_versions.workspace_id", "document_versions.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("char_length(btrim(storage_key)) > 0", name="non_empty_storage_key"),
        CheckConstraint("byte_size > 0", name="positive_byte_size"),
        CheckConstraint("checksum_sha256 ~ '^[a-f0-9]{64}$'", name="valid_checksum_sha256"),
        CheckConstraint(
            "media_type IN ('application/pdf', 'text/plain', 'text/html')",
            name="original_media_type",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    document_version_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    media_type: Mapped[str] = mapped_column(
        SqlEnum(
            "application/pdf",
            "text/plain",
            "text/html",
            name="original_media_type",
            native_enum=False,
            create_constraint=False,
            validate_strings=True,
            length=64,
        ),
        nullable=False,
    )
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    checksum_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    @classmethod
    def from_domain(cls, original: OriginalArtifact) -> Self:
        """Translate immutable original metadata into a pending database row."""

        return cls(
            id=original.id,
            workspace_id=original.workspace_id,
            document_version_id=original.document_version_id,
            storage_key=original.storage_key,
            media_type=original.media_type,
            byte_size=original.byte_size,
            checksum_sha256=original.checksum_sha256,
            captured_at=original.captured_at,
        )

    def to_domain(self) -> OriginalArtifact:
        """Translate a loaded database row into immutable original metadata."""

        return OriginalArtifact(
            id=self.id,
            workspace_id=self.workspace_id,
            document_version_id=self.document_version_id,
            storage_key=self.storage_key,
            media_type="text/html"
            if self.media_type == "text/html"
            else OriginalMediaType(self.media_type),
            byte_size=self.byte_size,
            checksum_sha256=self.checksum_sha256,
            captured_at=self.captured_at,
        )


class SqlAlchemyDocumentRepository:
    """Document repository bound to one caller-owned SQLAlchemy session."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add_capture(
        self,
        context: WorkspaceContext,
        document: Document,
        version: DocumentVersion,
        original: OriginalArtifact,
    ) -> None:
        """Stage one internally consistent capture inside the active workspace."""

        if any(
            workspace_id != context.workspace_id
            for workspace_id in (document.workspace_id, version.workspace_id, original.workspace_id)
        ):
            raise DocumentScopeError("document capture is outside the active workspace")
        if (
            document.current_version_id != version.id
            or version.document_id != document.id
            or original.document_version_id != version.id
        ):
            raise DocumentRelationshipError("document capture relationships are inconsistent")

        self._session.add_all(
            [
                DocumentRow.from_domain(document),
                DocumentVersionRow.from_domain(version),
                OriginalArtifactRow.from_domain(original),
            ]
        )

    def get_document_by_id(
        self,
        context: WorkspaceContext,
        document_id: UUID,
    ) -> Document | None:
        """Return an active document from the trusted workspace only."""

        row = self._session.scalar(
            select(DocumentRow).where(
                DocumentRow.workspace_id == context.workspace_id,
                DocumentRow.id == document_id,
                DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
            )
        )
        return None if row is None else row.to_domain()

    def get_current_version_by_id(
        self,
        context: WorkspaceContext,
        document_id: UUID,
        version_id: UUID,
    ) -> DocumentVersion | None:
        """Return only the requested document's active current version."""

        row = self._session.scalar(
            select(DocumentVersionRow)
            .join(
                DocumentRow,
                and_(
                    DocumentRow.workspace_id == DocumentVersionRow.workspace_id,
                    DocumentRow.id == DocumentVersionRow.document_id,
                    DocumentRow.current_version_id == DocumentVersionRow.id,
                ),
            )
            .where(
                DocumentVersionRow.workspace_id == context.workspace_id,
                DocumentVersionRow.document_id == document_id,
                DocumentVersionRow.id == version_id,
                DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
            )
        )
        return None if row is None else row.to_domain()

    def get_original_artifact(
        self,
        context: WorkspaceContext,
        document_id: UUID,
        version_id: UUID,
    ) -> OriginalArtifact | None:
        """Return original metadata only through an eligible current version."""

        row = self._session.scalar(
            self._eligible_original_statement(
                context,
                version_id,
                document_id=document_id,
            )
        )
        return None if row is None else row.to_domain()

    def get_current_title(self, context: WorkspaceContext, version_id: UUID) -> str | None:
        """Read the captured title, which never changes for one version."""

        return self._session.scalar(
            select(DocumentVersionRow.title)
            .join(
                DocumentRow,
                and_(
                    DocumentRow.workspace_id == DocumentVersionRow.workspace_id,
                    DocumentRow.id == DocumentVersionRow.document_id,
                    DocumentRow.current_version_id == DocumentVersionRow.id,
                ),
            )
            .where(
                DocumentVersionRow.workspace_id == context.workspace_id,
                DocumentVersionRow.id == version_id,
                DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
            )
        )

    def get_original_artifact_by_version_id(
        self,
        context: WorkspaceContext,
        version_id: UUID,
    ) -> OriginalArtifact | None:
        """Resolve an original only through an eligible current version in scope."""

        row = self._session.scalar(self._eligible_original_statement(context, version_id))
        return None if row is None else row.to_domain()

    @staticmethod
    def _eligible_original_statement(
        context: WorkspaceContext,
        version_id: UUID,
        *,
        document_id: UUID | None = None,
    ) -> Select[tuple[OriginalArtifactRow]]:
        """Build the shared active, current, and workspace-scoped original query."""

        statement = (
            select(OriginalArtifactRow)
            .join(
                DocumentVersionRow,
                and_(
                    DocumentVersionRow.workspace_id == OriginalArtifactRow.workspace_id,
                    DocumentVersionRow.id == OriginalArtifactRow.document_version_id,
                ),
            )
            .join(
                DocumentRow,
                and_(
                    DocumentRow.workspace_id == DocumentVersionRow.workspace_id,
                    DocumentRow.id == DocumentVersionRow.document_id,
                    DocumentRow.current_version_id == DocumentVersionRow.id,
                ),
            )
            .where(
                OriginalArtifactRow.workspace_id == context.workspace_id,
                DocumentVersionRow.id == version_id,
                DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
            )
        )
        if document_id is not None:
            statement = statement.where(DocumentVersionRow.document_id == document_id)
        return statement
