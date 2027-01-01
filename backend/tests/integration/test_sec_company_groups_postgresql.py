"""Confirmed groups are workspace metadata, never a rewrite of original titles."""

from datetime import UTC, date, datetime
from pathlib import Path
from time import monotonic
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import Engine, String, literal, select, update

from investment_research.infrastructure.database.document_catalog import (
    PostgresDocumentCatalogReader,
)
from investment_research.infrastructure.database.document_companies import (
    create_document_company_service,
)
from investment_research.infrastructure.database.document_titles import (
    display_title,
    graded_title,
    original_title,
)
from investment_research.infrastructure.database.sec_admission import create_sec_admission_factory
from investment_research.infrastructure.database.sec_capture import SecArchiveCapture
from investment_research.infrastructure.database.sec_company_groups import SecGroupReader
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.infrastructure.database.unit_of_work import (
    create_capture_unit_of_work_factory,
)
from investment_research.infrastructure.object_storage.local import LocalObjectStorage
from investment_research.infrastructure.search.postgresql import PostgresArchiveSearchReader
from investment_research.modules.companies.persistence import CompanyRow
from investment_research.modules.documents.application import CaptureDocumentService
from investment_research.modules.documents.company_assignment import ReplaceDocumentCompaniesCommand
from investment_research.modules.documents.contracts import DocumentListQuery
from investment_research.modules.documents.persistence import DocumentRow, DocumentVersionRow
from investment_research.modules.search.domain import RetrievalFilters
from investment_research.modules.sec.confirmation import (
    ConfirmSecImportService,
    SecImportConflictError,
)
from investment_research.modules.sec.contracts import SecCompany, SecCompanyPage, SecListing
from investment_research.modules.sec.import_contracts import SecGroupChoice, SecImportRequest
from investment_research.modules.sec.persistence import SecDocumentSourceRow, SecSourceIssuerRow
from investment_research.modules.sec.sources import SecSourceClaim, SecSourceReuse
from investment_research.modules.sec.titles import SEC_TITLE_RULES
from tests.fakes import RecordingProcessingDispatcher
from tests.integration.test_company_postgresql import make_company
from tests.integration.test_sec_capture_postgresql import BODY, SyntheticHtml
from tests.integration.test_sec_confirmation_postgresql import workspace
from tests.integration.test_sec_sources_postgresql import retained, service, start
from tests.unit.test_sec_capture import SyntheticDownloader
from tests.unit.test_sec_filing_service import SELECTION

NEW = SecGroupChoice(cik=SELECTION.cik, name="Example", ticker="EX", company_id=None)
PAGE = SecCompanyPage(
    total=1,
    items=(
        SecCompany(
            cik=SELECTION.cik,
            name="Example Inc.",
            listings=(SecListing(ticker="EX", exchange=None),),
        ),
    ),
)


def manifest(choice: SecGroupChoice) -> SecImportRequest:
    return SecImportRequest(request_id=uuid4(), selections=(SELECTION,), company_groups=(choice,))


def test_review_and_replay_are_scoped(integration_database_engine: Engine) -> None:
    engine = integration_database_engine
    first, other = workspace(engine), workspace(engine)
    sessions = create_session_factory(engine)
    groups = SecGroupReader(sessions)
    admission = ConfirmSecImportService(create_sec_admission_factory(sessions))
    assert not groups.preview(first, PAGE).items[0].suggestions
    request = SecImportRequest.from_body(manifest(NEW).model_dump_json().encode())
    job = admission.confirm(first, request)
    assert admission.confirm(first, request) == job
    saved = groups.preview(first, PAGE).items[0].saved_group
    assert saved and saved.company_id and saved.name == "Example"
    assert groups.preview(other, PAGE).items[0].saved_group is None
    with pytest.raises(SecImportConflictError):
        admission.confirm(other, manifest(saved))
    with pytest.raises(SecImportConflictError):
        admission.confirm(first, request.model_copy(update={"company_groups": (saved,)}))
    with pytest.raises(SecImportConflictError):
        admission.confirm(first, manifest(NEW))
    with pytest.raises(ValidationError):
        manifest(NEW.model_copy(update={"cik": "0000000011"}))
    assert admission.confirm(first, manifest(saved)) != job
    with sessions() as session:
        assert session.scalars(
            select(CompanyRow.id).where(CompanyRow.workspace_id == first.workspace_id)
        ).all() == [saved.company_id]


