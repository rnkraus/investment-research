"""Atomic SEC confirmation and workspace admission on isolated PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, event, select, update
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.sec_admission import create_sec_admission_factory
from investment_research.infrastructure.database.session import create_session_factory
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
        assert len(filings) == 30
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
        for model in (SecImportJobRow, SecImportFilingRow, SecImportItemRow):
            assert (
                session.scalar(
                    select(model.workspace_id).where(model.workspace_id == scope.workspace_id)
                )
                is None
            )
    assert service.confirm(scope, manifest) == service.confirm(scope, manifest)
