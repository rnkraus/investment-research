"""Short PostgreSQL transactions for SEC source ownership and archive reuse."""

from dataclasses import dataclass
from datetime import datetime
from hashlib import blake2b
from uuid import UUID, uuid4

from sqlalchemy import DateTime, func, select
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.sec_company_groups import assign_confirmed_group
from investment_research.infrastructure.database.session import (
    SessionFactory,
    transactional_session,
)
from investment_research.modules.documents.domain import DocumentLifecycleState, OriginalMediaType
from investment_research.modules.documents.persistence import (
    DocumentRow,
    SqlAlchemyDocumentRepository,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.contracts import ProcessingStatusQuery
from investment_research.modules.processing.persistence import SqlAlchemyProcessingRepository
from investment_research.modules.sec.html_transfer import HtmlReceipt
from investment_research.modules.sec.persistence import (
    SecDocumentSourceRow,
    SecImportFilingRow,
    SecImportItemRow,
    SecImportJobRow,
    SecSourceIssuerRow,
)
from investment_research.modules.sec.sources import (
    SecDownloadLimits,
    SecSourceBusyError,
    SecSourceClaim,
    SecSourceConflictError,
    SecSourceReuse,
    SecSourceUnavailableError,
    SecSourceWork,
    check_source_metadata,
)


def _now(session: Session) -> datetime:
    # A transaction may have waited on a lock. SQL CURRENT_TIMESTAMP predates that wait.
    return session.execute(select(func.clock_timestamp(type_=DateTime(timezone=True)))).scalar_one()


@dataclass(frozen=True, slots=True)
class _WorkRows:
    job: SecImportJobRow
    filing: SecImportFilingRow
    item: SecImportItemRow
    source: SecDocumentSourceRow | None

    def require_lease(self, work: SecSourceWork, now: datetime) -> datetime:
        expiry = self.filing.lease_expires_at
        if (
            self.filing.generation != work.generation
            or self.filing.lease_token != work.lease_token
            or expiry is None
            or expiry <= now
            or self.item.status != "RUNNING"
        ):
            raise SecSourceUnavailableError
        return expiry


def lock_source_workspace(session: Session, workspace: UUID) -> None:
    # Serialize absent-key creation and two-job takeovers in the same lock order.
    # This lock is never held across download, staging or provider access.
    key = blake2b(workspace.bytes, digest_size=8, person=b"sec-sources").digest()
    session.execute(select(func.pg_advisory_xact_lock(int.from_bytes(key, "big", signed=True))))


def _lock(session: Session, context: WorkspaceContext, work: SecSourceWork) -> _WorkRows:
    work.validate_target()
    workspace = context.workspace_id
    lock_source_workspace(session, workspace)
    filing = session.get(SecImportFilingRow, (workspace, work.filing_id), with_for_update=True)
    if filing is None:
        raise SecSourceUnavailableError
    job = session.get(SecImportJobRow, (workspace, filing.job_id), with_for_update=True)
    item = session.get(
        SecImportItemRow, (workspace, filing.job_id, work.position), with_for_update=True
    )
    if job is None or item is None:
        raise SecSourceUnavailableError
    doc = work.resolved.document
    if (
        item.cik != filing.cik
        or item.accession_number != filing.accession_number
        or filing.filing_date != work.resolved.filing.filing_date
        or item.cik != doc.cik
        or item.accession_number != doc.accession_number
        or item.filename != doc.filename
        or item.sequence != doc.sequence
        or item.document_type != doc.document_type
    ):
        raise SecSourceConflictError("SEC selection changed")
    source = session.get(
        SecDocumentSourceRow,
        (workspace, item.accession_number, item.filename),
        with_for_update=True,
    )
    rows = _WorkRows(job, filing, item, source)
    rows.require_lease(work, _now(session))
    return rows


def _settle(job: SecImportJobRow, item: SecImportItemRow, charged: int | None) -> None:
    reserved = item.reserved_bytes
    if charged is None:
        charged = reserved
    if not 0 <= charged <= reserved or not 0 < reserved <= job.reserved_bytes:
        raise SecSourceUnavailableError
    job.reserved_bytes -= reserved
    job.charged_bytes += charged
    item.reserved_bytes = 0


def _recover(session: Session, source: SecDocumentSourceRow) -> None:
    """An interrupted transfer may have consumed the entire durable reservation."""
    job = session.get(
        SecImportJobRow, (source.workspace_id, source.owner_job_id), with_for_update=True
    )
    item = session.scalar(
        select(SecImportItemRow)
        .where(
            SecImportItemRow.workspace_id == source.workspace_id,
            SecImportItemRow.job_id == source.owner_job_id,
            SecImportItemRow.cik == source.owner_cik,
            SecImportItemRow.accession_number == source.accession_number,
            SecImportItemRow.filename == source.filename,
        )
        .with_for_update()
    )
    if job is None or item is None:
        raise SecSourceUnavailableError
    _settle(job, item, None)


def _verify_metadata(
    source: SecDocumentSourceRow, work: SecSourceWork, actual: int | None = None
) -> None:
    check_source_metadata(
        work.resolved,
        archive_cik=source.archive_cik,
        sequence=source.sequence,
        document_type=source.document_type,
        index_size=source.size_bytes,
        actual_size=actual,
    )


def _reuse(
    session: Session,
    context: WorkspaceContext,
    rows: _WorkRows,
    source: SecDocumentSourceRow,
    work: SecSourceWork,
) -> SecSourceReuse:
    document_id, version_id = source.document_id, source.document_version_id
    if document_id is None or version_id is None or rows.item.reserved_bytes:
        raise SecSourceUnavailableError
    document = session.scalar(
        select(DocumentRow.id)
        .where(
            DocumentRow.workspace_id == context.workspace_id,
            DocumentRow.id == document_id,
            DocumentRow.current_version_id == version_id,
            DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
        )
        .with_for_update()
    )
    if document is None:
        raise SecSourceUnavailableError
    original = SqlAlchemyDocumentRepository(session).get_original_artifact(
        context, document_id, version_id
    )
    expected = "text/html" if work.is_html else OriginalMediaType.PDF
    if original is None or original.media_type != expected:
        raise SecSourceUnavailableError
    if work.is_html and (
        source.html_policy != "sec-html-v1" or source.original_sha256 != original.checksum_sha256
    ):
        raise SecSourceConflictError("SEC original provenance mismatch")
    _verify_metadata(source, work, original.byte_size)
    runs = SqlAlchemyProcessingRepository(session).list_latest_runs_for_versions(
        context, ProcessingStatusQuery(document_version_ids=(version_id,))
    )
    if not runs:
        raise SecSourceUnavailableError
    _record_issuer(session, context, rows, source, work, version_id)
    rows.item.document_version_id = version_id
    rows.item.status = "ALREADY_PRESENT"
    return SecSourceReuse(document_id, version_id, runs[0].state)


def _record_issuer(
    session: Session,
    context: WorkspaceContext,
    rows: _WorkRows,
    source: SecDocumentSourceRow,
    work: SecSourceWork,
    version_id: UUID,
) -> None:
    filing = work.resolved.filing
    issuer = session.get(
        SecSourceIssuerRow,
        (context.workspace_id, source.accession_number, source.filename, filing.cik),
    )
    now = _now(session)
    rows.require_lease(work, now)
    if issuer is None:
        session.add(
            SecSourceIssuerRow(
                workspace_id=context.workspace_id,
                accession_number=source.accession_number,
                filename=source.filename,
                cik=filing.cik,
                document_version_id=version_id,
                form=filing.form,
                filing_date=filing.filing_date,
                report_date=filing.report_date,
                acceptance_datetime=filing.acceptance_datetime,
                verified_at=now,
            )
        )
        session.flush()
    elif (
        issuer.form != filing.form
        or issuer.filing_date != filing.filing_date
        or (
            issuer.report_date is not None
            and filing.report_date is not None
            and issuer.report_date != filing.report_date
        )
        or (
            issuer.acceptance_datetime is not None
            and filing.acceptance_datetime is not None
            and issuer.acceptance_datetime != filing.acceptance_datetime
        )
    ):
        raise SecSourceConflictError("SEC issuer metadata conflict")
    if source.document_id is None:
        raise SecSourceUnavailableError
    assign_confirmed_group(session, context, filing.cik, source.document_id, version_id)


def provenance(receipt: HtmlReceipt) -> dict[str, str | int | None]:
    return dict(
        html_policy=receipt.request.policy,
        transfer_bytes=receipt.request.transfer_size,
        transfer_sha256=receipt.request.transfer_sha256,
        original_sha256=receipt.original_sha256,
        html_action=receipt.action,
        exclusion_start=receipt.start,
        exclusion_end=receipt.end,
    )


def bind_captured_source(
    session: Session,
    context: WorkspaceContext,
    claim: SecSourceClaim,
    *,
    document_id: UUID,
    version_id: UUID,
    byte_size: int,
    receipt: HtmlReceipt | None = None,
) -> None:
    """Finish an owned transfer inside the existing document capture transaction."""
    rows, source = lock_owned_source(session, context, claim)
    _verify_metadata(source, claim.work, byte_size)
    if claim.work.is_html != (receipt is not None):
        raise SecSourceConflictError("SEC receipt mismatch")
    if receipt is not None:
        if (
            receipt.original_size != byte_size
            or receipt.request.index_size != source.size_bytes
            or receipt.request.transfer_size > claim.budget.charged_bytes
        ):
            raise SecSourceConflictError("SEC transfer mismatch")
        for key, value in provenance(receipt).items():
            setattr(source, key, value)
    if not 0 < byte_size <= claim.budget.charged_bytes:
        raise SecSourceConflictError("SEC download accounting mismatch")
    source.document_id = document_id
    source.document_version_id = version_id
    source.owner_job_id = None
    source.owner_cik = None
    source.claim_token = None
    source.claim_expires_at = None
    session.flush()
    _record_issuer(session, context, rows, source, claim.work, version_id)
    _settle(rows.job, rows.item, claim.budget.charged_bytes)
    rows.item.document_version_id = version_id
    rows.item.status = "CAPTURED"
    session.flush()
    # Both locked leases must still cover the final writes.
    now = _now(session)
    if (
        claim.expires_at <= now
        or rows.filing.lease_expires_at is None
        or rows.filing.lease_expires_at <= now
    ):
        raise SecSourceUnavailableError


class SecSourceReservations:
    def __init__(self, sessions: SessionFactory, limits: SecDownloadLimits) -> None:
        self._sessions = sessions
        self._limits = limits

    def reserve(
        self, context: WorkspaceContext, work: SecSourceWork
    ) -> SecSourceClaim | SecSourceReuse:
        with transactional_session(self._sessions) as session:
            rows = _lock(session, context, work)
            source = rows.source
            doc = work.resolved.document
            if source is not None:
                if source.document_version_id is not None:
                    return _reuse(session, context, rows, source, work)
                _verify_metadata(source, work)
                if source.claim_expires_at is None or source.claim_expires_at > _now(session):
                    raise SecSourceBusyError
                _recover(session, source)
                source.generation += 1
                if source.size_bytes is None:
                    source.size_bytes = doc.size_bytes
            else:
                source = SecDocumentSourceRow(
                    workspace_id=context.workspace_id,
                    accession_number=doc.accession_number,
                    filename=doc.filename,
                    sequence=doc.sequence,
                    document_type=doc.document_type,
                    archive_cik=doc.archive_cik,
                    size_bytes=doc.size_bytes,
                    generation=1,
                )
            if rows.item.reserved_bytes:
                raise SecSourceUnavailableError
            expires = rows.require_lease(work, _now(session))
            budget = self._limits.reserve(
                source.size_bytes, charged=rows.job.charged_bytes, reserved=rows.job.reserved_bytes
            )
            rows.job.reserved_bytes += budget.remaining
            rows.item.reserved_bytes = budget.remaining
            source.owner_job_id = rows.job.id
            source.owner_cik = doc.cik
            source.claim_expires_at = expires
            source.claim_token = uuid4()
            if rows.source is None:
                session.add(source)
            return SecSourceClaim(
                context.workspace_id, work, source.generation, source.claim_token, expires, budget
            )

    def recover_expired(self, context: WorkspaceContext, work: SecSourceWork) -> bool:
        """Settle an abandoned item even when no allowance remains for a new attempt."""
        with transactional_session(self._sessions) as session:
            rows = _lock(session, context, work)
            source = rows.source
            if (
                source is None
                or source.owner_job_id != rows.job.id
                or source.owner_cik != rows.filing.cik
                or source.claim_expires_at is None
                or source.claim_expires_at > _now(session)
            ):
                return False
            _settle(rows.job, rows.item, None)
            session.delete(source)
            return True

    def release(
        self, context: WorkspaceContext, claim: SecSourceClaim, *, uncertain: bool = False
    ) -> None:
        """Release a failed transfer. Successful capture settles in its own transaction."""
        with transactional_session(self._sessions) as session:
            rows, source = lock_owned_source(session, context, claim)
            _settle(rows.job, rows.item, None if uncertain else claim.budget.charged_bytes)
            session.delete(source)


def lock_owned_source(
    session: Session, context: WorkspaceContext, claim: SecSourceClaim
) -> tuple[_WorkRows, SecDocumentSourceRow]:
    """Revalidate both fences inside the caller's final transaction."""
    if context.workspace_id != claim.workspace_id:
        raise SecSourceUnavailableError
    rows = _lock(session, context, claim.work)
    source = rows.source
    if (
        source is None
        or source.claim_token != claim.token
        or source.generation != claim.generation
        or source.owner_job_id != rows.job.id
        or source.owner_cik != rows.filing.cik
        or source.claim_expires_at != claim.expires_at
        or claim.expires_at <= _now(session)
        or not rows.item.reserved_bytes
        or rows.item.reserved_bytes != claim.budget.remaining + claim.budget.charged_bytes
    ):
        raise SecSourceUnavailableError
    _verify_metadata(source, claim.work)
    return rows, source
