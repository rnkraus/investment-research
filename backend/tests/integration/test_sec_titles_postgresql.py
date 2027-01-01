"""Short titles of SEC documents are stored with the text and can be added later."""

from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.sec_extraction import SecHtmlExtractionService
from investment_research.infrastructure.database.sec_titles import PostgresSecTitleStore
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.modules.companies.persistence import CompanyRow
from investment_research.modules.documents.persistence import DocumentCompanyRow
from investment_research.modules.processing.domain import ChunkSet
from investment_research.modules.processing.persistence import ChunkSetRow, ProcessingRunRow
from investment_research.modules.sec.persistence import SecDocumentSourceRow, SecSourceIssuerRow
from investment_research.modules.sec.titles import SEC_TITLE_RULES
from tests.integration.test_company_postgresql import make_company
from tests.integration.test_sec_confirmation_postgresql import workspace
from tests.integration.test_sec_html_extraction_postgresql import RestrictedParser, _capture

RESULTS = "<p>Example Reports Third Quarter 2026 Results</p>"


def _stored(engine: Engine, document_id: UUID) -> tuple[str | None, str | None]:
    source = SecDocumentSourceRow
    with Session(engine) as db:
        return (
            db.execute(
                select(source.title, source.title_rules).where(source.document_id == document_id)
            )
            .tuples()
            .one()
        )


def _activate(engine: Engine, run_id: UUID) -> None:
    with Session(engine) as db, db.begin():
        row = db.get(ProcessingRunRow, run_id)
        assert row is not None
        run = row.to_domain()
        db.add(
            ChunkSetRow.from_domain(
                ChunkSet(
                    id=uuid4(),
                    workspace_id=run.workspace_id,
                    processing_run_id=run.id,
                    document_version_id=run.document_version_id,
                    chunker_version=run.chunker_version,
                    chunking_config_version=run.chunking_config_version,
                    lexical_config_version=run.lexical_config_version,
                    is_active=True,
                    created_at=datetime.now(UTC),
                )
            )
        )


def test_import_stores_the_title_and_the_command_adds_it_later(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = integration_database_engine
    context, captured, _, storage, _ = _capture(
        engine, tmp_path, monkeypatch, "success", paragraphs=RESULTS
    )
    sessions = create_session_factory(engine)
    store = PostgresSecTitleStore(sessions)
    document = captured.document_id
    SecHtmlExtractionService(sessions, storage, RestrictedParser()).extract(
        context, captured.processing_run_id
    )
    assert _stored(engine, document) == ("Q3 2026 Results", SEC_TITLE_RULES)
    _activate(engine, captured.processing_run_id)
    assert store.preview(context) == ()

    # An earlier import has no title.
    with Session(engine) as db, db.begin():
        db.execute(
            update(SecDocumentSourceRow)
            .where(SecDocumentSourceRow.document_id == document)
            .values(title=None, title_rules=None)
        )
    (change,) = store.preview(context)
    assert (change.document_id, change.title) == (document, "Q3 2026 Results")
    assert change.shown
    assert _stored(engine, document) == (None, None)
    assert store.apply(workspace(engine)) == ()
    assert _stored(engine, document) == (None, None)
    assert store.apply(context) == (change,)
    assert _stored(engine, document) == ("Q3 2026 Results", SEC_TITLE_RULES)
    assert store.apply(context) == ()


def test_a_headline_loses_the_name_of_the_linked_company(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = integration_database_engine
    release = "<p>FOR IMMEDIATE RELEASE</p><p>Example Grove Opens a New Site</p>"
    context, captured, _, storage, _ = _capture(
        engine, tmp_path, monkeypatch, "success", paragraphs=release
    )
    company = make_company(context, "Example Grove Inc.")
    with Session(engine) as db, db.begin():
        db.add(CompanyRow.from_domain(company))
        db.flush()
        db.add(
            DocumentCompanyRow(
                workspace_id=context.workspace_id,
                document_id=captured.document_id,
                company_id=company.id,
                reviewed_by=context.user_id,
                reviewed_at=datetime.now(UTC),
            )
        )
    SecHtmlExtractionService(create_session_factory(engine), storage, RestrictedParser()).extract(
        context, captured.processing_run_id
    )
    assert _stored(engine, captured.document_id)[0] == "Opens a New Site"


@pytest.mark.parametrize(
    ("paragraphs", "expected"),
    [
        ("", "Quarterly Report · quarter ended Sep 30, 2026"),
        ("<p>Nine months ended</p>" * 9, "Q3 2026 Quarterly Report"),
    ],
)
def test_a_report_uses_the_period_of_the_filing_data(
    integration_database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    paragraphs: str,
    expected: str,
) -> None:
    engine = integration_database_engine
    context, captured, _, storage, _ = _capture(
        engine, tmp_path, monkeypatch, "success", quarterly=True, paragraphs=paragraphs
    )
    issuer = SecSourceIssuerRow
    with Session(engine) as db, db.begin():
        db.execute(
            update(issuer)
            .where(issuer.workspace_id == context.workspace_id)
            .values(report_date=date(2026, 9, 30))
        )
    sessions = create_session_factory(engine)
    SecHtmlExtractionService(sessions, storage, RestrictedParser()).extract(
        context, captured.processing_run_id
    )
    title, _ = _stored(engine, captured.document_id)
    assert title == expected
    # The command reads the same text again and finds nothing to change.
    _activate(engine, captured.processing_run_id)
    assert PostgresSecTitleStore(sessions).preview(context) == ()


def test_text_that_waits_for_a_review_gives_no_title(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = integration_database_engine
    context, captured, _, storage, _ = _capture(
        engine, tmp_path, monkeypatch, "review", paragraphs=RESULTS
    )
    SecHtmlExtractionService(create_session_factory(engine), storage, RestrictedParser()).extract(
        context, captured.processing_run_id
    )
    assert _stored(engine, captured.document_id) == (None, None)


@pytest.mark.parametrize(
    "values", [{"title": "Results"}, {"title_rules": "v1"}, {"title": " ", "title_rules": "v1"}]
)
def test_database_rejects_an_incomplete_title(
    integration_database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    values: dict[str, str],
) -> None:
    engine = integration_database_engine
    _, captured, _, _, _ = _capture(engine, tmp_path, monkeypatch, "success")
    with pytest.raises(IntegrityError), Session(engine) as db, db.begin():
        db.execute(
            update(SecDocumentSourceRow)
            .where(SecDocumentSourceRow.document_id == captured.document_id)
            .values(**values)
        )
