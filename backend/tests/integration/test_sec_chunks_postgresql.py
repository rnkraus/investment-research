"""Transactional HTML publication, relational fences and replay."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, delete, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from investment_research.infrastructure.database import sec_chunks
from investment_research.infrastructure.database.document_deletion import (
    create_document_deletion_unit_of_work_factory,
)
from investment_research.infrastructure.database.sec_chunks import publish_html_chunks
from investment_research.infrastructure.database.sec_extraction import SecHtmlExtractionService
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.modules.documents.deletion import (
    PurgeDocumentService,
    RequestDocumentDeletionService,
)
from investment_research.modules.documents.deletion_contracts import DeleteDocumentsCommand
from investment_research.modules.processing.domain import ProcessingRun
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ChunkSourceRangeRow,
    ProcessingRunRow,
)
from investment_research.modules.sec.sources import SecSourceUnavailableError
from tests.integration.factories import make_research_source, persist_research_source
from tests.integration.test_company_migration_postgresql import (
    company_migration_database as company_migration_database,
)
from tests.integration.test_sec_confirmation_postgresql import workspace
from tests.integration.test_sec_html_extraction_postgresql import (
    RestrictedParser,
    _capture,
)


@pytest.mark.parametrize("case", ["success", "review", "indent", "rollback", "reprocess", "stale"])
def test_publication(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    engine = integration_database_engine
    context, capture, _, storage, _ = _capture(engine, tmp_path, monkeypatch, case)
    sessions = create_session_factory(engine)
    service = SecHtmlExtractionService(sessions, storage, RestrictedParser())
    run = capture.processing_run_id
    service.extract(context, run)
    with pytest.raises(SecSourceUnavailableError):
        publish_html_chunks(service, workspace(engine), run)
    if case == "review":
        assert publish_html_chunks(service, context, run) is None
        with Session(engine) as db:
            assert (
                db.scalar(select(ChunkSetRow).where(ChunkSetRow.processing_run_id == run)) is None
            )
        return
    if case == "stale":
        with sessions.begin() as db:
            row = db.get(ProcessingRunRow, run)
            assert row
            now = row.created_at
            row.apply_state(
                row.to_domain().claim_for_processing(
                    lease_id=uuid4(),
                    claimed_at=now,
                    lease_expires_at=now + timedelta(microseconds=1),
                    maximum_attempts=3,
                )
            )
        with pytest.raises(SecSourceUnavailableError):
            publish_html_chunks(service, context, run)
        return
    if case == "rollback":
        with monkeypatch.context() as patch:

            def fail(*args: object) -> None:
                raise RuntimeError("interrupted")

            patch.setattr(sec_chunks, "_verify", fail)
            with pytest.raises(RuntimeError, match="interrupted"):
                publish_html_chunks(service, context, run)
        with Session(engine) as db:
            assert (
                db.scalar(select(ChunkSetRow).where(ChunkSetRow.processing_run_id == run)) is None
            )
            assert (
                db.scalar(select(ProcessingRunRow.state).where(ProcessingRunRow.id == run))
                == "CAPTURED"
            )
    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lambda _: publish_html_chunks(service, context, run), range(2))
    assert first and first == second
    with Session(engine) as db:
        rows = db.scalars(
            select(ChunkSourceRangeRow).where(ChunkSourceRangeRow.chunk_set_id == first)
        ).all()
        assert len(rows) == (1 if case == "indent" else 2)
        assert (
            db.scalar(select(ProcessingRunRow.state).where(ProcessingRunRow.id == run))
            == "LEXICAL_READY"
        )
        values = {c.name: getattr(rows[0], c.name) for c in ChunkSourceRangeRow.__table__.columns}
        changes: list[dict[str, object]] = [
            dict(ordinal=64),
            dict(ordinal=-1),
            dict(chunk_end=0),
            dict(chunk_end=4001),
            *(
                dict[str, object]({key: uuid4()})
                for key in (
                    "workspace_id",
                    "processing_run_id",
                    "document_version_id",
                    "chunk_set_id",
                    "chunk_id",
                    "structure_block_id",
                )
            ),
        ]
        for change in changes:
            with pytest.raises(IntegrityError), db.begin_nested():
                db.execute(
                    update(ChunkSourceRangeRow)
                    .where(ChunkSourceRangeRow.chunk_id == rows[0].chunk_id)
                    .values(**change)
                )
        with pytest.raises(IntegrityError), db.begin_nested():
            db.execute(insert(ChunkSourceRangeRow), [values | dict(ordinal=1)])
    if case == "reprocess":
        successor = uuid4()
        with sessions.begin() as db:
            previous = db.get(ProcessingRunRow, run)
            assert previous
            data = previous.to_domain().model_dump()
            data.update(
                id=successor,
                created_at=datetime.now(UTC),
                state="CAPTURED",
                started_at=None,
                completed_at=None,
                attempt_count=0,
            )

            db.add(ProcessingRunRow.from_domain(ProcessingRun.model_validate(data)))
        service.extract(context, successor)
        assert publish_html_chunks(service, context, successor) != first
        with pytest.raises(SecSourceUnavailableError):
            publish_html_chunks(service, context, run)
        with Session(engine) as db:
            assert db.scalar(select(ChunkSetRow.is_active).where(ChunkSetRow.id == first)) is False
    if case == "success":
        with sessions.begin() as db:
            db.execute(
                delete(ChunkSourceRangeRow).where(
                    ChunkSourceRangeRow.chunk_id == values["chunk_id"]
                )
            )
        with pytest.raises(SecSourceUnavailableError):
            publish_html_chunks(service, context, run)
    deletion = create_document_deletion_unit_of_work_factory(sessions)
    RequestDocumentDeletionService(deletion).request(
        context, DeleteDocumentsCommand(document_ids=(capture.document_id,))
    )
    with pytest.raises(SecSourceUnavailableError):
        publish_html_chunks(service, context, run)
    PurgeDocumentService(deletion, storage).purge(context, capture.document_id)
    with Session(engine) as db:
        for cls in (ChunkRow, ChunkSourceRangeRow):
            assert (
                db.scalar(select(cls).where(cls.document_version_id == capture.document_version_id))
                is None
            )


def test_mapping_migration(
    company_migration_database: tuple[Engine, Config],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, config = company_migration_database
    command.upgrade(config, "0038_html_evidence")
    legacy = make_research_source()
    persist_research_source(engine, legacy)
    with Session(engine) as db:
        before = db.execute(select(ChunkRow.id, ChunkRow.text)).all()
        assert before
    command.upgrade(config, "head")
    with Session(engine) as db:
        assert db.execute(select(ChunkRow.id, ChunkRow.text)).all() == before
        assert db.scalar(select(ChunkSourceRangeRow)) is None
    context, capture, _, storage, _ = _capture(engine, tmp_path, monkeypatch, "success")
    service = SecHtmlExtractionService(create_session_factory(engine), storage, RestrictedParser())
    service.extract(context, capture.processing_run_id)
    key = publish_html_chunks(service, context, capture.processing_run_id)
    with pytest.raises(IntegrityError):
        command.downgrade(config, "0038_html_evidence")
    assert publish_html_chunks(service, context, capture.processing_run_id) == key


def test_footer_kept_across_reading_pages_but_not_in_index(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from investment_research.infrastructure.database.sec_extraction import ExtractionSummary
    from investment_research.infrastructure.evidence import sec_reading
    from investment_research.modules.sec.persistence import SecHtmlExtractionRow

    engine = integration_database_engine
    context, capture, _, storage, _ = _capture(engine, tmp_path, monkeypatch, "footer")
    service = SecHtmlExtractionService(create_session_factory(engine), storage, RestrictedParser())
    run = capture.processing_run_id
    service.extract(context, run)
    batch = publish_html_chunks(service, context, run)
    assert batch
    monkeypatch.setattr(sec_reading, "PAGE_SIZE", 2)
    with Session(engine) as db:
        chunks = db.scalars(
            select(ChunkRow.text).where(ChunkRow.chunk_set_id == batch).order_by(ChunkRow.ordinal)
        ).all()
        assert chunks == ["Revenue & profit", "12%"]
        record = db.get(SecHtmlExtractionRow, (context.workspace_id, run))
        assert record
        summary = ExtractionSummary.from_record(record)
        assert [entry["section_v3"] for entry in record.block_manifest] == [
            None,
            "about",
            "about",
            None,
        ]
        pages = [sec_reading.read_page(db, record, summary, i) for i in range(2)]
        assert [page.standard_ordinals for page in pages] == [frozenset({1}), frozenset({2})]
        assert [
            b.text for page in pages for b in page.blocks if b.ordinal in page.standard_ordinals
        ] == ["About Example", "Example develops systems."]