def test_reviewed_company_names_the_existing_report(integration_database_engine: Engine) -> None:
    engine = integration_database_engine
    archive = retained(engine)
    ctx = archive.context
    sessions = create_session_factory(engine)
    reader = SecGroupReader(sessions)
    company = make_company(ctx, "Example").model_copy(update={"ticker": "EX"})
    with sessions.begin() as s:
        s.add(CompanyRow.from_domain(company))
    (choice,) = reader.preview(ctx, PAGE).items[0].suggestions
    assert choice.company_id == company.id
    ConfirmSecImportService(create_sec_admission_factory(sessions)).confirm(ctx, manifest(choice))
    claims = service(engine)
    assert isinstance(claims.reserve(ctx, start(engine, ctx)), SecSourceReuse)
    # Model a primary 8-K with no publication date assumption.
    with sessions.begin() as s:
        s.execute(
            update(SecDocumentSourceRow)
            .where(SecDocumentSourceRow.workspace_id == ctx.workspace_id)
            .values(document_type="8-K")
        )
        s.execute(
            update(SecSourceIssuerRow)
            .where(SecSourceIssuerRow.workspace_id == ctx.workspace_id)
            .values(
                form="8-K",
                filing_date=date(2026, 12, 7),
                acceptance_datetime=datetime(2026, 12, 7, 21, 32, tzinfo=UTC),
            )
        )
    catalog = PostgresDocumentCatalogReader(sessions)
    (document,) = catalog.list_current_documents(
        ctx, DocumentListQuery(company_id=company.id)
    ).items
    assert document.title == "EX · 2026-12-07 · Current Report · 8-K"
    assert document.sec_title is None
    assert document.sec_sidebar_title == "8-K · 2026-12-07"
    assert document.sec_dates is not None
    assert document.sec_dates.filing_date == date(2026, 12, 7)
    assert document.sec_dates.acceptance_datetime == datetime(2026, 12, 7, 21, 32, tzinfo=UTC)
    assert document.published_at == archive.version.published_at
    assert document.available_at == archive.version.available_at
    with sessions() as s:
        assert (
            s.scalar(
                select(DocumentVersionRow.title).where(DocumentVersionRow.id == archive.version.id)
            )
            == archive.version.title
        )
        (hit,) = PostgresArchiveSearchReader(sessions)._find_documents(
            s, ctx, RetrievalFilters(), "Current Report"
        )
        assert hit.title == document.title
    # People see the ticker and the filing date. Models keep the title by form and month.
    former = "Example Current Report 2026-12"
    with sessions.begin() as s:
        s.execute(
            update(SecDocumentSourceRow)
            .where(SecDocumentSourceRow.workspace_id == ctx.workspace_id)
            .values(title="Q3 2026 Results", title_rules=SEC_TITLE_RULES)
        )
    (named,) = catalog.list_current_documents(ctx, DocumentListQuery()).items
    assert named.title == "EX · 2026-12-07 · Q3 2026 Results · 8-K"
    assert named.sec_title == "Q3 2026 Results"
    assert named.sec_sidebar_title == document.sec_sidebar_title
    with sessions() as s:
        assert s.execute(
            select(original_title(), graded_title(), display_title()).where(
                DocumentVersionRow.id == archive.version.id
            )
        ).one() == (former, former, named.title)
        # The preview of the command names a filing before its title is stored.
        merger = literal("Merger", String())
        assert (
            s.execute(
                select(display_title(merger)).where(DocumentVersionRow.id == archive.version.id)
            ).scalar_one()
            == "EX · 2026-12-07 · Merger · 8-K"
        )
        for term in ("q3 2026 results", "Current Report 2026-12"):
            (hit,) = PostgresArchiveSearchReader(sessions)._find_documents(
                s, ctx, RetrievalFilters(), term
            )
            assert hit.title == named.title
    # An exhibit also names its type. A company without a ticker appears with its name.
    with sessions.begin() as s:
        s.execute(
            update(CompanyRow)
            .where(CompanyRow.workspace_id == ctx.workspace_id, CompanyRow.id == company.id)
            .values(ticker=None)
        )
        s.execute(
            update(SecDocumentSourceRow)
            .where(SecDocumentSourceRow.workspace_id == ctx.workspace_id)
            .values(title="Merger", document_type="EX-99.1")
        )
    (named,) = catalog.list_current_documents(ctx, DocumentListQuery()).items
    assert named.title == "Example · 2026-12-07 · Merger · 8-K · EX-99.1"
    create_document_company_service(sessions).replace(
        ctx,
        archive.document.id,
        ReplaceDocumentCompaniesCommand(
            expected_document_version_id=archive.version.id, expected_revision=1, company_ids=()
        ),
    )
    assert (
        catalog.list_current_documents(ctx, DocumentListQuery()).items[0].title
        == archive.version.title
    )


