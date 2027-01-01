"""Store short titles of SEC documents. A name that the owner gave always wins on screen."""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import String, literal, select, union_all, update
from sqlalchemy.orm import Session

from investment_research.modules.companies.persistence import CompanyAliasRow, CompanyRow
from investment_research.modules.documents.domain import DocumentLifecycleState
from investment_research.modules.documents.persistence import (
    DocumentCompanyRow,
    DocumentRow,
    DocumentVersionRow,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.sec.persistence import SecDocumentSourceRow, SecSourceIssuerRow
from investment_research.modules.sec.titles import SEC_TITLE_RULES, sec_document_title

from .document_titles import display_title
from .sec_categories import active_texts
from .session import SessionFactory, transactional_session


def _derive(
    session: Session,
    source: SecDocumentSourceRow,
    texts: Sequence[str],
    cell_texts: Sequence[str],
) -> str | None:
    issuer = SecSourceIssuerRow
    # Joint filers report the same document. Two different periods leave no title.
    dates = session.scalars(
        select(issuer.report_date)
        .where(
            issuer.workspace_id == source.workspace_id,
            issuer.document_version_id == source.document_version_id,
        )
        .distinct()
        .limit(2)
    ).all()
    return sec_document_title(
        source.document_type,
        report_date=dates[0] if len(dates) == 1 else None,
        texts=texts,
        cell_texts=cell_texts,
        company_names=_company_names(session, source),
    )


def _company_names(session: Session, source: SecDocumentSourceRow) -> Sequence[str]:
    link, company, alias = DocumentCompanyRow, CompanyRow, CompanyAliasRow
    linked = select(link.company_id).where(
        link.workspace_id == source.workspace_id, link.document_id == source.document_id
    )
    return session.scalars(
        union_all(
            select(company.name).where(
                company.workspace_id == source.workspace_id, company.id.in_(linked)
            ),
            select(company.ticker).where(
                company.workspace_id == source.workspace_id,
                company.id.in_(linked),
                company.ticker.is_not(None),
            ),
            select(alias.name).where(
                alias.workspace_id == source.workspace_id, alias.company_id.in_(linked)
            ),
        )
    ).all()


def store_title(
    session: Session,
    workspace_id: UUID,
    version_id: UUID,
    texts: Sequence[str],
    cell_texts: Sequence[str],
) -> None:
    """Set the title inside the transaction that stores the extracted text."""

    source = session.scalar(
        select(SecDocumentSourceRow).where(
            SecDocumentSourceRow.workspace_id == workspace_id,
            SecDocumentSourceRow.document_version_id == version_id,
        )
    )
    if source is not None:
        source.title = _derive(session, source, texts, cell_texts)
        source.title_rules = SEC_TITLE_RULES if source.title else None


@dataclass(frozen=True, slots=True)
class SecTitleChange:
    document_id: UUID
    version_id: UUID
    shown: str
    title: str | None
    # What people will read at the open document. The list of the company shows the title alone.
    named: str


@dataclass(frozen=True, slots=True)
class PostgresSecTitleStore:
    """Compare the stored titles with the present rules for every active HTML filing."""

    sessions: SessionFactory

    def preview(self, context: WorkspaceContext) -> tuple[SecTitleChange, ...]:
        with transactional_session(self.sessions) as session:
            return self._changes(session, context)

    def apply(self, context: WorkspaceContext) -> tuple[SecTitleChange, ...]:
        source = SecDocumentSourceRow
        with transactional_session(self.sessions) as session:
            changes = self._changes(session, context)
            for change in changes:
                session.execute(
                    update(source)
                    .where(
                        source.workspace_id == context.workspace_id,
                        source.document_version_id == change.version_id,
                    )
                    .values(
                        title=change.title,
                        title_rules=SEC_TITLE_RULES if change.title else None,
                    )
                )
            return changes

    def _changes(self, session: Session, context: WorkspaceContext) -> tuple[SecTitleChange, ...]:
        scope = context.workspace_id
        document, version, source = DocumentRow, DocumentVersionRow, SecDocumentSourceRow
        rows = session.execute(
            select(source, document.id, version.id)
            .add_columns(display_title())
            .join(
                version,
                (version.workspace_id == source.workspace_id)
                & (version.id == source.document_version_id),
            )
            .join(
                document,
                (document.workspace_id == version.workspace_id)
                & (document.id == version.document_id)
                & (document.current_version_id == version.id),
            )
            .where(
                source.workspace_id == scope,
                source.html_policy.is_not(None),
                document.lifecycle_state == DocumentLifecycleState.ACTIVE,
            )
            .order_by(document.created_at, document.id)
        ).all()
        changes = []
        for row, document_id, version_id, shown in rows:
            title = _derive(session, row, *_texts(session, row, version_id))
            if title != row.title:
                named = session.execute(
                    select(display_title(literal(title, String()))).where(
                        version.workspace_id == scope, version.id == version_id
                    )
                ).scalar_one()
                changes.append(SecTitleChange(document_id, version_id, shown, title, named))
        return tuple(changes)


def _texts(
    session: Session, source: SecDocumentSourceRow, version_id: UUID
) -> tuple[Sequence[str], Sequence[str]]:
    """Read only the text that the rules for this type use. Annual reports need none."""

    exhibit = source.document_type.startswith("EX-")
    report = source.document_type in {"8-K", "10-Q"}
    return (
        active_texts(session, source.workspace_id, version_id) if exhibit or report else (),
        active_texts(session, source.workspace_id, version_id, tables=True) if report else (),
    )
