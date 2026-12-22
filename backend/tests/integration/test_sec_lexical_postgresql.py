"""Private HTML search through real capture, extraction, publication and deletion."""

from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import Engine, delete, update
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.document_deletion import (
    create_document_deletion_unit_of_work_factory,
)
from investment_research.infrastructure.database.sec_chunks import publish_html_chunks
from investment_research.infrastructure.database.sec_extraction import SecHtmlExtractionService
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.infrastructure.search.postgresql import PostgresLexicalSearch
from investment_research.infrastructure.search.sec_lexical import SecLexicalProbe
from investment_research.modules.documents.deletion import RequestDocumentDeletionService
from investment_research.modules.documents.deletion_contracts import DeleteDocumentsCommand
from investment_research.modules.documents.domain import DocumentVersion, SourceLocatorKind
from investment_research.modules.documents.persistence import DocumentRow, DocumentVersionRow
from investment_research.modules.processing.application import M0_0_PROCESSING_PROFILE
from investment_research.modules.processing.persistence import (
    ChunkSetRow,
    ChunkSourceRangeRow,
    ProcessingRunRow,
)
from investment_research.modules.search.contracts import LexicalSearchQuery, LexicalSearchStrategy
from investment_research.modules.search.domain import RetrievalFilters
from investment_research.modules.sec.html_extraction import PREVIOUS_RUN_PARSER
from investment_research.modules.sec.sources import SecSourceUnavailableError
from tests.integration.test_sec_confirmation_postgresql import workspace
from tests.integration.test_sec_html_extraction_postgresql import RestrictedParser, _capture


@pytest.mark.parametrize("strategy", ["websearch", "plain_or", "weighted_or"])
@pytest.mark.parametrize("known_dates", [False, True])
def test_scoped_sec_search(
    integration_database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    strategy: LexicalSearchStrategy,
    known_dates: bool,
) -> None:
    engine = integration_database_engine
    # Real SEC capture leaves both times unknown. Also exercise known dates at insert.
    make_version = DocumentVersionRow.from_domain

    def dated_version(version: DocumentVersion) -> DocumentVersionRow:
        row = make_version(version)
        row.available_at = row.captured_at - timedelta(days=2)
        row.published_at = row.captured_at - timedelta(days=3)
        return row

    with monkeypatch.context() as patch:
        if known_dates:
            patch.setattr(DocumentVersionRow, "from_domain", staticmethod(dated_version))
        context, capture, _, storage, _ = _capture(engine, tmp_path, monkeypatch, "lexical")
    sessions = create_session_factory(engine)
    service = SecHtmlExtractionService(sessions, storage, RestrictedParser())
    run = capture.processing_run_id
    service.extract(context, run)
    query = LexicalSearchQuery(
        normalized_query="margins",
        filters=RetrievalFilters(),
        lexical_config_version=M0_0_PROCESSING_PROFILE.lexical_config_version,
        lexical_strategy=strategy,
        candidate_limit=1,
    )
    with Session(engine) as db:
        assert not SecLexicalProbe(db).search(context, query)
    batch = publish_html_chunks(service, context, run)
    assert batch
    foreign = workspace(engine)
    with Session(engine) as db:
        probe = SecLexicalProbe(db)
        assert not PostgresLexicalSearch(db).search(context, query)
        assert not probe.search(foreign, query)
        assert not probe.search(
            context, query.model_copy(update={"lexical_config_version": "other"})
        )
        assert not probe.search(context, query.model_copy(update={"normalized_query": "omitted"}))
        (hit,) = probe.search(context, query)
        assert hit.source_locator_kind == SourceLocatorKind.HTML_BLOCK
        assert hit.text == "Revenue & profit\n📊 Operating margins grew."
        assert hit.document_id == capture.document_id
        assert hit.document_version_id == capture.document_version_id
        assert (
            probe.search(context, query.model_copy(update={"normalized_query": "12"}))[0].text
            == "12%"
        )

        execution = db.get(ProcessingRunRow, run)
        assert execution
        execution.parser_version = PREVIOUS_RUN_PARSER
        db.flush()
        assert not probe.search(context, query)
        db.rollback()
        assert probe.search(context, query) == (hit,)

        def matches(filters: RetrievalFilters) -> bool:
            return bool(probe.search(context, query.model_copy(update={"filters": filters})))

        assert matches(RetrievalFilters(document_ids=(capture.document_id,)))
        assert not matches(RetrievalFilters(document_ids=(uuid4(),)))
        assert not matches(RetrievalFilters(company_ids=(uuid4(),)))
        assert not matches(RetrievalFilters(source_authors=("Unknown Author",)))
        version = db.get(DocumentVersionRow, capture.document_version_id)
        assert version
        captured = version.captured_at
        available = captured - timedelta(days=2)
        published = available - timedelta(days=1)
        tick = timedelta(microseconds=1)
        if not known_dates:
            assert not matches(RetrievalFilters(available_at_cutoff=captured))
            assert not matches(RetrievalFilters(published_from=published.date()))
        else:
            assert matches(
                RetrievalFilters(available_at_cutoff=available, captured_at_cutoff=captured)
            )
            assert not matches(RetrievalFilters(available_at_cutoff=available - tick))
            assert not matches(
                RetrievalFilters(available_at_cutoff=available, captured_at_cutoff=captured - tick)
            )
            assert matches(
                RetrievalFilters(published_from=published.date(), published_to=published.date())
            )
            assert not matches(RetrievalFilters(published_to=published.date() - timedelta(days=1)))
            assert not matches(RetrievalFilters(published_from=available.date()))
        successor = DocumentVersionRow.from_domain(
            version.to_domain().model_copy(update={"id": uuid4(), "version_number": 2})
        )
        db.add(successor)
        db.flush()
        db.execute(
            update(DocumentRow)
            .where(DocumentRow.id == capture.document_id)
            .values(current_version_id=successor.id)
        )
        assert not probe.search(context, query)
        db.rollback()
        db.execute(update(ChunkSetRow).where(ChunkSetRow.id == batch).values(is_active=False))
        assert not probe.search(context, query)
        db.rollback()
        db.execute(
            update(ChunkSourceRangeRow)
            .where(ChunkSourceRangeRow.chunk_id == hit.chunk_id, ChunkSourceRangeRow.ordinal == 1)
            .values(chunk_end=len(hit.text) - 1)
        )
        with pytest.raises(SecSourceUnavailableError):
            probe.search(context, query)
        db.rollback()
        for ordinal in (0, 1):
            db.execute(
                delete(ChunkSourceRangeRow).where(
                    ChunkSourceRangeRow.chunk_id == hit.chunk_id,
                    ChunkSourceRangeRow.ordinal == ordinal,
                )
            )
            with pytest.raises(SecSourceUnavailableError):
                probe.search(context, query)
            db.rollback()
        assert probe.search(context, query) == (hit,)
    RequestDocumentDeletionService(create_document_deletion_unit_of_work_factory(sessions)).request(
        context, DeleteDocumentsCommand(document_ids=(capture.document_id,))
    )
    with Session(engine) as db:
        assert not SecLexicalProbe(db).search(context, query)
