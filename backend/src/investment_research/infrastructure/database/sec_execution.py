"""PostgreSQL filing execution fences, checkpoints and durable continuations."""

from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import DateTime, func, select
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.sec_sources import lock_source_workspace
from investment_research.infrastructure.database.session import (
    SessionFactory,
    transactional_session,
)
from investment_research.modules.delivery.contracts import SecFilingJobV1
from investment_research.modules.delivery.domain import (
    OutboxEvent,
    OutboxKind,
    OutboxState,
    outbox_event_id,
)
from investment_research.modules.delivery.persistence import OutboxEventRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.sec.contracts import SecDocumentSelection
from investment_research.modules.sec.execution import (
    LEASE_SECONDS,
    FilingLease,
    FilingLeaseLostError,
)
from investment_research.modules.sec.import_contracts import SecImportError
from investment_research.modules.sec.import_limits import MAX_AUTOMATIC_ATTEMPTS
from investment_research.modules.sec.persistence import (
    SecDocumentSourceRow,
    SecImportFilingRow,
    SecImportItemRow,
    SecImportJobRow,
)


def _now(session: Session) -> datetime:
    return session.execute(select(func.clock_timestamp(type_=DateTime(timezone=True)))).scalar_one()


def _items(session: Session, filing: SecImportFilingRow) -> list[SecImportItemRow]:
    item = SecImportItemRow
    return list(
        session.scalars(
            select(item)
            .where(
                item.workspace_id == filing.workspace_id,
                item.job_id == filing.job_id,
                item.cik == filing.cik,
                item.accession_number == filing.accession_number,
                item.status.in_(("PENDING", "RETRY_WAIT", "RUNNING")),
            )
            .order_by(item.position)
            .with_for_update()
        )
    )


def _owned(session: Session, lease: FilingLease) -> SecImportFilingRow:
    filing = session.get(
        SecImportFilingRow, (lease.context.workspace_id, lease.job.filing_id), with_for_update=True
    )
    if (
        filing is None
        or filing.generation != lease.job.generation
        or filing.lease_token != lease.token
        or filing.lease_expires_at is None
        or filing.lease_expires_at <= _now(session)
    ):
        raise FilingLeaseLostError
    return filing


def _item(session: Session, filing: SecImportFilingRow, position: int) -> SecImportItemRow:
    item = session.get(
        SecImportItemRow, (filing.workspace_id, filing.job_id, position), with_for_update=True
    )
    if item is None or item.cik != filing.cik or item.accession_number != filing.accession_number:
        raise FilingLeaseLostError
    return item


def _begin(item: SecImportItemRow, now: datetime) -> None:
    if (
        item.status not in ("PENDING", "RETRY_WAIT")
        or (item.retry_at is not None and item.retry_at > now)
        or item.attempts >= MAX_AUTOMATIC_ATTEMPTS + item.manual_recoveries
    ):
        raise FilingLeaseLostError
    item.status = "RUNNING"
    item.attempts += 1
    item.error = None
    item.retry_at = None


def _failure(item: SecImportItemRow, error: SecImportError, delay: int, now: datetime) -> None:
    if item.status != "RUNNING" or item.reserved_bytes:
        raise FilingLeaseLostError
    # A lost publication can exhaust delivery before the first worker attempt.
    # Explicit recovery still authorizes only one execution.
    if delay and not item.manual_recoveries and item.attempts < MAX_AUTOMATIC_ATTEMPTS:
        item.status = "RETRY_WAIT"
        item.error = error
        item.retry_at = now + timedelta(seconds=delay)
    else:
        item.status = "FAILED"
        item.error = "ATTEMPTS_EXHAUSTED" if delay else error
        item.retry_at = None


def _finish(session: Session, filing: SecImportFilingRow, now: datetime, delay: int) -> None:
    remaining = _items(session, filing)
    if any(item.status == "RUNNING" for item in remaining):
        raise FilingLeaseLostError
    filing.lease_token = None
    filing.lease_expires_at = None
    if not remaining:
        return
    due = max(now + timedelta(seconds=delay), min(item.retry_at or now for item in remaining))
    schedule_filing(session, filing, now, due)


def resume_after_purge(session: Session, filing: SecImportFilingRow) -> None:
    """Fence a removed position without interrupting an unrelated active transfer."""
    if filing.lease_token is None:
        return
    if not any(item.status == "RUNNING" for item in _items(session, filing)):
        _finish(session, filing, _now(session), 0)


def schedule_filing(
    session: Session, filing: SecImportFilingRow, now: datetime, due: datetime
) -> None:
    """Stage a fresh bounded delivery sequence under the filing lock."""
    if filing.lease_token is not None:
        raise FilingLeaseLostError
    successor = OutboxEvent.for_sec_filing(
        workspace_id=filing.workspace_id,
        filing_id=filing.id,
        generation=filing.generation,
        created_at=now,
    )
    filing.generation += 1
    filing.delivery_start = filing.generation
    event = OutboxEventRow(**successor.model_dump(), sec_filing_id=filing.id)
    event.next_attempt_at = due
    session.add(event)


