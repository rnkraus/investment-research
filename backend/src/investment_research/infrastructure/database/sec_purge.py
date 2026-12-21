"""Remove scoped SEC provenance in the canonical document purge transaction."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, delete, select, tuple_, update
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.sec_execution import resume_after_purge
from investment_research.modules.delivery.domain import DeliveryErrorCategory, OutboxState
from investment_research.modules.delivery.persistence import OutboxEventRow
from investment_research.modules.sec.persistence import (
    SecDocumentSourceRow,
    SecImportFilingRow,
    SecImportItemRow,
    SecImportJobRow,
    SecImportTombstoneRow,
    SecSourceIssuerRow,
)


def purge_sec_sources(
    session: Session, workspace: UUID, document_id: UUID, completed_at: datetime
) -> None:
    """Caller holds admission, source, pending document and deletion receipt locks."""
    source = SecDocumentSourceRow
    keys = (
        session.execute(
            select(source.accession_number, source.filename)
            .where(source.workspace_id == workspace, source.document_id == document_id)
            .with_for_update()
        )
        .tuples()
        .all()
    )
    if not keys:
        return
    item, filing, event = SecImportItemRow, SecImportFilingRow, OutboxEventRow
    # Match the exact source even on jobs which have not resolved the selection yet.
    affected = and_(
        item.workspace_id == workspace, tuple_(item.accession_number, item.filename).in_(keys)
    )
    grouped = select(filing.id).join(
        item,
        and_(
            filing.workspace_id == item.workspace_id,
            filing.job_id == item.job_id,
            filing.cik == item.cik,
            filing.accession_number == item.accession_number,
        ),
    )
    targets = grouped.where(affected)

    # Match worker claim order (delivery before filing). Only a filing with no
    # surviving selections loses its entire delivery history linkage.
    session.execute(
        select(event.event_id)
        .where(event.workspace_id == workspace, event.sec_filing_id.in_(targets))
        .order_by(event.event_id)
        .with_for_update()
    ).all()
    groups = session.scalars(
        select(filing)
        .where(filing.workspace_id == workspace, filing.id.in_(targets))
        .order_by(filing.id)
        .with_for_update()
    ).all()
    job_ids = {group.job_id for group in groups}
    jobs = session.scalars(
        select(SecImportJobRow)
        .where(SecImportJobRow.workspace_id == workspace, SecImportJobRow.id.in_(job_ids))
        .order_by(SecImportJobRow.id)
        .with_for_update()
    ).all()
    session.execute(delete(item).where(affected))
    # Resolve surviving siblings in bulk. A source may be referenced by many
    # completed confirmations, but only active leases need individual repair.
    survivors = set(
        session.scalars(
            grouped.where(filing.workspace_id == workspace, filing.job_id.in_(job_ids)).distinct()
        )
    )
    empty_ids = {group.id for group in groups if group.id not in survivors}
    if empty_ids:
        session.execute(
            update(event)
            .where(event.workspace_id == workspace, event.sec_filing_id.in_(empty_ids))
            .values(
                state=OutboxState.CANCELLED,
                sec_filing_id=None,
                next_attempt_at=None,
                lease_id=None,
                lease_expires_at=None,
                last_error_category=DeliveryErrorCategory.SOURCE_INELIGIBLE,
            )
        )
        session.execute(
            delete(filing).where(filing.workspace_id == workspace, filing.id.in_(empty_ids))
        )
    for group in groups:
        if group.id in survivors and group.lease_token is not None:
            resume_after_purge(session, group)

    retained_jobs = set(
        session.scalars(
            select(filing.job_id)
            .where(filing.workspace_id == workspace, filing.job_id.in_(job_ids))
            .distinct()
        )
    )
    for job in jobs:
        if job.request_id is not None:
            session.add(
                SecImportTombstoneRow(
                    workspace_id=workspace, request_id=job.request_id, purged_at=completed_at
                )
            )
        if job.id in retained_jobs:
            job.request_id = None
            job.fingerprint = None
        else:
            session.delete(job)
    session.flush()
    issuer = SecSourceIssuerRow
    session.execute(
        delete(issuer).where(
            issuer.workspace_id == workspace,
            tuple_(issuer.accession_number, issuer.filename).in_(keys),
        )
    )
    session.execute(
        delete(source).where(source.workspace_id == workspace, source.document_id == document_id)
    )
