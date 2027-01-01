"""Shared archive presentation for immutable document versions."""

from sqlalchemy import ColumnElement, FromClause, ScalarSelect, String, case, func, literal, select
from sqlalchemy.orm import aliased

from investment_research.modules.companies.persistence import CompanyRow
from investment_research.modules.documents.persistence import (
    DocumentCompanyRow,
    DocumentRow,
    DocumentVersionRow,
)
from investment_research.modules.sec.persistence import (
    SecCompanyGroupRow,
    SecDocumentSourceRow,
    SecSourceIssuerRow,
)

_REPORTS = {
    "8-K": "Current Report",
    "10-Q": "Quarterly Report",
    "10-K": "Annual Report",
    "20-F": "Annual Report",
    "6-K": "Report of Foreign Private Issuer",
}


def _owner_name() -> ScalarSelect[str | None]:
    """Read the name the owner gave the document, in any query that selects a version."""
    version, document = DocumentVersionRow, aliased(DocumentRow)
    return (
        select(document.display_name)
        .where(document.workspace_id == version.workspace_id, document.id == version.document_id)
        .correlate(version)
        .scalar_subquery()
    )


def display_title() -> ColumnElement[str]:
    """Show the owner's name for a document, or its original title without one."""
    title: ColumnElement[str] = func.coalesce(_owner_name(), original_title(), type_=String())
    return title.label("title")


def original_title() -> ColumnElement[str]:
    """Name only verified, linked filings. Preserve captured titles for ambiguous sources."""
    version = DocumentVersionRow
    source = SecDocumentSourceRow
    issuer = SecSourceIssuerRow
    group = SecCompanyGroupRow
    link = DocumentCompanyRow
    company = CompanyRow
    description = case(_REPORTS, value=issuer.form, else_=issuer.form)
    exhibit = case(
        (source.document_type == issuer.form, ""),
        else_=literal(" · ") + source.document_type,
    )
    title = (
        company.name
        + " "
        + description
        + " "
        + func.to_char(issuer.filing_date, "YYYY-MM", type_=String())
        + exhibit
    )
    named = (
        select(func.min(func.left(title, 300, type_=String())))
        .select_from(source)
        .join(
            issuer,
            (issuer.workspace_id == source.workspace_id)
            & (issuer.accession_number == source.accession_number)
            & (issuer.filename == source.filename)
            & (issuer.document_version_id == source.document_version_id),
        )
        .join(group, (group.workspace_id == issuer.workspace_id) & (group.cik == issuer.cik))
        .join(
            company, (company.workspace_id == group.workspace_id) & (company.id == group.company_id)
        )
        .join(
            link,
            (link.workspace_id == company.workspace_id)
            & (link.company_id == company.id)
            & (link.document_id == source.document_id),
        )
        .where(
            source.workspace_id == version.workspace_id,
            source.document_id == version.document_id,
            source.document_version_id == version.id,
        )
        .having(func.count() == 1)
        .correlate(version)
        .scalar_subquery()
    )
    return func.coalesce(named, version.title).label("original_title")


def sec_catalog_metadata() -> FromClause:
    """Keep one row per version and omit conflicting joint-filer values independently."""
    version, source, issuer = DocumentVersionRow, SecDocumentSourceRow, SecSourceIssuerRow
    exhibit = case(
        (source.document_type == issuer.form, ""),
        else_=literal(" · ") + source.document_type,
    )
    title = (
        issuer.form
        + exhibit
        + " · "
        + func.to_char(issuer.filing_date, "YYYY-MM-DD", type_=String())
    )
    return (
        select(
            case((func.min(title) == func.max(title), func.min(title))).label("sidebar_title"),
            func.json_build_object(
                "filing_date",
                case(
                    (
                        func.min(issuer.filing_date) == func.max(issuer.filing_date),
                        func.min(issuer.filing_date),
                    )
                ),
                "acceptance_datetime",
                case(
                    (
                        func.min(issuer.acceptance_datetime)
                        == func.max(issuer.acceptance_datetime),
                        func.min(issuer.acceptance_datetime),
                    )
                ),
            ).label("sec_dates"),
        )
        .select_from(source)
        .join(
            issuer,
            (issuer.workspace_id == source.workspace_id)
            & (issuer.accession_number == source.accession_number)
            & (issuer.filename == source.filename)
            & (issuer.document_version_id == source.document_version_id),
        )
        .where(
            source.workspace_id == version.workspace_id,
            source.document_id == version.document_id,
            source.document_version_id == version.id,
        )
        .having(func.count() > 0)
        .correlate(version)
        .lateral("sec_metadata")
    )
