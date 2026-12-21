"""Read-only SEC progress and explicit recovery policy without external services."""

from contextlib import nullcontext
from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine

from investment_research.infrastructure.database.sec_status import PostgresSecImportMonitor
from investment_research.modules.processing.domain import ProcessingState
from investment_research.modules.sec.confirmation import SecImportCapacityError
from investment_research.modules.sec.import_contracts import (
    SecImportRetry,
    SecImportSnapshot,
    SecImportSummary,
)
from investment_research.modules.sec.import_status import (
    SecImportRetryError,
    SecImportStatusService,
)
from investment_research.modules.sec.persistence import SecImportItemRow
from tests.unit.test_document_capture import make_context
from tests.unit.test_sec_filing_service import SELECTION


@pytest.mark.parametrize(
    "positions", [[], [True], [1, 1], [-1], [100], ["0"], [1.0], list(range(101))]
)
def test_reject_invalid_positions(positions: list[object]) -> None:
    with pytest.raises(ValidationError):
        SecImportRetry.model_validate({"positions": tuple(positions)})


def test_retry_accepts_only_original_positions() -> None:
    request = SecImportRetry.model_validate_json('{"positions":[99,0]}')
    assert request.positions == (99, 0)
    with pytest.raises(ValidationError):
        SecImportRetry.model_validate_json('{"positions":[1],"workspace_id":"foreign"}')


def read_status(
    *, busy: bool = False, hidden: bool = False, replayed: bool = False
) -> SecImportSnapshot:
    job = uuid4()
    created = datetime.now(UTC)
    first = SecImportItemRow(
        job_id=job,
        cik=SELECTION.cik,
        accession_number=SELECTION.accession_number,
        sequence=2**63 - 1,
        document_type=SELECTION.document_type,
        position=0,
        status="FAILED",
        error="ATTEMPTS_EXHAUSTED",
        attempts=3,
        manual_recoveries=int(replayed),
    )
    second = SecImportItemRow(
        job_id=job,
        cik=SELECTION.cik,
        accession_number=SELECTION.accession_number,
        sequence=3,
        document_type=SELECTION.document_type,
        position=1,
        status="CAPTURED",
        document_version_id=uuid4(),
        attempts=1,
        manual_recoveries=0,
    )
    document = uuid4()
    filing = uuid4()
    session = Mock()
    session.execute.return_value.all.return_value = [
        (
            first,
            filing,
            uuid4() if busy else None,
            None,
            None,
            None,
            SELECTION.filing_date,
            created,
        ),
        (
            second,
            filing,
            None,
            document,
            None if hidden else document,
            ProcessingState.FAILED,
            SELECTION.filing_date,
            created,
        ),
    ]
    monitor = PostgresSecImportMonitor(Mock(return_value=nullcontext(session)))
    snapshot = SecImportStatusService(monitor).status(make_context(), job)
    session.execute.assert_called_once()
    statement = session.execute.call_args.args[0]
    assert statement.is_select
    engine = create_engine("postgresql+psycopg://")
    try:
        statement.compile(dialect=engine.dialect)
    finally:
        engine.dispose()
    return snapshot


def test_processing_failure_does_not_change_capture_or_offer_redownload() -> None:
    snapshot = read_status()
    assert snapshot.progress.status == "PARTIAL"
    assert snapshot.progress.captured == 1 and snapshot.progress.failed == 1
    assert snapshot.items[0].label and snapshot.items[0].label.sequence == str(2**63 - 1)
    assert snapshot.items[0].can_retry
    item = snapshot.items[1]
    assert item.processing_state is ProcessingState.FAILED and not item.can_retry
    assert item.document_id and item.document_version_id
    assert "workspace_id" not in snapshot.model_dump_json()


def test_recent_summary_preserves_partial_counts_without_returning_the_manifest() -> None:
    snapshot = read_status()
    summary = SecImportSummary.from_snapshot(datetime.now(UTC), snapshot)
    assert summary.status == "PARTIAL" and summary.counts == snapshot.progress
    assert summary.label == snapshot.items[0].label
    assert set(summary.model_dump()) == {"import_id", "label", "counts", "created_at", "status"}
    assert "filename" not in summary.model_dump_json()
    assert "document_id" not in summary.model_dump_json()


def test_hidden_version_has_no_document_or_processing_details() -> None:
    item = read_status(hidden=True).items[1]
    assert item.label is None
    assert item.error == "SOURCE_UNAVAILABLE"
    assert item.document_id is None and item.document_version_id is None
    assert item.processing_state is None
    assert not item.can_retry


def recovery(snapshot: SecImportSnapshot) -> tuple[Mock, SecImportStatusService]:
    transaction = Mock()
    transaction.snapshot.return_value = snapshot
    transaction.count_open_jobs.return_value = 0
    store = Mock()
    store.recovery.return_value = nullcontext(transaction)
    return transaction, SecImportStatusService(store)


@pytest.mark.parametrize("positions", [(0, 1), (1,), (0, 2)])
def test_invalid_or_successful_position_rejects_entire_selection(
    positions: tuple[int, ...],
) -> None:
    snapshot = read_status()
    tx, service = recovery(snapshot)
    with pytest.raises(SecImportRetryError):
        service.retry(make_context(), snapshot.import_id, SecImportRetry(positions=positions))
    tx.schedule.assert_not_called()


def test_busy_filing_cannot_restart() -> None:
    snapshot = read_status(busy=True)
    tx, service = recovery(snapshot)
    with pytest.raises(SecImportRetryError):
        service.retry(make_context(), snapshot.import_id, SecImportRetry(positions=(0,)))
    tx.schedule.assert_not_called()


def test_replay_precedes_capacity_and_does_not_schedule() -> None:
    snapshot = read_status(replayed=True)
    tx, service = recovery(snapshot)
    assert (
        service.retry(make_context(), snapshot.import_id, SecImportRetry(positions=(0,)))
        == snapshot.import_id
    )
    tx.count_open_jobs.assert_not_called()
    tx.schedule.assert_not_called()


def test_reopen_only_when_capacity_allows() -> None:
    snapshot = read_status()
    tx, service = recovery(snapshot)
    retry = SecImportRetry(positions=(0,))
    tx.count_open_jobs.return_value = 2
    with pytest.raises(SecImportCapacityError):
        service.retry(make_context(), snapshot.import_id, retry)
    tx.schedule.assert_not_called()
    tx.count_open_jobs.return_value = 1
    service.retry(make_context(), snapshot.import_id, retry)
    tx.schedule.assert_called_once_with((0,))


def test_retry_preserves_original_positions_after_partial_purge() -> None:
    original = read_status()
    survivor = original.items[0].model_copy(update={"position": 2})
    snapshot = SecImportSnapshot(import_id=original.import_id, items=(survivor,))
    tx, service = recovery(snapshot)
    with pytest.raises(SecImportRetryError):
        service.retry(make_context(), snapshot.import_id, SecImportRetry(positions=(0,)))
    tx.schedule.assert_not_called()
    service.retry(make_context(), snapshot.import_id, SecImportRetry(positions=(2,)))
    tx.schedule.assert_called_once_with((2,))
    for items in ((survivor, survivor), (survivor, original.items[1])):
        with pytest.raises(ValidationError):
            SecImportSnapshot(import_id=original.import_id, items=items)
