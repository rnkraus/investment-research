"""PostgreSQL transactions for scoped document company assignments."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from uuid import UUID

from sqlalchemy import Select, and_, delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.session import (
    SessionFactory,
    transactional_session,
)
from investment_research.modules.companies.contracts import CompanySummary
from investment_research.modules.companies.persistence import CompanyRow
from investment_research.modules.documents.company_assignment import (
    COMPANY_ASSIGNMENT_LIMIT,
    CompanyAssignmentConflictError,
    CompanyAssignmentUnavailableError,
    CompanySelection,
    DocumentCompanyAssignment,
    DocumentCompanyRepository,
    DocumentCompanyService,
)
from investment_research.modules.documents.domain import DocumentLifecycleState
from investment_research.modules.documents.persistence import (
    DocumentCompanyRevisionRow,
    DocumentCompanyRow,
    DocumentRow,
)
from investment_research.modules.identity.domain import WorkspaceContext


class PostgresDocumentCompanyRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def read(
        self, context: WorkspaceContext, document_id: UUID, *, for_update: bool = False
    ) -> DocumentCompanyAssignment | None:
        # Acquire the document lock before reading the links and revision under READ COMMITTED.
        version_id = self._session.scalar(
            select(DocumentRow.current_version_id)
            .where(
                DocumentRow.workspace_id == context.workspace_id,
                DocumentRow.id == document_id,
                DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
            )
            .with_for_update(read=not for_update)
        )
        if version_id is None:
            return None

        revision = self._session.get(
            DocumentCompanyRevisionRow, (context.workspace_id, document_id)
        )
        companies = self._summaries(
            select(CompanyRow)
            .join(
                DocumentCompanyRow,
                and_(
                    DocumentCompanyRow.workspace_id == CompanyRow.workspace_id,
                    DocumentCompanyRow.company_id == CompanyRow.id,
                ),
            )
            .where(
                DocumentCompanyRow.workspace_id == context.workspace_id,
                DocumentCompanyRow.document_id == document_id,
            )
            .limit(COMPANY_ASSIGNMENT_LIMIT + 1)
        )
        return DocumentCompanyAssignment(
            document_id=document_id,
            document_version_id=version_id,
            revision=revision.revision if revision is not None else 0,
            companies=companies,
        )

    def resolve_selection(
        self, context: WorkspaceContext, selection: CompanySelection, now: datetime
    ) -> tuple[CompanySummary, ...]:
        # Flush a newly captured document before inserting its links.
        self._session.flush()
        company_ids = selection.company_ids
        if selection.sec_groups:
            company_ids += self._confirm_groups(context, selection, now)
        if not company_ids:
            return ()
        companies = self._summaries(
            select(CompanyRow).where(
                CompanyRow.workspace_id == context.workspace_id, CompanyRow.id.in_(company_ids)
            )
        )
        if len(companies) != len(company_ids):
            raise CompanyAssignmentUnavailableError("company is unavailable")
        return companies

    def _confirm_groups(
        self, context: WorkspaceContext, selection: CompanySelection, now: datetime
    ) -> tuple[UUID, ...]:

        from investment_research.infrastructure.database.sec_admission import (
            lock_admission_workspace,
        )
        from investment_research.infrastructure.database.sec_company_groups import confirm_group
        from investment_research.modules.sec.confirmation import SecImportConflictError

        lock_admission_workspace(self._session, context.workspace_id)
        try:
            resolved = tuple(
                confirm_group(self._session, context, group, now) for group in selection.sec_groups
            )
        except SecImportConflictError as error:
            raise CompanyAssignmentConflictError("company choice changed") from error
        return resolved

    def _summaries(self, statement: Select[tuple[CompanyRow]]) -> tuple[CompanySummary, ...]:
        rows = self._session.scalars(statement.order_by(CompanyRow.normalized_name, CompanyRow.id))
        return tuple(CompanySummary.from_company(row.to_domain()) for row in rows)

    def apply_changes(
        self,
        context: WorkspaceContext,
        document_id: UUID,
        *,
        removed: set[UUID],
        added: set[UUID],
        revision: int,
        reviewed_at: datetime,
    ) -> None:
        """Apply a validated edit while the transaction owns the exclusive document lock."""

        if removed:
            self._session.execute(
                delete(DocumentCompanyRow).where(
                    DocumentCompanyRow.workspace_id == context.workspace_id,
                    DocumentCompanyRow.document_id == document_id,
                    DocumentCompanyRow.company_id.in_(removed),
                )
            )
        self._session.add_all(
            DocumentCompanyRow(
                workspace_id=context.workspace_id,
                document_id=document_id,
                company_id=company_id,
                reviewed_by=context.user_id,
                reviewed_at=reviewed_at,
            )
            for company_id in sorted(added)
        )
        self._session.execute(
            insert(DocumentCompanyRevisionRow)
            .values(workspace_id=context.workspace_id, document_id=document_id, revision=revision)
            .on_conflict_do_update(
                index_elements=[
                    DocumentCompanyRevisionRow.workspace_id,
                    DocumentCompanyRevisionRow.document_id,
                ],
                set_={"revision": revision},
            )
        )


def create_document_company_service(session_factory: SessionFactory) -> DocumentCompanyService:
    @contextmanager
    def transaction() -> Iterator[DocumentCompanyRepository]:
        with transactional_session(session_factory) as session:
            yield PostgresDocumentCompanyRepository(session)

    return DocumentCompanyService(transaction)
