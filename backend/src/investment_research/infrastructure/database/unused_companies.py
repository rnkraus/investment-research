"""List and delete companies that no document uses."""

from uuid import UUID

from sqlalchemy import ColumnElement, delete, select

from investment_research.infrastructure.database.session import (
    SessionFactory,
    transactional_session,
)
from investment_research.modules.companies.contracts import CompanySummary, UnusedCompanies
from investment_research.modules.companies.persistence import CompanyRow
from investment_research.modules.companies.ports import CompanyInUseError
from investment_research.modules.documents.persistence import DocumentCompanyRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.sec.persistence import SecCompanyGroupRow

_LIMIT = 100


def _linked() -> ColumnElement[bool]:
    """Count every link, also one of a document whose deletion has not finished."""

    return (
        select(DocumentCompanyRow.document_id)
        .where(
            DocumentCompanyRow.workspace_id == CompanyRow.workspace_id,
            DocumentCompanyRow.company_id == CompanyRow.id,
        )
        .exists()
    )


class PostgresUnusedCompanies:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def list_unused(self, context: WorkspaceContext) -> UnusedCompanies:
        with self._session_factory() as session:
            rows = session.scalars(
                select(CompanyRow)
                .where(CompanyRow.workspace_id == context.workspace_id, ~_linked())
                .order_by(CompanyRow.normalized_name, CompanyRow.id)
                .limit(_LIMIT + 1)
            ).all()
            return UnusedCompanies(
                items=tuple(CompanySummary.from_company(row.to_domain()) for row in rows[:_LIMIT]),
                has_more=len(rows) > _LIMIT,
            )

    def delete(self, context: WorkspaceContext, company_id: UUID) -> bool:
        owned = (CompanyRow.workspace_id == context.workspace_id, CompanyRow.id == company_id)
        with transactional_session(self._session_factory) as session:
            # New links need a shared lock on the company, so none can appear after the check.
            if session.scalar(select(CompanyRow.id).where(*owned).with_for_update()) is None:
                return False
            if session.scalar(select(_linked()).where(*owned)):
                raise CompanyInUseError("company has documents")
            # Without the company, the remembered choice for its SEC filings has no target.
            session.execute(
                delete(SecCompanyGroupRow).where(
                    SecCompanyGroupRow.workspace_id == context.workspace_id,
                    SecCompanyGroupRow.company_id == company_id,
                )
            )
            session.execute(
                delete(CompanyRow).where(*owned).execution_options(synchronize_session=False)
            )
        return True
