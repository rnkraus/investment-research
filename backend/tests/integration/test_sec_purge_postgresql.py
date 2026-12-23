"""Permanent SEC deletion with real scoped rows, worker leases and local originals."""

from datetime import datetime
from pathlib import Path
from time import monotonic
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from investment_research.infrastructure.database import document_deletion
from investment_research.infrastructure.database.document_deletion import (
    create_document_deletion_unit_of_work_factory,
)
from investment_research.infrastructure.database.outbox_unit_of_work import (
    create_outbox_delivery_unit_of_work_factory,
)
from investment_research.infrastructure.database.sec_admission import create_sec_admission_factory
from investment_research.infrastructure.database.sec_capture import SecArchiveCapture
from investment_research.infrastructure.database.sec_execution import PostgresFilingExecution
from investment_research.infrastructure.database.sec_purge import purge_sec_sources
from investment_research.infrastructure.database.sec_status import PostgresSecImportMonitor
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.infrastructure.database.unit_of_work import (
    create_capture_unit_of_work_factory,
)
from investment_research.infrastructure.object_storage.local import LocalObjectStorage
from investment_research.modules.delivery.application import DrainOutboxService
from investment_research.modules.delivery.domain import OutboxKind, OutboxState
from investment_research.modules.delivery.persistence import OutboxEventRow
from investment_research.modules.documents.application import CaptureDocumentService
from investment_research.modules.documents.deletion import (
    PurgeDocumentService,
    RequestDocumentDeletionService,
)
from investment_research.modules.documents.deletion_contracts import (
    DeleteDocumentsCommand,
    DocumentDeletionState,
)
from investment_research.modules.documents.domain import DocumentCategory
from investment_research.modules.sec.confirmation import (
    ConfirmSecImportService,
    SecImportConflictError,
)
from investment_research.modules.sec.import_contracts import SecImportRequest, SecImportRetry
from investment_research.modules.sec.import_status import (
    SecImportNotFoundError,
    SecImportRetryError,
    SecImportStatusService,
)
from investment_research.modules.sec.persistence import (
    SecDocumentSourceRow,
    SecImportFilingRow,
    SecImportItemRow,
    SecImportJobRow,
    SecImportTombstoneRow,
    SecSourceIssuerRow,
)
from investment_research.modules.sec.sources import (
    SecSourceClaim,
    SecSourceReuse,
    SecSourceUnavailableError,
    SecSourceWork,
)
from tests.fakes import RecordingProcessingDispatcher
from tests.integration.test_sec_capture_postgresql import BODY
from tests.integration.test_sec_confirmation_postgresql import workspace
from tests.integration.test_sec_sources_postgresql import service, start
from tests.unit.test_sec_capture import SyntheticDownloader
from tests.unit.test_sec_download import target
from tests.unit.test_sec_filing_service import SELECTION


