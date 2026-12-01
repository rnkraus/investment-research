"""Resolve company mentions against workspace-scoped canonical metadata."""

from collections.abc import Set
from uuid import UUID

from sqlalchemy import or_, select

from investment_research.infrastructure.database.session import SessionFactory
from investment_research.modules.companies.persistence import CompanyRow
from investment_research.modules.documents.persistence import DocumentCompanyRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.research.company_priority import (
    CompanyPriorityMatch,
    company_lookup_terms,
)


class PostgresCompanyPriorityReader:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def resolve(
        self,
        context: WorkspaceContext,
        question: str,
        document_ids: Set[UUID],
        *,
        explicit_mention: bool = False,
    ) -> CompanyPriorityMatch:
        if not document_ids:
            return CompanyPriorityMatch(frozenset(), "no_candidate_documents")
        names, tickers = company_lookup_terms(question, explicit_mention=explicit_mention)
        with self._session_factory() as session:
            company_scope = select(
                CompanyRow.id, CompanyRow.normalized_name, CompanyRow.ticker
            ).where(CompanyRow.workspace_id == context.workspace_id)
            matches = (
                session.execute(
                    company_scope.where(
                        or_(CompanyRow.normalized_name.in_(names), CompanyRow.ticker.in_(tickers))
                    ).limit(21)
                )
                .tuples()
                .all()
            )
            if explicit_mention and not matches and len(prefix := next(iter(names), "")) >= 4:
                matches = (
                    session.execute(
                        company_scope.where(
                            CompanyRow.normalized_name.startswith(f"{prefix} ", autoescape=True)
                        ).limit(2)
                    )
                    .tuples()
                    .all()
                )
            if len(matches) > 20:
                return CompanyPriorityMatch(frozenset(), "match_limit_exceeded")
            ticker_matches = {ticker.casefold() for _, _, ticker in matches if ticker in tickers}
            company_ids = {
                company_id
                for company_id, name, ticker in matches
                if explicit_mention or ticker in tickers or name not in ticker_matches
            }
            if not company_ids:
                return CompanyPriorityMatch(frozenset(), "no_company_match", 0)
            if len(company_ids) > 1:
                return CompanyPriorityMatch(
                    frozenset(), "ambiguous_company_mention", len(company_ids)
                )
            preferred_documents = frozenset(
                session.scalars(
                    select(DocumentCompanyRow.document_id).where(
                        DocumentCompanyRow.workspace_id == context.workspace_id,
                        DocumentCompanyRow.company_id == next(iter(company_ids)),
                        DocumentCompanyRow.document_id.in_(document_ids),
                        DocumentCompanyRow.review_status == "REVIEWED",
                    )
                )
            )
            return CompanyPriorityMatch(
                preferred_documents,
                "preferred_documents_found"
                if preferred_documents
                else "no_reviewed_candidate_documents",
                1,
            )
