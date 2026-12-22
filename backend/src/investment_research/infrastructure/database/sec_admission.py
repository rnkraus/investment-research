"""One short PostgreSQL transaction per manual SEC confirmation."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import blake2b
from uuid import UUID, uuid4

from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.sec_company_groups import confirm_group
from investment_research.infrastructure.database.session import (
    SessionFactory,
    transactional_session,
)
from investment_research.modules.delivery.domain import OutboxEvent
from investment_research.modules.delivery.persistence import OutboxEventRow
from investment_research.modules.documents.domain import DocumentLifecycleState
from investment_research.modules.documents.persistence import DocumentRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.sec.confirmation import (
    AdmissionFactory,
    SecImportAdmission,
    SecImportConflictError,
)
from investment_research.modules.sec.import_contracts import SecImportRequest
from investment_research.modules.sec.persistence import (
    SecDocumentSourceRow,
    SecImportFilingRow,
    SecImportItemRow,
    SecImportJobRow,
    SecImportTombstoneRow,
)


def create_sec_admission_factory(session_factory: SessionFactory) -> AdmissionFactory:
    @contextmanager
    def admit(context: WorkspaceContext) -> Iterator[SecImportAdmission]:
        with transactional_session(session_factory) as session:
            lock_admission_workspace(session, context.workspace_id)
            yield _Admission(session, context)

    return admit


class _Admission:
    def __init__(self, session: Session, context: WorkspaceContext) -> None:
        self._session = session
        self._context = context
        self._workspace_id = context.workspace_id

    def find_request(self, request_id: UUID) -> tuple[UUID, str] | None:
        if self._session.get(SecImportTombstoneRow, (self._workspace_id, request_id)) is not None:
            raise SecImportConflictError("SEC import request ID already used")
        job = self._session.scalar(
            select(SecImportJobRow).where(
                SecImportJobRow.workspace_id == self._workspace_id,
                SecImportJobRow.request_id == request_id,
            )
        )
        if job is None:
            return None
        if job.fingerprint is None:
            raise SecImportConflictError("SEC import request ID already used")
        return job.id, job.fingerprint

    def count_open_jobs(self) -> int:
        return count_open_imports(self._session, self._workspace_id)

    def add(self, import_id: UUID, request: SecImportRequest) -> None:
        # A new key cannot queue a replacement while external cleanup is pending.
        source = SecDocumentSourceRow
        targets = [(entry.accession_number, entry.filename) for entry in request.selections]
        pending = self._session.scalar(
            select(source.document_id)
            .join(
                DocumentRow,
                (DocumentRow.workspace_id == source.workspace_id)
                & (DocumentRow.id == source.document_id),
            )
            .where(
                source.workspace_id == self._workspace_id,
                tuple_(source.accession_number, source.filename).in_(targets),
                DocumentRow.lifecycle_state == DocumentLifecycleState.PURGE_PENDING,
            )
            .limit(1)
        )
        if pending is not None:
            raise SecImportConflictError("SEC source pending deletion")
        created_at = datetime.now(UTC)
        for group in request.company_groups:
            confirm_group(self._session, self._context, group, created_at)
        self._session.add(
            SecImportJobRow(
                workspace_id=self._workspace_id,
                id=import_id,
                request_id=request.request_id,
                fingerprint=request.fingerprint,
                created_at=created_at,
            )
        )
        self._session.flush()
        events: list[OutboxEventRow] = []
        for filing in request.filings:
            filing_id = uuid4()
            event = OutboxEvent.for_sec_filing(
                workspace_id=self._workspace_id, filing_id=filing_id, created_at=created_at
            )
            events.append(OutboxEventRow(**event.model_dump(), sec_filing_id=filing_id))
            reference = filing.reference
            self._session.add(
                SecImportFilingRow(
                    workspace_id=self._workspace_id,
                    id=filing_id,
                    job_id=import_id,
                    cik=reference.cik,
                    accession_number=reference.accession_number,
                    filing_date=reference.filing_date,
                )
            )
        self._session.flush()
        self._session.add_all(events)
        for position, selection in enumerate(request.selections):
            self._session.add(
                SecImportItemRow(
                    workspace_id=self._workspace_id,
                    job_id=import_id,
                    position=position,
                    cik=selection.cik,
                    accession_number=selection.accession_number,
                    filename=selection.filename,
                    sequence=selection.sequence,
                    document_type=selection.document_type,
                )
            )


def lock_admission_workspace(session: Session, workspace_id: UUID) -> None:
    # At READ COMMITTED the next statement sees the previous lock holder's commit.
    digest = blake2b(workspace_id.bytes, digest_size=8, person=b"sec-admission").digest()
    key = int.from_bytes(digest, byteorder="big", signed=True)
    session.execute(select(func.pg_advisory_xact_lock(key)))


def count_open_imports(session: Session, workspace_id: UUID) -> int:
    item = SecImportItemRow
    return session.execute(
        select(func.count(item.job_id.distinct())).where(
            item.workspace_id == workspace_id,
            item.status.in_(("PENDING", "RUNNING", "RETRY_WAIT")),
        )
    ).scalar_one()
