"""Atomic SEC confirmation and workspace admission on isolated PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, event, select, update
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.outbox_unit_of_work import (
    create_outbox_delivery_unit_of_work_factory,
)
from investment_research.infrastructure.database.sec_admission import create_sec_admission_factory
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.modules.delivery.application import DrainOutboxService
from investment_research.modules.delivery.domain import (
    OUTBOX_UNSTARTED_GRACE_SECONDS,
    OutboxKind,
    OutboxState,
)
from investment_research.modules.delivery.persistence import OutboxEventRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.sec.confirmation import (
    ConfirmSecImportService,
    SecImportCapacityError,
    SecImportConflictError,
)
from investment_research.modules.sec.import_contracts import SecImportRequest
from investment_research.modules.sec.persistence import (
    SecImportFilingRow,
    SecImportItemRow,
    SecImportJobRow,
)
from tests.integration.factories import FIXTURE_TIME, make_research_source, persist_workspace
from tests.unit.test_sec_filing_service import SELECTION


def workspace(engine: Engine) -> WorkspaceContext:
    source = make_research_source()
    persist_workspace(engine, source)
    return source.context


def request() -> SecImportRequest:
    return SecImportRequest(request_id=uuid4(), selections=(SELECTION,))


def test_confirmation_preserves_interleaved_positions_and_workspace_replay(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    first, second = workspace(engine), workspace(engine)
    service = ConfirmSecImportService(create_sec_admission_factory(create_session_factory(engine)))
    selections = tuple(
        SELECTION.model_copy(
            update={
                "cik": f"{42 + i % 30:010d}",
                "filename": f"exhibit-{i // 30}.pdf",
                "sequence": 1 + i // 30,
            }
        )
        for i in range(100)
    )
    manifest = SecImportRequest(request_id=uuid4(), selections=selections)
    job = service.confirm(first, manifest)
    assert service.confirm(first, manifest) == job
    assert service.confirm(second, manifest) != job
    with pytest.raises(SecImportConflictError):
        service.confirm(
            first, SecImportRequest(request_id=manifest.request_id, selections=selections[::-1])
        )
    with Session(engine) as session:
        filings = session.scalars(
            select(SecImportFilingRow).where(
                SecImportFilingRow.workspace_id == first.workspace_id,
                SecImportFilingRow.job_id == job,
            )
        ).all()
        events = session.scalars(
            select(OutboxEventRow).where(
                OutboxEventRow.workspace_id == first.workspace_id,
                OutboxEventRow.kind == OutboxKind.SEC_FILING,
            )
        ).all()
        assert len(events) == len(filings) == 30
        assert {e.sec_filing_id for e in events} == {f.id for f in filings}
        assert all(e.state == OutboxState.PENDING and e.generation == 0 for e in events)
        assert {f.cik for f in filings} == {s.cik for s in selections}
        items = session.scalars(
            select(SecImportItemRow)
            .where(
                SecImportItemRow.workspace_id == first.workspace_id,
                SecImportItemRow.job_id == job,
            )
            .order_by(SecImportItemRow.position)
        ).all()
        assert [(i.position, i.cik, i.filename, i.sequence, i.status) for i in items] == [
            (n, s.cik, s.filename, s.sequence, "PENDING") for n, s in enumerate(selections)
        ]


def test_concurrent_replay_and_race_for_last_slot(integration_database_engine: Engine) -> None:
    engine = integration_database_engine
    scope = workspace(engine)
    service = ConfirmSecImportService(create_sec_admission_factory(create_session_factory(engine)))
    barrier = Barrier(2, timeout=10)

    def submit(manifest: SecImportRequest) -> UUID | None:
        barrier.wait()
        try:
            return service.confirm(scope, manifest)
        except SecImportCapacityError:
            return None

    original = request()
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(submit, (original, original))
        assert a is not None and a == b
        results = list(pool.map(submit, (request(), request())))
        assert results.count(None) == 1
    assert service.confirm(scope, original) == a
    assert service.confirm(workspace(engine), request()) != a
    with Session(engine) as session:
        assert (
            len(
                session.scalars(
                    select(SecImportJobRow).where(
                        SecImportJobRow.workspace_id == scope.workspace_id
                    )
                ).all()
            )
            == 2
        )


def test_deferred_and_running_jobs_hold_slots_until_last_item_finishes(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    scope = workspace(engine)
    service = ConfirmSecImportService(create_sec_admission_factory(create_session_factory(engine)))
    first = service.confirm(scope, request())
    second = service.confirm(scope, request())
    item = SecImportItemRow
    scoped = update(item).where(item.workspace_id == scope.workspace_id)
    with engine.begin() as conn:
        conn.execute(scoped.where(item.job_id == first).values(status="RUNNING"))
        conn.execute(
            scoped.where(item.job_id == second).values(
                status="RETRY_WAIT",
                error="SOURCE_BUSY",
                retry_at=FIXTURE_TIME,
            )
        )
    pending = request()
    with pytest.raises(SecImportCapacityError):
        service.confirm(scope, pending)
    with engine.begin() as conn:
        conn.execute(
            scoped.where(item.job_id == first).values(status="FAILED", error="INVALID_ORIGINAL")
        )
    assert service.confirm(scope, pending) not in (first, second)


def test_failed_item_write_rolls_back_job_and_filings(integration_database_engine: Engine) -> None:
    engine = integration_database_engine
    scope = workspace(engine)
    sessions = create_session_factory(engine)
    service = ConfirmSecImportService(create_sec_admission_factory(sessions))
    manifest = request()

    def interrupt(session: Session, *_: object) -> None:
        if any(isinstance(row, SecImportItemRow) for row in session.new):
            raise RuntimeError("Simulated item failure")

    event.listen(sessions, "before_flush", interrupt)
    try:
        with pytest.raises(RuntimeError, match="Simulated item failure"):
            service.confirm(scope, manifest)
    finally:
        event.remove(sessions, "before_flush", interrupt)
    with Session(engine) as session:
        for model in (SecImportJobRow, SecImportFilingRow, SecImportItemRow, OutboxEventRow):
            assert (
                session.scalar(
                    select(model.workspace_id).where(model.workspace_id == scope.workspace_id)
                )
                is None
            )
    assert service.confirm(scope, manifest) == service.confirm(scope, manifest)


def test_sec_publication_is_opt_in_scoped_and_recovers_lost_messages(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    scope = workspace(engine)
    sessions = create_session_factory(engine)
    ConfirmSecImportService(create_sec_admission_factory(sessions)).confirm(scope, request())
    now = datetime.now(UTC)
    publisher = Mock(publish_sec_filing=Mock())
    publisher.is_ready.return_value = True
    default = DrainOutboxService(create_outbox_delivery_unit_of_work_factory(sessions), publisher)
    assert default.drain(scope).scanned == 0
    factory = create_outbox_delivery_unit_of_work_factory(sessions, enable_sec_delivery=True)
    service = DrainOutboxService(factory, publisher, clock=lambda: now)
    assert service.drain(workspace(engine)).scanned == 0
    for generation in range(1, 4):
        assert service.drain(scope).published == 1
        job = publisher.publish_sec_filing.call_args.args[0]
        assert job.workspace_id == scope.workspace_id
        assert job.generation == generation
        with Session(engine) as session:
            filing = session.get(SecImportFilingRow, (scope.workspace_id, job.filing_id))
            assert filing is not None and filing.generation == generation
        now += timedelta(seconds=OUTBOX_UNSTARTED_GRACE_SECONDS - 1)
        assert service.drain(scope).scanned == 0
        now += timedelta(seconds=1)
    assert service.drain(scope).published == 0
    assert publisher.publish_sec_filing.call_count == 3
    publisher.publish.assert_not_called()
    with Session(engine) as session:
        assert (
            session.scalar(
                select(OutboxEventRow.state).where(
                    OutboxEventRow.workspace_id == scope.workspace_id,
                    OutboxEventRow.generation == 2,
                )
            )
            == OutboxState.BLOCKED
        )
        assert (
            session.scalar(
                select(SecImportItemRow.attempts).where(
                    SecImportItemRow.workspace_id == scope.workspace_id,
                )
            )
            == 0
        )


def test_delivery_skips_owned_stale_and_terminal_filings(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    sessions = create_session_factory(engine)
    service = ConfirmSecImportService(create_sec_admission_factory(sessions))
    factory = create_outbox_delivery_unit_of_work_factory(sessions, enable_sec_delivery=True)
    for reason in ("owned", "stale", "terminal"):
        scope = workspace(engine)
        service.confirm(scope, request())
        with engine.begin() as conn:
            if reason == "terminal":
                conn.execute(
                    update(SecImportItemRow)
                    .where(SecImportItemRow.workspace_id == scope.workspace_id)
                    .values(status="FAILED", error="INVALID_ORIGINAL")
                )
            else:
                statement = update(SecImportFilingRow).where(
                    SecImportFilingRow.workspace_id == scope.workspace_id
                )
                conn.execute(
                    statement.values(generation=2)
                    if reason == "stale"
                    else statement.values(
                        lease_token=uuid4(),
                        lease_expires_at=datetime.now(UTC) + timedelta(minutes=1),
                    )
                )
        with factory() as uow:
            assert uow.delivery.claim_next_due(scope, now=datetime.now(UTC)) is None