def test_joint_filing_dates_are_independent_of_title_and_conflicts(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    archive = retained(engine)
    ctx = archive.context
    sessions = create_session_factory(engine)
    catalog = PostgresDocumentCatalogReader(sessions)
    work = start(engine, ctx, "0000000043")
    assert isinstance(service(engine).reserve(ctx, work), SecSourceReuse)
    with sessions.begin() as s:
        s.execute(
            update(DocumentRow)
            .where(DocumentRow.workspace_id == ctx.workspace_id)
            .values(display_name="My report")
        )
        s.execute(
            update(SecDocumentSourceRow)
            .where(SecDocumentSourceRow.workspace_id == ctx.workspace_id)
            .values(title="Q3 2026 Results", title_rules=SEC_TITLE_RULES)
        )
        s.execute(
            update(SecSourceIssuerRow)
            .where(SecSourceIssuerRow.workspace_id == ctx.workspace_id)
            .values(acceptance_datetime=datetime(2026, 7, 1, 21, 32, tzinfo=UTC))
        )
    (item,) = catalog.list_current_documents(ctx, DocumentListQuery()).items
    assert item.title == "My report"
    assert item.sec_sidebar_title is None and item.sec_title is None
    assert item.sec_dates and item.sec_dates.filing_date == SELECTION.filing_date
    assert item.sec_dates.acceptance_datetime == datetime(2026, 7, 1, 21, 32, tzinfo=UTC)
    with sessions.begin() as s:
        s.execute(
            update(SecSourceIssuerRow)
            .where(
                SecSourceIssuerRow.workspace_id == ctx.workspace_id,
                SecSourceIssuerRow.cik == "0000000043",
            )
            .values(acceptance_datetime=datetime(2026, 7, 2, 21, 32, tzinfo=UTC))
        )
    (item,) = catalog.list_current_documents(ctx, DocumentListQuery()).items
    assert item.sec_dates and item.sec_dates.filing_date == SELECTION.filing_date
    assert item.sec_dates.acceptance_datetime is None


def test_new_html_uses_saved_group_and_respects_removal(
    integration_database_engine: Engine, tmp_path: Path
) -> None:
    engine = integration_database_engine
    ctx = workspace(engine)
    sessions = create_session_factory(engine)
    ConfirmSecImportService(create_sec_admission_factory(sessions)).confirm(ctx, manifest(NEW))
    claims = service(engine)
    claim = claims.reserve(ctx, start(engine, ctx, html=True))
    assert isinstance(claim, SecSourceClaim)
    stager = SyntheticHtml()
    archive = CaptureDocumentService(
        object_storage=LocalObjectStorage(tmp_path / "objects"),
        unit_of_work_factory=create_capture_unit_of_work_factory(sessions),
        max_upload_bytes=4096,
        processing_dispatcher=RecordingProcessingDispatcher(),
    )
    result = SecArchiveCapture(
        sessions, SyntheticDownloader(BODY), archive, stager=stager, admitter=stager
    ).capture(ctx, claim, execution_deadline=monotonic() + 60)
    catalog = PostgresDocumentCatalogReader(sessions, include_sec_html=True)
    (doc,) = catalog.list_current_documents(ctx, DocumentListQuery()).items
    assert doc.title.startswith(f"EX · {SELECTION.filing_date} · ")
    assert doc.title.endswith(" · EX-99.2")
    assert doc.companies[0].ticker == "EX"
    assert doc.sec_dates and doc.sec_dates.filing_date == SELECTION.filing_date
    assert doc.sec_dates.acceptance_datetime == claim.work.resolved.filing.acceptance_datetime
    assert doc.published_at is None and doc.available_at is None
    assignments = create_document_company_service(sessions)
    assignments.replace(
        ctx,
        result.document_id,
        ReplaceDocumentCompaniesCommand(
            expected_document_version_id=result.document_version_id,
            expected_revision=1,
            company_ids=(),
        ),
    )
    assert isinstance(claims.reserve(ctx, start(engine, ctx, html=True)), SecSourceReuse)
    assert not assignments.get(ctx, result.document_id).companies
