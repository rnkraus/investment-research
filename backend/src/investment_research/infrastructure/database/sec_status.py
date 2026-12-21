"""Single-statement status reads and workspace-serialized SEC recovery."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.sec_admission import (
    count_open_imports,
    lock_admission_workspace,
)
from investment_research.infrastructure.database.sec_execution import schedule_filing
from investment_research.infrastructure.database.session import (
    SessionFactory,
    transactional_session,
)
from investment_research.modules.documents.domain import DocumentLifecycleState
from investment_research.modules.documents.persistence import DocumentRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.persistence import (
    ProcessingRunRow,
    latest_processing_run_order,
)
from investment_research.modules.sec.import_contracts import SecImportSnapshot, SecImportStatusItem
from investment_research.modules.sec.import_status import (
    RecoveryTransaction,
    SecImportNotFoundError,
    can_retry,
)
from investment_research.modules.sec.persistence import (
    SecDocumentSourceRow,
    SecImportFilingRow,
    SecImportItemRow,
)


def _snapshot(session: Session, workspace: UUID, import_id: UUID) -> SecImportSnapshot:
    item, filing, source = SecImportItemRow, SecImportFilingRow, SecDocumentSourceRow
    run = ProcessingRunRow
    latest = (
        select(run.state)
        .where(run.workspace_id == workspace, run.document_version_id == item.document_version_id)
        .order_by(*latest_processing_run_order())
        .limit(1)
        .correlate(item)
        .scalar_subquery()
    )
    rows = session.execute(
        select(item, filing.id, filing.lease_token, source.document_id, DocumentRow.id, latest)
        .select_from(item)
        .join(
            filing,
            and_(
                filing.workspace_id == item.workspace_id,
                filing.job_id == item.job_id,
                filing.cik == item.cik,
                filing.accession_number == item.accession_number,
            ),
        )
        .outerjoin(
            source,
            and_(
                source.workspace_id == item.workspace_id,
                source.accession_number == item.accession_number,
                source.filename == item.filename,
            ),
        )
        .outerjoin(
            DocumentRow,
            and_(
                DocumentRow.workspace_id == source.workspace_id,
                DocumentRow.id == source.document_id,
                DocumentRow.current_version_id == source.document_version_id,
                DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
            ),
        )
        .where(item.workspace_id == workspace, item.job_id == import_id)
        .order_by(item.position)
    ).all()
    if not rows:
        raise SecImportNotFoundError
    busy = {
        fid
        for entry, fid, token, _, _, _ in rows
        if token is not None or entry.status in ("PENDING", "RUNNING", "RETRY_WAIT")
    }
    items = []
    for entry, fid, _, bound, active, state in rows:
        captured = entry.document_version_id is not None
        unavailable = bound is not None and active is None
        if captured and active is None:
            # Never expose IDs for deleted or superseded versions.
            items.append(
                SecImportStatusItem(
                    position=entry.position,
                    status="FAILED",
                    attempts=entry.attempts,
                    manual_recoveries=entry.manual_recoveries,
                    error="SOURCE_UNAVAILABLE",
                    retry_at=None,
                    processing_state=None,
                    can_retry=False,
                )
            )
            continue
        items.append(
            SecImportStatusItem.model_validate(
                dict(
                    position=entry.position,
                    status=entry.status,
                    attempts=entry.attempts,
                    manual_recoveries=entry.manual_recoveries,
                    retry_at=entry.retry_at,
                    error=entry.error,
                    document_id=active if captured else None,
                    document_version_id=entry.document_version_id,
                    processing_state=state,
                    can_retry=not unavailable
                    and can_retry(
                        status=entry.status,
                        error=entry.error,
                        manual_recoveries=entry.manual_recoveries,
                        filing_idle=fid not in busy,
                    ),
                )
            )
        )
    return SecImportSnapshot(import_id=import_id, items=tuple(items))


class PostgresSecImportMonitor:
    def __init__(self, sessions: SessionFactory) -> None:
        self._sessions = sessions

    def read(self, context: WorkspaceContext, import_id: UUID) -> SecImportSnapshot:
        with self._sessions() as session:
            return _snapshot(session, context.workspace_id, import_id)

    @contextmanager
    def recovery(self, context: WorkspaceContext, import_id: UUID) -> Iterator[RecoveryTransaction]:
        workspace = context.workspace_id
        with transactional_session(self._sessions) as session:
            lock_admission_workspace(session, workspace)
            # All worker transitions take the filing lock before changing an item.
            # Read a fresh snapshot after waiting for any concurrent transitions.
            filing = SecImportFilingRow
            filings = session.scalars(
                select(filing)
                .where(filing.workspace_id == workspace, filing.job_id == import_id)
                .order_by(filing.id)
                .with_for_update()
            ).all()
            yield _Recovery(
                session, workspace, import_id, {(f.cik, f.accession_number): f for f in filings}
            )


class _Recovery:
    def __init__(
        self,
        session: Session,
        workspace: UUID,
        import_id: UUID,
        filings: dict[tuple[str, str], SecImportFilingRow],
    ) -> None:
        self.session = session
        self.workspace = workspace
        self.import_id = import_id
        self.filings = filings

    def snapshot(self) -> SecImportSnapshot:
        return _snapshot(self.session, self.workspace, self.import_id)

    def count_open_jobs(self) -> int:
        return count_open_imports(self.session, self.workspace)

    def schedule(self, positions: tuple[int, ...]) -> None:
        item = SecImportItemRow
        targets = self.session.scalars(
            select(item)
            .where(
                item.workspace_id == self.workspace,
                item.job_id == self.import_id,
                item.position.in_(positions),
            )
            .order_by(item.position)
            .with_for_update()
        ).all()
        if len(targets) != len(positions):
            raise SecImportNotFoundError
        groups = set()
        for entry in targets:
            entry.manual_recoveries += 1
            entry.status = "PENDING"
            entry.error = None
            groups.add((entry.cik, entry.accession_number))
        now = datetime.now(UTC)
        for key in sorted(groups):
            schedule_filing(self.session, self.filings[key], now, now)
