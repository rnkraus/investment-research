"""Explicit SEC issuer choices and reviewed archive assignments."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.document_companies import (
    PostgresDocumentCompanyRepository,
)
from investment_research.infrastructure.database.session import SessionFactory
from investment_research.modules.companies.domain import Company, company_name_key
from investment_research.modules.companies.persistence import CompanyRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.sec.confirmation import SecImportConflictError
from investment_research.modules.sec.contracts import SecCompanyPage
from investment_research.modules.sec.import_contracts import (
    SecArchiveCompanies,
    SecArchiveIssuer,
    SecGroupChoice,
)
from investment_research.modules.sec.persistence import SecCompanyGroupRow
from investment_research.modules.sec.sources import SecSourceUnavailableError


def _choice(cik: str, company: CompanyRow) -> SecGroupChoice:
    return SecGroupChoice(cik=cik, company_id=company.id, name=company.name, ticker=company.ticker)


class SecGroupReader:
    def __init__(self, sessions: SessionFactory) -> None:
        self._sessions = sessions

    def preview(self, context: WorkspaceContext, page: SecCompanyPage) -> SecArchiveCompanies:
        """Enrich public results after discovery. Never put workspace choices in EDGAR caches."""
        scope = context.workspace_id
        group = SecCompanyGroupRow
        with self._sessions() as session:
            saved = dict(
                session.execute(
                    select(group.cik, CompanyRow)
                    .join_from(group, CompanyRow)
                    .where(group.workspace_id == scope, group.cik.in_([i.cik for i in page.items]))
                )
                .tuples()
                .all()
            )
            tickers = {i.cik: {s.ticker for s in i.listings} for i in page.items}
            names = {i.cik: company_name_key(i.name) for i in page.items}
            candidates = session.scalars(
                select(CompanyRow)
                .where(
                    CompanyRow.workspace_id == scope,
                    or_(
                        CompanyRow.normalized_name.in_(list(names.values())),
                        CompanyRow.ticker.in_({t for symbols in tickers.values() for t in symbols}),
                    ),
                )
                .order_by(CompanyRow.normalized_name, CompanyRow.id)
            ).all()
            items = []
            for issuer in page.items:
                cik = issuer.cik
                matches = tuple(
                    _choice(cik, c)
                    for c in candidates
                    if c.normalized_name == names[cik] or c.ticker in tickers[cik]
                )
                items.append(
                    SecArchiveIssuer(
                        **issuer.model_dump(),
                        saved_group=_choice(cik, saved[cik]) if cik in saved else None,
                        suggestions=() if cik in saved else matches,
                    )
                )
            return SecArchiveCompanies(items=tuple(items), total=page.total)


def confirm_group(
    session: Session, context: WorkspaceContext, choice: SecGroupChoice, now: datetime
) -> UUID:
    """Resolve the reviewed ID under the workspace admission lock in the caller's transaction."""
    scope = context.workspace_id
    saved = session.get(SecCompanyGroupRow, (scope, choice.cik))
    if saved is not None and saved.company_id != choice.company_id:
        raise SecImportConflictError("SEC issuer already linked")
    if choice.company_id is not None:
        existing = session.scalar(
            select(CompanyRow)
            .where(CompanyRow.workspace_id == scope, CompanyRow.id == choice.company_id)
            .with_for_update(read=True)
        )
        if existing is None or existing.name != choice.name or existing.ticker != choice.ticker:
            raise SecImportConflictError("Company choice changed")
        company_id = existing.id
    else:
        company = Company(
            id=uuid4(),
            workspace_id=scope,
            name=choice.name,
            ticker=choice.ticker,
            created_by=context.user_id,
            created_at=now,
        )
        created = session.scalar(
            insert(CompanyRow)
            .values(
                **company.model_dump(exclude={"also_known_as"}),
                normalized_name=company.normalized_name,
            )
            .on_conflict_do_nothing(
                index_elements=[CompanyRow.workspace_id, CompanyRow.normalized_name]
            )
            .returning(CompanyRow.id)
        )
        if created is None:
            raise SecImportConflictError("Company already exists")
        company_id = company.id
    if saved is None:
        session.add(
            SecCompanyGroupRow(
                workspace_id=scope,
                cik=choice.cik,
                company_id=company_id,
                reviewed_by=context.user_id,
                reviewed_at=now,
            )
        )
    return company_id


def assign_confirmed_group(
    session: Session, context: WorkspaceContext, cik: str, document_id: UUID, version_id: UUID
) -> None:
    """Only initialize untouched documents. Reuse must respect even an explicit removal."""
    group = session.get(SecCompanyGroupRow, (context.workspace_id, cik))
    if group is None:
        return
    repository = PostgresDocumentCompanyRepository(session)
    current = repository.read(context, document_id, for_update=True)
    if current is None or current.document_version_id != version_id:
        raise SecSourceUnavailableError
    if current.revision or current.companies:
        return
    repository.apply_changes(
        WorkspaceContext(workspace_id=context.workspace_id, user_id=group.reviewed_by),
        document_id,
        removed=set(),
        added={group.company_id},
        revision=1,
        reviewed_at=group.reviewed_at,
    )
