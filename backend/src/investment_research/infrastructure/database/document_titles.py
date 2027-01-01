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

_MAX_SHOWN_CHARACTERS = 300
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


def display_title(short: ColumnElement[str] | None = None) -> ColumnElement[str]:
    """Show the owner's name, or the label of the filing, or the original title.

    The label is "CDRG · 2026-11-05 · Material Agreement · 8-K". Sorted by name, the filings of a
    company stand together in the order of their dates. A filing without a short title shows the
    name of its form there. `short` replaces the stored title.
    """
    source, issuer = SecDocumentSourceRow, SecSourceIssuerRow
    label = func.concat_ws(
        " · ",
        # The ticker sorts by bytes. Its collation must not reach the title search.
        func.coalesce(CompanyRow.ticker.collate("default"), CompanyRow.name),
        func.to_char(issuer.filing_date, "YYYY-MM-DD", type_=String()),
        func.coalesce(source.title if short is None else short, case(_REPORTS, value=issuer.form)),
        issuer.form,
        case((source.document_type != issuer.form, source.document_type)),
        type_=String(),
    )
    title: ColumnElement[str] = func.coalesce(
        _owner_name(), _filing_title(label), original_title(), type_=String()
    )
    return title.label("title")


def graded_title() -> ColumnElement[str]:
    """Name a report for the model that grades passages. Short titles are for people only."""
    title: ColumnElement[str] = func.coalesce(_owner_name(), original_title(), type_=String())
    return title.label("title")


def original_title() -> ColumnElement[str]:
    """Name verified, linked filings by form and month. Models and checks read this title."""
    source, issuer = SecDocumentSourceRow, SecSourceIssuerRow
    description = case(_REPORTS, value=issuer.form, else_=issuer.form)
    exhibit = case(
        (source.document_type == issuer.form, ""),
        else_=literal(" · ") + source.document_type,
    )
    title = (
        CompanyRow.name
        + " "
        + description
        + " "
        + func.to_char(issuer.filing_date, "YYYY-MM", type_=String())
        + exhibit
    )
    original: ColumnElement[str] = func.coalesce(
        _filing_title(title), DocumentVersionRow.title, type_=String()
    )
    return original.label("original_title")


def _filing_title(title: ColumnElement[str]) -> ScalarSelect[str | None]:
    """Name only verified, linked filings. Ambiguous sources keep their captured title."""
    version = DocumentVersionRow
    source = SecDocumentSourceRow
    issuer = SecSourceIssuerRow
    group = SecCompanyGroupRow
    link = DocumentCompanyRow
    company = CompanyRow
    return (
        select(func.min(func.left(title, _MAX_SHOWN_CHARACTERS, type_=String())))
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
            func.min(source.title).label("short_title"),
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