@pytest.mark.parametrize("mixed", [False, True])
def test_sec_purge_fences_old_work_and_accepts_fresh_intent(
    integration_database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mixed: bool,
) -> None:
    engine = integration_database_engine
    context, foreign = workspace(engine), workspace(engine)
    scope = context.workspace_id
    sessions = create_session_factory(engine)
    storage = LocalObjectStorage(tmp_path / "objects")
    downloader = SyntheticDownloader(BODY)
    capture = SecArchiveCapture(
        sessions,
        downloader,
        CaptureDocumentService(
            object_storage=storage,
            unit_of_work_factory=create_capture_unit_of_work_factory(sessions),
            max_upload_bytes=4096,
            processing_dispatcher=RecordingProcessingDispatcher(),
        ),
    )
    reservations = service(engine)
    original = start(engine, context)
    claim = reservations.reserve(context, original)
    assert isinstance(claim, SecSourceClaim)
    status = SecImportStatusService(PostgresSecImportMonitor(sessions))
    accession = SELECTION.accession_number
    assert status.archived_files(context, accession) == {}
    result = capture.capture(
        context,
        claim,
        category=DocumentCategory.EARNINGS_BRIEF,
        execution_deadline=monotonic() + 60,
    )
    joint = start(engine, context, "0000000043")
    assert isinstance(reservations.reserve(context, joint), SecSourceReuse)
    with Session(engine) as session:
        keys = session.scalars(
            select(SecImportJobRow.request_id).where(SecImportJobRow.workspace_id == scope)
        ).all()
        assert len(keys) == 2
    confirm = ConfirmSecImportService(create_sec_admission_factory(sessions))
    assert status.archived_files(context, accession) == {SELECTION.filename: "ARCHIVED"}
    assert status.archived_files(foreign, accession) == {}
    sibling = SELECTION.model_copy(update={"filename": "other.pdf", "sequence": 4})
    old = SecImportRequest(
        request_id=uuid4(), selections=(SELECTION, sibling) if mixed else (SELECTION,)
    )
    job = confirm.confirm(context, old)
    other = confirm.confirm(foreign, old)
    publisher = Mock(publish_sec_filing=Mock())
    publisher.is_ready.return_value = True
    drain = DrainOutboxService(
        create_outbox_delivery_unit_of_work_factory(sessions, enable_sec_delivery=True), publisher
    )
    drain.drain(context)
    delivery = publisher.publish_sec_filing.call_args.args[0]
    worker = PostgresFilingExecution(sessions)
    lease = worker.claim(context, delivery)
    assert lease and lease.pending[0][0] == 0
    stale = SecSourceWork(delivery.filing_id, delivery.generation, lease.token, 0, target())
    uow = create_document_deletion_unit_of_work_factory(sessions)
    command = DeleteDocumentsCommand(document_ids=(result.document_id,))
    RequestDocumentDeletionService(uow).request(context, command)
    assert status.archived_files(context, accession) == {}
    fresh = SecImportRequest(request_id=uuid4(), selections=(SELECTION,))
    with pytest.raises(SecImportConflictError):
        confirm.confirm(context, fresh)
    with pytest.raises(SecSourceUnavailableError):
        reservations.reserve(context, stale)

    purge = PurgeDocumentService(uow, storage)
    if mixed:

        def interrupt(session: Session, workspace_id: UUID, doc_id: UUID, at: datetime) -> None:
            purge_sec_sources(session, workspace_id, doc_id, at)
            raise RuntimeError("Simulated rollback")

        with monkeypatch.context() as patch:
            patch.setattr(document_deletion, "purge_sec_sources", interrupt)
            with pytest.raises(RuntimeError, match="Simulated rollback"):
                purge.purge(context, result.document_id)
        with Session(engine) as session:
            assert session.get(SecImportTombstoneRow, (scope, old.request_id)) is None
            assert session.get(SecImportItemRow, (scope, job, 0)) is not None
            assert (
                session.get(
                    SecDocumentSourceRow, (scope, SELECTION.accession_number, SELECTION.filename)
                )
                is not None
            )

    completed = purge.purge(context, result.document_id)
    assert completed.state == DocumentDeletionState.COMPLETED
    assert purge.purge(context, result.document_id) == completed
    assert not list(tmp_path.rglob("*.pdf"))
    assert worker.claim(context, delivery) is None
    with pytest.raises(SecSourceUnavailableError):
        reservations.reserve(context, stale)
    with pytest.raises(SecImportConflictError):
        confirm.confirm(context, old)
    with pytest.raises(SecImportConflictError):
        confirm.confirm(context, old.model_copy(update={"selections": (sibling,)}))
    assert confirm.confirm(foreign, old) == other
    assert status.status(foreign, other).progress.pending == len(old.selections)
    with Session(engine) as session:
        assert set(
            session.scalars(
                select(SecImportTombstoneRow.request_id).where(
                    SecImportTombstoneRow.workspace_id == scope
                )
            )
        ) == {*keys, old.request_id}
        for model in (SecSourceIssuerRow, SecDocumentSourceRow):
            assert (
                session.scalar(select(model.workspace_id).where(model.workspace_id == scope))
                is None
            )
        assert (
            session.scalar(
                select(SecImportItemRow.position).where(
                    SecImportItemRow.workspace_id == scope,
                    SecImportItemRow.filename == SELECTION.filename,
                )
            )
            is None
        )
        events = session.scalars(
            select(OutboxEventRow).where(
                OutboxEventRow.workspace_id == scope, OutboxEventRow.kind == OutboxKind.SEC_FILING
            )
        ).all()
        cancelled = [e for e in events if e.state == OutboxState.CANCELLED]
        assert len(cancelled) == (2 if mixed else 3)
        assert all(e.sec_filing_id is None for e in cancelled)
        survivor = session.get(SecImportJobRow, (scope, job))
        if mixed:
            assert survivor and survivor.request_id is None and survivor.fingerprint is None
        else:
            assert survivor is None
            assert (
                session.scalar(
                    select(SecImportFilingRow.id).where(SecImportFilingRow.workspace_id == scope)
                )
                is None
            )
    remaining = status.recent(context)
    if mixed:
        (summary,) = remaining
        assert summary.import_id == job and summary.counts.total == 1
        assert summary.label and summary.label.sequence == str(sibling.sequence)
        assert [i.position for i in status.status(context, job).items] == [1]
        with pytest.raises(SecImportRetryError):
            status.retry(context, job, SecImportRetry(positions=(0,)))
        assert drain.drain(context).published == 1
        successor = worker.claim(context, publisher.publish_sec_filing.call_args.args[0])
        assert successor and successor.pending == ((1, sibling),)
        worker.fail_resolution(successor, "SELECTION_INVALID", 0)
    else:
        assert remaining == ()
        with pytest.raises(SecImportNotFoundError):
            status.status(context, job)

    new_job = confirm.confirm(context, fresh)
    assert new_job != job
    assert drain.drain(context).published == 1
    current = publisher.publish_sec_filing.call_args.args[0]
    active = worker.claim(context, current)
    assert active
    new_claim = reservations.reserve(
        context, SecSourceWork(current.filing_id, current.generation, active.token, 0, target())
    )
    assert isinstance(new_claim, SecSourceClaim)
    new_result = capture.capture(
        context,
        new_claim,
        category=DocumentCategory.EARNINGS_BRIEF,
        execution_deadline=monotonic() + 60,
    )
    worker.finish(active)
    assert new_result.document_id != result.document_id and downloader.calls == 2
    assert status.archived_files(context, accession) == {SELECTION.filename: "ARCHIVED"}
    assert status.status(context, new_job).progress.status == "COMPLETED"
