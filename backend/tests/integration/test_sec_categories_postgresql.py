"""Automatic SEC categories never replace a choice of the owner."""

from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.document_category import (
    PostgresDocumentCategoryWriter,
)
from investment_research.infrastructure.database.sec_categories import PostgresSecCategoryStore
from investment_research.infrastructure.database.sec_extraction import SecHtmlExtractionService
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.modules.documents.domain import DocumentCategory
from investment_research.modules.documents.persistence import DocumentRow
from investment_research.modules.processing.domain import ChunkSet
from investment_research.modules.processing.persistence import ChunkSetRow, ProcessingRunRow
from tests.integration.test_sec_confirmation_postgresql import workspace
from tests.integration.test_sec_html_extraction_postgresql import RestrictedParser, _capture

EARNINGS = "<p>Example Reports Third Quarter 2026 Results</p>"
PRESS = "<p>Example today announced a new site.</p>"


def _category(engine: Engine, document_id: UUID) -> str | None:
    with Session(engine) as db:
        return db.scalar(select(DocumentRow.document_type).where(DocumentRow.id == document_id))


def test_exhibit_gets_its_category_with_the_first_text_only(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = integration_database_engine
    context, captured, _, storage, _ = _capture(
        engine, tmp_path, monkeypatch, "success", paragraphs=EARNINGS
    )
    sessions = create_session_factory(engine)
    extract = SecHtmlExtractionService(sessions, storage, RestrictedParser()).extract
    document = captured.document_id
    assert _category(engine, document) == DocumentCategory.REGULATORY_FILING
    extract(context, captured.processing_run_id)
    assert _category(engine, document) == DocumentCategory.EARNINGS_BRIEF

    # The owner picks the same value that an import starts with. A new run must keep it.
    writer = PostgresDocumentCategoryWriter(sessions)
    assert writer.replace(context, document, DocumentCategory.REGULATORY_FILING)
    repeated = uuid4()
    with Session(engine) as db, db.begin():
        previous = db.get(ProcessingRunRow, captured.processing_run_id)
        assert previous is not None
        db.add(
            ProcessingRunRow.from_domain(
                previous.to_domain().model_copy(
                    update={"id": repeated, "created_at": datetime.now(UTC)}
                )
            )
        )
    extract(context, repeated)
    assert _category(engine, document) == DocumentCategory.REGULATORY_FILING


def test_choice_before_the_first_text_is_kept(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = integration_database_engine
    context, captured, _, storage, _ = _capture(
        engine, tmp_path, monkeypatch, "success", paragraphs=EARNINGS
    )
    sessions = create_session_factory(engine)
    writer = PostgresDocumentCategoryWriter(sessions)
    assert writer.replace(context, captured.document_id, DocumentCategory.NEWS_COMMENTARY)
    SecHtmlExtractionService(sessions, storage, RestrictedParser()).extract(
        context, captured.processing_run_id
    )
    assert _category(engine, captured.document_id) == DocumentCategory.NEWS_COMMENTARY


def test_report_form_decides_at_capture(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = integration_database_engine
    context, captured, _, storage, _ = _capture(
        engine, tmp_path, monkeypatch, "success", quarterly=True, paragraphs=PRESS
    )
    assert _category(engine, captured.document_id) == DocumentCategory.QUARTERLY_REPORT
    SecHtmlExtractionService(create_session_factory(engine), storage, RestrictedParser()).extract(
        context, captured.processing_run_id
    )
    assert _category(engine, captured.document_id) == DocumentCategory.QUARTERLY_REPORT


def test_command_sorts_only_documents_with_the_earlier_default(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = integration_database_engine
    context, captured, _, storage, _ = _capture(
        engine, tmp_path, monkeypatch, "success", paragraphs=PRESS
    )
    sessions = create_session_factory(engine)
    SecHtmlExtractionService(sessions, storage, RestrictedParser()).extract(
        context, captured.processing_run_id
    )
    with Session(engine) as db, db.begin():
        row = db.get(ProcessingRunRow, captured.processing_run_id)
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
    store = PostgresSecCategoryStore(sessions)
    writer = PostgresDocumentCategoryWriter(sessions)
    document = captured.document_id

    assert store.preview(context) == ()
    assert writer.replace(context, document, DocumentCategory.EARNINGS_BRIEF)
    (change,) = store.preview(context)
    assert (change.document_id, change.category) == (document, DocumentCategory.PRESS_RELEASE)
    assert change.title
    assert _category(engine, document) == DocumentCategory.EARNINGS_BRIEF

    other = workspace(engine)
    assert store.apply(other) == () and store.restore_legacy(other) == 0
    assert store.apply(context) == (change,)
    assert _category(engine, document) == DocumentCategory.PRESS_RELEASE
    assert store.apply(context) == ()

    assert store.restore_legacy(context) == 1
    assert _category(engine, document) == DocumentCategory.EARNINGS_BRIEF
    assert writer.replace(context, document, DocumentCategory.TRANSCRIPT)
    assert store.restore_legacy(context) == 0
    assert _category(engine, document) == DocumentCategory.TRANSCRIPT
