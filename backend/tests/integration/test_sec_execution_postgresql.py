"""Canonical SEC execution and repair with a simulated broker and synthetic originals."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.outbox_unit_of_work import (
    create_outbox_delivery_unit_of_work_factory,
)
from investment_research.infrastructure.database.sec_admission import create_sec_admission_factory
from investment_research.infrastructure.database.sec_capture import SecArchiveCapture
from investment_research.infrastructure.database.sec_execution import PostgresFilingExecution
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.infrastructure.database.unit_of_work import (
    create_capture_unit_of_work_factory,
)
from investment_research.infrastructure.object_storage.local import LocalObjectStorage
from investment_research.modules.delivery.application import DrainOutboxService
from investment_research.modules.delivery.persistence import OutboxEventRow
from investment_research.modules.documents.application import CaptureDocumentService
from investment_research.modules.documents.domain import DocumentCategory
from investment_research.modules.sec import SecOperationBudgetError
from investment_research.modules.sec.confirmation import ConfirmSecImportService
from investment_research.modules.sec.execution import ExecuteSecFilingService, FilingLeaseLostError
from investment_research.modules.sec.import_contracts import SecImportRequest
from investment_research.modules.sec.persistence import (
    SecDocumentSourceRow,
    SecImportFilingRow,
    SecImportItemRow,
    SecImportJobRow,
)
from investment_research.modules.sec.sources import SecSourceClaim, SecSourceWork
from tests.fakes import RecordingProcessingDispatcher
from tests.integration.test_sec_capture_postgresql import BODY
from tests.integration.test_sec_confirmation_postgresql import workspace
from tests.integration.test_sec_sources_postgresql import service
from tests.unit.test_sec_download import target
from tests.unit.test_sec_filing_service import SELECTION


@pytest.mark.parametrize("scenario", ["capture", "abandon", "retry", "exhaust"])
def test_worker_execution(
    integration_database_engine: Engine, tmp_path: Path, scenario: str
) -> None:
    from tests.unit.test_sec_capture import SyntheticDownloader

    engine = integration_database_engine
    context = workspace(engine)
    scope = context.workspace_id
    sessions = create_session_factory(engine)
    ConfirmSecImportService(create_sec_admission_factory(sessions)).confirm(
        context, SecImportRequest(request_id=uuid4(), selections=(SELECTION,))
    )
    publisher = Mock(publish_sec_filing=Mock())
    publisher.is_ready.return_value = True
    drain = DrainOutboxService(
        create_outbox_delivery_unit_of_work_factory(sessions, enable_sec_delivery=True), publisher
    )
    store = PostgresFilingExecution(sessions)
    resolver = Mock()
    resolver.resolve_documents.return_value = (target(),)
    reservations = service(engine)
    download = SyntheticDownloader(BODY)
    capture = SecArchiveCapture(
        sessions,
        download,
        CaptureDocumentService(
            object_storage=LocalObjectStorage(tmp_path / "objects"),
            unit_of_work_factory=create_capture_unit_of_work_factory(sessions),
            max_upload_bytes=4096,
            processing_dispatcher=RecordingProcessingDispatcher(),
        ),
    )
    worker = ExecuteSecFilingService(
        store, resolver, reservations, capture, DocumentCategory.EARNINGS_BRIEF
    )
    assert drain.drain(context).published == 1
    original = publisher.publish_sec_filing.call_args.args[0]
    assert store.claim(workspace(engine), original) is None
    item_query = select(SecImportItemRow).where(SecImportItemRow.workspace_id == scope)
    if scenario == "abandon":
        lease = store.claim(context, original)
        assert lease is not None
        assert store.claim(context, original) is None
        work = SecSourceWork(
            original.filing_id, original.generation, lease.token, lease.pending[0][0], target()
        )
        claim = reservations.reserve(context, work)
        assert isinstance(claim, SecSourceClaim)
        with sessions.begin() as session:
            filing = session.get(SecImportFilingRow, (scope, original.filing_id))
            source = session.get(
                SecDocumentSourceRow, (scope, SELECTION.accession_number, SELECTION.filename)
            )
            assert filing and source
            filing.lease_expires_at = source.claim_expires_at = datetime.now(UTC) - timedelta(
                seconds=1
            )
        assert drain.drain(context).published == 0
        with pytest.raises(FilingLeaseLostError):
            store.finish(lease)
        with Session(engine) as session:
            job = session.scalars(
                select(SecImportJobRow).where(SecImportJobRow.workspace_id == scope)
            ).one()
            assert job.charged_bytes == claim.budget.remaining and job.reserved_bytes == 0
    if scenario in ("retry", "exhaust"):
        resolver.resolve_documents.side_effect = SecOperationBudgetError()
        worker.execute(context, original)
    current = original
    retries = {"capture": 0, "abandon": 1, "retry": 1, "exhaust": 2}[scenario]
    for i in range(retries):
        worker.execute(context, original)
        assert drain.drain(context).published == 0
        with sessions.begin() as session:
            item = session.scalars(item_query).one()
            assert item.status == "RETRY_WAIT" and item.attempts == i + 1
            item.retry_at = datetime.now(UTC) - timedelta(seconds=1)
            event = session.scalars(
                select(OutboxEventRow).where(
                    OutboxEventRow.workspace_id == scope, OutboxEventRow.generation == i + 1
                )
            ).one()
            event.next_attempt_at = event.created_at
        assert drain.drain(context).published == 1
        current = publisher.publish_sec_filing.call_args.args[0]
        assert current.generation == i + 2
        if scenario == "exhaust":
            worker.execute(context, current)
    resolver.resolve_documents.side_effect = None
    worker.execute(context, current)
    worker.execute(context, current)
    worker.execute(context, original)
    with Session(engine) as session:
        item = session.scalars(item_query).one()
        assert item.attempts == retries + 1 and item.reserved_bytes == 0
        if scenario == "exhaust":
            assert item.status == "FAILED" and item.error == "ATTEMPTS_EXHAUSTED"
            assert download.calls == 0
        else:
            assert item.status == "CAPTURED" and item.document_version_id is not None
            assert download.calls == 1
    assert resolver.resolve_documents.call_count == retries + 1 - int(scenario == "abandon")


def test_only_pending_items_are_resolved_again(integration_database_engine: Engine) -> None:
    engine = integration_database_engine
    context = workspace(engine)
    scope = context.workspace_id
    sessions = create_session_factory(engine)
    other = SELECTION.model_copy(update={"filename": "other.pdf", "sequence": 4})
    ConfirmSecImportService(create_sec_admission_factory(sessions)).confirm(
        context, SecImportRequest(request_id=uuid4(), selections=(SELECTION, other))
    )
    publisher = Mock(publish_sec_filing=Mock())
    publisher.is_ready.return_value = True
    drain = DrainOutboxService(
        create_outbox_delivery_unit_of_work_factory(sessions, enable_sec_delivery=True), publisher
    )
    store = PostgresFilingExecution(sessions)
    assert drain.drain(context).published == 1
    lease = store.claim(context, publisher.publish_sec_filing.call_args.args[0])
    assert lease is not None
    store.fail(lease, lease.pending[0][0], "INVALID_ORIGINAL", 0)
    store.finish(lease)
    assert drain.drain(context).published == 1
    successor = store.claim(context, publisher.publish_sec_filing.call_args.args[0])
    assert successor and successor.pending == (lease.pending[1],)
    store.fail_resolution(successor, "SELECTION_INVALID", 0)
    with Session(engine) as session:
        items = session.scalars(
            select(SecImportItemRow)
            .where(SecImportItemRow.workspace_id == scope)
            .order_by(SecImportItemRow.position)
        ).all()
        assert [(i.status, i.error, i.attempts) for i in items] == [
            ("FAILED", "INVALID_ORIGINAL", 1),
            ("FAILED", "SELECTION_INVALID", 1),
        ]
