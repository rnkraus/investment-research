"""SEC status snapshots, concurrent retries and admission against real PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, event, func, select
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.outbox_unit_of_work import (
    create_outbox_delivery_unit_of_work_factory,
)
from investment_research.infrastructure.database.sec_admission import create_sec_admission_factory
from investment_research.infrastructure.database.sec_execution import PostgresFilingExecution
from investment_research.infrastructure.database.sec_status import PostgresSecImportMonitor
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.modules.delivery.application import DrainOutboxService
from investment_research.modules.delivery.persistence import OutboxEventRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.sec.confirmation import (
    ConfirmSecImportService,
    SecImportCapacityError,
)
from investment_research.modules.sec.import_contracts import SecImportRequest, SecImportRetry
from investment_research.modules.sec.import_status import (
    SecImportNotFoundError,
    SecImportRetryError,
    SecImportStatusService,
)
from investment_research.modules.sec.persistence import (
    SecImportFilingRow,
    SecImportItemRow,
    SecImportJobRow,
)
from tests.integration.test_sec_confirmation_postgresql import request, workspace
from tests.unit.test_sec_filing_service import SELECTION


def exhausted(engine: Engine, context: WorkspaceContext) -> UUID:
    sessions = create_session_factory(engine)
    second = SELECTION.model_copy(update={"cik": "0000000043"})
    third = SELECTION.model_copy(update={"filename": "other.pdf", "sequence": 4})
    fourth = second.model_copy(update={"filename": "invalid.pdf", "sequence": 5})
    import_id = ConfirmSecImportService(create_sec_admission_factory(sessions)).confirm(
        context, SecImportRequest(request_id=uuid4(), selections=(SELECTION, second, third, fourth))
    )
    with sessions.begin() as session:
        job = session.get(SecImportJobRow, (context.workspace_id, import_id))
        assert job
        job.charged_bytes = 1024
        for position in range(4):
            item = session.get(SecImportItemRow, (context.workspace_id, import_id, position))
            assert item
            item.status = "FAILED"
            item.attempts = 0 if position == 1 else 3
            item.error = "INVALID_ORIGINAL" if position == 3 else "ATTEMPTS_EXHAUSTED"
    return import_id


def test_order_scope_concurrent_replay_and_single_attempt(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    context = workspace(engine)
    foreign = workspace(engine)
    sessions = create_session_factory(engine)
    service = SecImportStatusService(PostgresSecImportMonitor(sessions))
    job = exhausted(engine, context)
    retry = SecImportRetry(positions=(2, 0, 1))
    with pytest.raises(SecImportNotFoundError):
        service.status(foreign, job)
    with pytest.raises(SecImportNotFoundError):
        service.retry(foreign, job, retry)
    with pytest.raises(SecImportRetryError):
        service.retry(context, job, SecImportRetry(positions=(0, 3)))
    initial = service.status(context, job)
    assert initial.progress.status == "FAILED"
    assert [i.can_retry for i in initial.items] == [True, True, True, False]
    barrier = Barrier(2)

    def submit(_: int) -> UUID:
        barrier.wait(timeout=10)
        return service.retry(context, job, retry)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(submit, range(2))) == [job, job]
    snapshot = service.status(context, job)
    assert snapshot == service.status(context, job)
    assert snapshot.progress.pending == 3 and snapshot.progress.failed == 1
    assert [i.manual_recoveries for i in snapshot.items] == [1, 1, 1, 0]
    assert [i.attempts for i in snapshot.items] == [3, 0, 3, 3]
    with Session(engine) as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(OutboxEventRow)
                .where(OutboxEventRow.workspace_id == context.workspace_id)
            )
            == 4
        )
        stored = session.get(SecImportJobRow, (context.workspace_id, job))
        assert stored and stored.charged_bytes == 1024
        filings = session.scalars(
            select(SecImportFilingRow).where(
                SecImportFilingRow.workspace_id == context.workspace_id
            )
        ).all()
        assert len(filings) == 2 and all(f.generation == f.delivery_start == 2 for f in filings)
    publisher = Mock(publish_sec_filing=Mock())
    publisher.is_ready.return_value = True
    drain = DrainOutboxService(
        create_outbox_delivery_unit_of_work_factory(sessions, enable_sec_delivery=True), publisher
    )
    assert drain.drain(context).published == 2
    store = PostgresFilingExecution(sessions)
    for delivery in publisher.publish_sec_filing.call_args_list:
        lease = store.claim(context, delivery.args[0])
        assert lease
        store.fail_resolution(lease, "DEPENDENCY_UNAVAILABLE", 30)
    final = service.status(context, job)
    assert final.progress.failed == 4
    assert [item.attempts for item in final.items] == [4, 1, 4, 3]
    assert not any(item.can_retry for item in final.items)
    assert service.retry(context, job, retry) == job
    assert service.status(context, job) == final
    assert drain.drain(context).scanned == 0


def test_confirmation_competes_with_recovery_for_last_slot(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    context = workspace(engine)
    sessions = create_session_factory(engine)
    recovery = SecImportStatusService(PostgresSecImportMonitor(sessions))
    job = exhausted(engine, context)
    confirm = ConfirmSecImportService(create_sec_admission_factory(sessions))
    confirm.confirm(context, request())
    barrier = Barrier(2)

    def submit(retry: bool) -> UUID | None:
        barrier.wait(timeout=10)
        try:
            if retry:
                return recovery.retry(context, job, SecImportRetry(positions=(0,)))
            return confirm.confirm(context, request())
        except SecImportCapacityError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, (True, False)))
    assert results.count(None) == 1
    assert recovery.status(context, job).progress.pending == int(results[0] is not None)


def test_failed_successor_insert_rolls_back_recovery(integration_database_engine: Engine) -> None:
    engine = integration_database_engine
    context = workspace(engine)
    job = exhausted(engine, context)
    service = SecImportStatusService(PostgresSecImportMonitor(create_session_factory(engine)))
    before = service.status(context, job)

    def interrupt(session: Session, *_: object) -> None:
        if any(isinstance(row, OutboxEventRow) for row in session.new):
            raise RuntimeError("Simulated delivery failure")

    event.listen(Session, "before_flush", interrupt)
    try:
        with pytest.raises(RuntimeError, match="Simulated delivery failure"):
            service.retry(context, job, SecImportRetry(positions=(0,)))
    finally:
        event.remove(Session, "before_flush", interrupt)
    assert service.status(context, job) == before


def test_recent_retains_older_open_job_before_newer_terminal_jobs(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    context = workspace(engine)
    sessions = create_session_factory(engine)
    monitor = SecImportStatusService(PostgresSecImportMonitor(sessions))
    open_job = ConfirmSecImportService(create_sec_admission_factory(sessions)).confirm(
        context, request()
    )
    closed = [exhausted(engine, context) for _ in range(20)]
    summaries = monitor.recent(context)
    assert [s.import_id for s in summaries] == [open_job, *reversed(closed[1:])]
    assert summaries[0].status == "PENDING"
    assert all(s.status == "FAILED" and s.counts.failed == 4 for s in summaries[1:])
    assert monitor.status(context, closed[0]).progress.failed == 4