class PostgresFilingExecution:
    def __init__(self, sessions: SessionFactory) -> None:
        self._sessions = sessions

    def claim(self, context: WorkspaceContext, job: SecFilingJobV1) -> FilingLease | None:
        if job.workspace_id != context.workspace_id:
            return None
        with transactional_session(self._sessions) as session:
            event_id = outbox_event_id(
                context.workspace_id, OutboxKind.SEC_FILING, job.filing_id, job.generation - 1
            )
            event = session.get(OutboxEventRow, event_id, with_for_update=True)
            if (
                event is None
                or event.workspace_id != context.workspace_id
                or event.kind != OutboxKind.SEC_FILING
                or event.sec_filing_id != job.filing_id
                or event.generation + 1 != job.generation
                or event.state not in (OutboxState.CLAIMED, OutboxState.PUBLISHED)
            ):
                return None
            filing = session.get(
                SecImportFilingRow, (context.workspace_id, job.filing_id), with_for_update=True
            )
            if (
                filing is None
                or filing.generation != job.generation
                or filing.lease_token is not None
            ):
                return None
            remaining = _items(session, filing)
            now = _now(session)
            due = [
                item
                for item in remaining
                if item.status != "RUNNING" and (item.retry_at is None or item.retry_at <= now)
            ]
            if not due:
                return None
            token = uuid4()
            filing.lease_token = token
            filing.lease_expires_at = now + timedelta(seconds=LEASE_SECONDS)
            # Charge the first item before metadata I/O so repeated crashes are bounded.
            _begin(due[0], now)
            return FilingLease(
                context,
                job,
                token,
                tuple(
                    (
                        item.position,
                        SecDocumentSelection(
                            cik=item.cik,
                            accession_number=item.accession_number,
                            filing_date=filing.filing_date,
                            filename=item.filename,
                            sequence=item.sequence,
                            document_type=item.document_type,
                        ),
                    )
                    for item in due
                ),
            )

    def start(self, lease: FilingLease, position: int) -> None:
        with transactional_session(self._sessions) as session:
            filing = _owned(session, lease)
            _begin(_item(session, filing, position), _now(session))

    def fail(self, lease: FilingLease, position: int, error: SecImportError, delay: int) -> None:
        with transactional_session(self._sessions) as session:
            filing = _owned(session, lease)
            _failure(_item(session, filing, position), error, delay, _now(session))

    def fail_resolution(self, lease: FilingLease, error: SecImportError, delay: int) -> None:
        """Charge only the selections included in this shared metadata request."""
        with transactional_session(self._sessions) as session:
            filing = _owned(session, lease)
            items = {item.position: item for item in _items(session, filing)}
            now = _now(session)
            for index, (position, _) in enumerate(lease.pending):
                item = items.get(position)
                if item is None:
                    raise FilingLeaseLostError
                if index:
                    _begin(item, now)
                _failure(item, error, delay, now)
            _finish(session, filing, now, delay)

    def finish(self, lease: FilingLease, delay: int = 0) -> None:
        with transactional_session(self._sessions) as session:
            filing = _owned(session, lease)
            _finish(session, filing, _now(session), delay)


def recover_expired_filing(session: Session, context: WorkspaceContext, now: datetime) -> None:
    """Recover at most one abandoned execution before the next delivery scan."""
    row = SecImportFilingRow
    candidate = session.scalar(
        select(row.id)
        .where(
            row.workspace_id == context.workspace_id,
            row.lease_expires_at <= now,
        )
        .order_by(row.lease_expires_at, row.id)
        .limit(1)
    )
    if candidate is None:
        return
    lock_source_workspace(session, context.workspace_id)
    filing = session.get(row, (context.workspace_id, candidate), with_for_update=True)
    if filing is None or filing.lease_expires_at is None or filing.lease_expires_at > now:
        return
    job = session.get(SecImportJobRow, (context.workspace_id, filing.job_id), with_for_update=True)
    if job is None:
        raise FilingLeaseLostError
    for item in _items(session, filing):
        if item.status != "RUNNING":
            continue
        if item.reserved_bytes:
            source = session.get(
                SecDocumentSourceRow,
                (context.workspace_id, item.accession_number, item.filename),
                with_for_update=True,
            )
            if (
                source is None
                or source.owner_job_id != job.id
                or source.owner_cik != filing.cik
                or source.claim_expires_at is None
                or source.claim_expires_at > now
            ):
                raise FilingLeaseLostError
            job.charged_bytes += item.reserved_bytes
            job.reserved_bytes -= item.reserved_bytes
            item.reserved_bytes = 0
            session.delete(source)
        _failure(item, "DEPENDENCY_UNAVAILABLE", 30, now)
    _finish(session, filing, now, 0)


def fail_undeliverable(session: Session, filing: SecImportFilingRow) -> None:
    """Close outstanding items when the unleased delivery cannot be recovered."""
    for item in _items(session, filing):
        if item.status == "RUNNING":
            raise FilingLeaseLostError
        item.status = "FAILED"
        item.retry_at = None
        item.error = "ATTEMPTS_EXHAUSTED"
