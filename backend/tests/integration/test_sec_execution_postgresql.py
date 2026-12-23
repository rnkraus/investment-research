"""Canonical SEC execution and repair with a simulated broker and synthetic originals."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from investment_research.infrastructure import sec
from investment_research.infrastructure.database.outbox_unit_of_work import (
    create_outbox_delivery_unit_of_work_factory,
)
from investment_research.infrastructure.database.sec_admission import create_sec_admission_factory
from investment_research.infrastructure.database.sec_capture import SecArchiveCapture
from investment_research.infrastructure.database.sec_execution import PostgresFilingExecution
from investment_research.infrastructure.database.sec_status import PostgresSecImportMonitor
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
from investment_research.modules.sec.application import SecFilingService
from investment_research.modules.sec.confirmation import ConfirmSecImportService
from investment_research.modules.sec.contracts import SecDocumentSelection
from investment_research.modules.sec.execution import ExecuteSecFilingService, FilingLeaseLostError
from investment_research.modules.sec.import_contracts import SecImportRequest
from investment_research.modules.sec.persistence import (
    SecDocumentSourceRow,
    SecImportFilingRow,
    SecImportItemRow,
    SecImportJobRow,
)
from investment_research.modules.sec.sources import SecSourceClaim, SecSourceWork
from scripts.sec_import_probe import CIK, SUBMISSIONS, OfflineEdgar
from tests.fakes import RecordingProcessingDispatcher
from tests.integration.test_sec_capture_postgresql import BODY
from tests.integration.test_sec_confirmation_postgresql import workspace
from tests.integration.test_sec_sources_postgresql import service
from tests.unit.test_sec_download import target
from tests.unit.test_sec_filing_service import SELECTION
from tests.unit.test_sec_retries import Scenario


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


def test_thirty_filing_budgets_and_one_failed_index(
    integration_database_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = integration_database_engine
    context = workspace(engine)
    sessions = create_session_factory(engine)
    numbers = [f"0000098765-26-{i:06d}" for i in range(1, 31)]
    day = date(2026, 3, 1)
    replies: dict[str, tuple[int, str, bytes]] = {}
    for accession in numbers:
        root = f"/Archives/edgar/data/{int(CIK)}/{accession.replace('-', '')}/"
        url = root + accession + "-index.htm"
        html = (
            "<table class='tableFile' summary='Document Format Files'>"
            "<tr><th>Seq</th><th>Description</th><th>Document</th><th>Type</th><th>Size</th></tr>"
        )
        for seq, kind in enumerate(("6-K", "EX-99.1", "EX-99.2"), 1):
            html += (
                f"<tr><td>{seq}</td><td>Test</td><td><a href='{root}doc{seq}.htm'>"
                f"doc{seq}.htm</a></td><td>{kind}</td><td>17</td></tr>"
            )
        replies[url] = (
            (404, "text/plain", b"Missing")
            if accession == numbers[7]
            else (200, "text/html", (html + "</table>").encode())
        )
    recent = {
        "form": ["6-K"] * 30,
        "accessionNumber": numbers,
        "filingDate": [day.isoformat()] * 30,
        "primaryDocument": ["doc1.htm"] * 30,
    }
    replies[SUBMISSIONS] = (
        200,
        "application/json",
        json.dumps({"cik": CIK, "filings": {"recent": recent}}).encode(),
    )

    class Batch(OfflineEdgar):
        def _reply(self, path: str) -> tuple[int, str, bytes]:
            return replies[path]

    scenario = Scenario(monkeypatch)
    transport = Batch(b"unused")
    monkeypatch.setattr(sec, "HTTPSConnection", transport.connection)
    manifest = SecImportRequest(
        request_id=uuid4(),
        selections=tuple(
            SecDocumentSelection(
                cik=CIK,
                accession_number=number,
                filing_date=day,
                filename=f"doc{seq}.htm",
                sequence=seq,
                document_type=f"EX-99.{seq - 1}",
            )
            for seq in (2, 3)
            for number in numbers
        ),
    )
    job = ConfirmSecImportService(create_sec_admission_factory(sessions)).confirm(context, manifest)
    publisher = Mock(publish_sec_filing=Mock())
    publisher.is_ready.return_value = True
    drain = DrainOutboxService(
        create_outbox_delivery_unit_of_work_factory(sessions, enable_sec_delivery=True), publisher
    )
    for _ in range(2):
        drain.drain(context)
    assert publisher.publish_sec_filing.call_count == 30
    reserve, capture = Mock(), Mock()
    worker = ExecuteSecFilingService(
        PostgresFilingExecution(sessions),
        SecFilingService(scenario.client),
        reserve,
        capture,
        DocumentCategory.EARNINGS_BRIEF,
    )
    for delivery in publisher.publish_sec_filing.call_args_list:
        worker.execute(context, delivery.args[0])
        worker.execute(context, delivery.args[0])
    snapshot = PostgresSecImportMonitor(sessions).read(context, job)
    assert snapshot.progress.failed == 60
    assert [entry.error for entry in snapshot.items] == [
        "SOURCE_UNAVAILABLE" if i in (7, 37) else "UNSUPPORTED_FORMAT" for i in range(60)
    ]
    assert all(entry.attempts == 1 for entry in snapshot.items)
    assert transport.calls == {path: 1 for path in replies}
    assert scenario.reserve.call_count == 31
    transport.verify_closed()
    reserve.reserve.assert_not_called()
    capture.capture.assert_not_called()


def test_only_selected_exhibits_reach_processing(
    integration_database_engine: Engine, tmp_path: Path
) -> None:
    from investment_research.modules.delivery.domain import OutboxKind
    from investment_research.modules.sec.contracts import SecResolvedDocument
    from tests.integration.test_sec_capture_postgresql import SyntheticHtml

    engine = integration_database_engine
    context = workspace(engine)
    sessions = create_session_factory(engine)
    selections = (
        SELECTION.model_copy(update={"filename": "slides.htm"}),
        SELECTION.model_copy(
            update={
                "accession_number": "0000000077-26-000002",
                "filename": "results.htm",
                "sequence": 2,
                "document_type": "EX-99.1",
            }
        ),
    )
    manifest = SecImportRequest(request_id=uuid4(), selections=selections)
    admit = ConfirmSecImportService(create_sec_admission_factory(sessions))
    job = admit.confirm(context, manifest)
    assert admit.confirm(context, manifest) == job
    publisher = Mock(publish_sec_filing=Mock())
    publisher.is_ready.return_value = True
    drain = DrainOutboxService(
        create_outbox_delivery_unit_of_work_factory(sessions, enable_sec_delivery=True), publisher
    )
    assert drain.drain(context).published == 2

    def resolve(pending: tuple[SecDocumentSelection, ...]) -> tuple[SecResolvedDocument, ...]:
        (selection,) = pending
        assert selection in selections
        base = target(size_bytes=2048)
        return (
            SecResolvedDocument(
                filing=base.filing.model_copy(
                    update={"accession_number": selection.accession_number}
                ),
                document=base.document.model_copy(
                    update=selection.model_dump(exclude={"filing_date"})
                ),
            ),
        )

    staged = SyntheticHtml()
    capture = SecArchiveCapture(
        sessions,
        Mock(),
        CaptureDocumentService(
            object_storage=LocalObjectStorage(tmp_path / "objects"),
            unit_of_work_factory=create_capture_unit_of_work_factory(sessions),
            max_upload_bytes=4096,
            processing_dispatcher=RecordingProcessingDispatcher(),
        ),
        stager=staged,
        admitter=staged,
    )
    worker = ExecuteSecFilingService(
        PostgresFilingExecution(sessions),
        Mock(resolve_documents=resolve),
        service(engine),
        capture,
        DocumentCategory.EARNINGS_BRIEF,
        allow_html=True,
    )
    for call in reversed(publisher.publish_sec_filing.call_args_list):
        worker.execute(context, call.args[0])
        worker.execute(context, call.args[0])
    assert staged.calls == 2
    with sessions() as db:
        sources = db.scalars(
            select(SecDocumentSourceRow).where(
                SecDocumentSourceRow.workspace_id == context.workspace_id
            )
        ).all()
        assert {(s.accession_number, s.filename, s.document_type) for s in sources} == {
            (s.accession_number, s.filename, s.document_type) for s in selections
        }
        assert len({s.document_version_id for s in sources}) == 2
        intents = db.scalars(
            select(OutboxEventRow.target_id).where(
                OutboxEventRow.workspace_id == context.workspace_id,
                OutboxEventRow.kind == OutboxKind.PROCESS_DOCUMENT,
            )
        ).all()
        assert len(intents) == len(set(intents)) == 2
