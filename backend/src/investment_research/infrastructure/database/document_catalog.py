"""Canonical PostgreSQL projection for the document catalog."""

from collections import defaultdict
from collections.abc import Callable, Sequence
from uuid import UUID

from sqlalchemy import and_, case, func, literal, or_, select, true, union_all
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.catalog_versions import (
    take_versions,
    with_versions,
)
from investment_research.infrastructure.database.document_titles import (
    display_title,
    sec_catalog_metadata,
)
from investment_research.modules.companies.contracts import CompanySummary
from investment_research.modules.companies.persistence import CompanyRow
from investment_research.modules.documents.contracts import (
    SOURCE_ATTRIBUTION_PAGE_SIZE,
    DocumentListCursor,
    DocumentListEntry,
    DocumentListPage,
    DocumentListQuery,
    DocumentProcessingSnapshot,
    SourceAttributionChoice,
    SourceAttributionLookup,
    SourceAttributionPage,
)
from investment_research.modules.documents.domain import DocumentLifecycleState, OriginalMediaType
from investment_research.modules.documents.persistence import (
    DocumentCompanyRevisionRow,
    DocumentCompanyRow,
    DocumentRow,
    DocumentSourceAttributionRow,
    DocumentVersionRow,
    OriginalArtifactRow,
    document_selection_predicates,
    document_source_attribution_columns,
    publication_date_predicates,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.application import (
    M1_PROCESSING_PROFILE,
    ProcessingProfile,
)
from investment_research.modules.processing.persistence import (
    ProcessingRunRow,
    latest_processing_run_order,
)


class PostgresDocumentCatalogReader:
    """Read one scoped catalog page and its status in a short-lived session."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        include_sec_html: bool = False,
        profile: ProcessingProfile = M1_PROCESSING_PROFILE,
        pdf_profile: ProcessingProfile | None = None,
        review_notices: bool = False,
    ) -> None:
        self._profile = profile
        self._pdf_profile = pdf_profile or profile
        self._review_notices = review_notices
        self._media_types = (
            (*OriginalMediaType, "text/html") if include_sec_html else tuple(OriginalMediaType)
        )
        self._session_factory = session_factory

    def list_current_documents(
        self,
        context: WorkspaceContext,
        query: DocumentListQuery,
    ) -> DocumentListPage:
        """Filter current documents and show the same latest run used for filtering."""

        latest = (
            select(ProcessingRunRow.id, ProcessingRunRow.state, ProcessingRunRow.error_summary)
            .where(
                ProcessingRunRow.workspace_id == DocumentVersionRow.workspace_id,
                ProcessingRunRow.document_version_id == DocumentVersionRow.id,
            )
            .correlate(DocumentVersionRow)
            .order_by(*latest_processing_run_order())
            .limit(1)
            .lateral("latest_processing")
        )
        sec = sec_catalog_metadata()
        author_name, username = document_source_attribution_columns()
        statement = (
            select(
                DocumentRow.id.label("document_id"),
                DocumentRow.document_type,
                DocumentVersionRow.id.label("document_version_id"),
                display_title(),
                case((DocumentRow.display_name.is_(None), sec.c.sidebar_title)).label(
                    "sec_sidebar_title"
                ),
                case((DocumentRow.display_name.is_(None), sec.c.short_title)).label("sec_title"),
                sec.c.sec_dates,
                func.coalesce(DocumentCompanyRevisionRow.revision, 0).label("company_revision"),
                DocumentVersionRow.language,
                author_name,
                username,
                DocumentVersionRow.published_at,
                DocumentVersionRow.available_at,
                DocumentVersionRow.captured_at,
                DocumentRow.created_at,
                OriginalArtifactRow.media_type,
                OriginalArtifactRow.byte_size,
                latest.c.id.label("run_id"),
                latest.c.state.label("run_state"),
                latest.c.error_summary.label("run_error"),
            )
            .select_from(DocumentRow)
            .join(
                DocumentVersionRow,
                and_(
                    DocumentVersionRow.workspace_id == DocumentRow.workspace_id,
                    DocumentVersionRow.document_id == DocumentRow.id,
                    DocumentVersionRow.id == DocumentRow.current_version_id,
                ),
            )
            .join(
                OriginalArtifactRow,
                and_(
                    OriginalArtifactRow.workspace_id == DocumentVersionRow.workspace_id,
                    OriginalArtifactRow.document_version_id == DocumentVersionRow.id,
                ),
            )
            .outerjoin_from(DocumentRow, DocumentCompanyRevisionRow)
            .outerjoin_from(DocumentVersionRow, DocumentSourceAttributionRow)
            .outerjoin(latest, true())
            .outerjoin(sec, true())
            .where(
                DocumentRow.workspace_id == context.workspace_id,
                DocumentVersionRow.workspace_id == context.workspace_id,
                OriginalArtifactRow.workspace_id == context.workspace_id,
                OriginalArtifactRow.media_type.in_(self._media_types),
                DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
                *publication_date_predicates(query),
                *document_selection_predicates(query),
            )
            .order_by(DocumentRow.created_at.desc(), DocumentRow.id.desc())
            .limit(query.page_size + 1)
        )
        versions = query.include_processing_versions or query.version_status is not None
        if versions:
            statement = with_versions(
                statement,
                self._profile,
                self._pdf_profile,
                self._review_notices,
                query.version_status,
            )
        if query.document_type is not None:
            statement = statement.where(DocumentRow.document_type == query.document_type)
        if query.media_type is not None:
            statement = statement.where(OriginalArtifactRow.media_type == query.media_type)
        if query.processing_state == "NO_STATUS":
            statement = statement.where(latest.c.id.is_(None))
        elif query.processing_state is not None:
            statement = statement.where(latest.c.state == query.processing_state)
        if query.after is not None:
            statement = statement.where(
                or_(
                    DocumentRow.created_at < query.after.created_at,
                    and_(
                        DocumentRow.created_at == query.after.created_at,
                        DocumentRow.id < query.after.document_id,
                    ),
                )
            )

        with self._session_factory() as session:
            rows = session.execute(statement).mappings().all()
            page_rows = rows[: query.page_size]
            companies = _companies_by_document(
                session, context, [row["document_id"] for row in page_rows]
            )
        entries: list[DocumentListEntry] = []
        for row in page_rows:
            values = dict(row)
            if versions:
                values["processing_versions"] = take_versions(values)
            values["companies"] = companies.get(values["document_id"], ())
            run_id = values.pop("run_id")
            run_state = values.pop("run_state")
            run_error = values.pop("run_error")
            if run_id is not None:
                values["processing"] = DocumentProcessingSnapshot(
                    processing_run_id=run_id,
                    document_version_id=values["document_version_id"],
                    state=run_state,
                    error_summary=run_error,
                )
            entries.append(DocumentListEntry.model_validate(values))
        items = tuple(entries)
        next_cursor = None
        if len(rows) > query.page_size:
            last = items[-1]
            next_cursor = DocumentListCursor(
                created_at=last.created_at,
                document_id=last.document_id,
            )
        return DocumentListPage(items=items, next_cursor=next_cursor)

    def find_source_attributions(
        self, context: WorkspaceContext, query: SourceAttributionLookup
    ) -> SourceAttributionPage:
        """Read a stable page of distinct names and handles from active versions."""

        author, handle = document_source_attribution_columns()
        sources = (
            select(author, handle)
            .select_from(DocumentRow)
            .join(
                DocumentVersionRow,
                and_(
                    DocumentVersionRow.workspace_id == DocumentRow.workspace_id,
                    DocumentVersionRow.id == DocumentRow.current_version_id,
                ),
            )
            .join_from(DocumentVersionRow, OriginalArtifactRow)
            .outerjoin_from(DocumentVersionRow, DocumentSourceAttributionRow)
            .where(
                DocumentRow.workspace_id == context.workspace_id,
                DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
            )
            .cte("active_source_attributions")
        )
        choices = union_all(
            select(literal("author").label("kind"), sources.c.author_name.label("value")),
            select(
                literal("handle").label("kind"),
                func.concat("@", func.ltrim(sources.c.username, "@")).label("value"),
            ).where(sources.c.username.is_not(None)),
        ).subquery()
        key = func.concat(choices.c.kind, ":", func.lower(choices.c.value)).collate("C")
        statement = (
            select(choices.c.kind, func.min(choices.c.value.collate("C")), key)
            .where(choices.c.value.is_not(None))
            .group_by(choices.c.kind, key)
            .order_by(key)
            .limit(SOURCE_ATTRIBUTION_PAGE_SIZE + 1)
        )
        if query.q is not None:
            statement = statement.where(choices.c.value.icontains(query.q, autoescape=True))
            if query.q.startswith("@"):
                statement = statement.where(choices.c.kind == "handle")
        if query.cursor is not None:
            statement = statement.where(key > query.cursor)
        with self._session_factory() as session:
            rows = session.execute(statement).tuples().all()
        page = rows[:SOURCE_ATTRIBUTION_PAGE_SIZE]
        return SourceAttributionPage(
            items=tuple(SourceAttributionChoice(kind=kind, value=value) for kind, value, _ in page),
            next_cursor=page[-1][2] if len(rows) > SOURCE_ATTRIBUTION_PAGE_SIZE else None,
        )


def _companies_by_document(
    session: Session, context: WorkspaceContext, document_ids: Sequence[UUID]
) -> dict[UUID, list[CompanySummary]]:
    """Fetch reviewed assignments in one query after the document page is bounded."""

    companies: dict[UUID, list[CompanySummary]] = defaultdict(list)
    if not document_ids:
        return companies

    statement = (
        select(DocumentCompanyRow.document_id, CompanyRow)
        .join(
            CompanyRow,
            and_(
                CompanyRow.workspace_id == DocumentCompanyRow.workspace_id,
                CompanyRow.id == DocumentCompanyRow.company_id,
            ),
        )
        .where(
            DocumentCompanyRow.workspace_id == context.workspace_id,
            DocumentCompanyRow.document_id.in_(document_ids),
        )
        .order_by(DocumentCompanyRow.document_id, CompanyRow.normalized_name, CompanyRow.id)
    )
    for document_id, company in session.execute(statement).tuples():
        companies[document_id].append(CompanySummary.from_company(company.to_domain()))
    return companies
