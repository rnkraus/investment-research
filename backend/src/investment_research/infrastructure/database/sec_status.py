"""Single-statement status reads and workspace-serialized SEC recovery."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from itertools import groupby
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
from investment_research.modules.sec.import_contracts import (
    SecImportLabel,
    SecImportSnapshot,
    SecImportStatusItem,
    SecImportSummary,
)
from investment_research.modules.sec.import_status import (
    ArchiveStatus,
    RecoveryTransaction,
    SecImportNotFoundError,
    can_retry,
)
from investment_research.modules.sec.persistence import (
    SecDocumentSourceRow,
    SecImportFilingRow,
    SecImportItemRow,
    SecImportJobRow,
)

RECENT_IMPORT_LIMIT = 20
_OPEN = ("PENDING", "RUNNING", "RETRY_WAIT")


def _snapshots(
    session: Session, workspace: UUID, import_id: UUID | None
) -> Iterator[tuple[datetime, SecImportSnapshot]]:
    """Limit jobs before joining items. One statement keeps labels and progress consistent."""
    job = SecImportJobRow
    job_item = SecImportItemRow
    open_job = (
        select(job_item.position)
        .where(
            job_item.workspace_id == job.workspace_id,
            job_item.job_id == job.id,
            job_item.status.in_(_OPEN),
        )
        .exists()
        .label("is_open")
    )
    jobs = select(job.id, job.created_at, open_job).where(job.workspace_id == workspace)
    if import_id is None:
        jobs = jobs.order_by(open_job.desc(), job.created_at.desc(), job.id.desc()).limit(
            RECENT_IMPORT_LIMIT
        )
    else:
        jobs = jobs.where(job.id == import_id)
    selected = jobs.subquery()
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
        select(
            item,
            filing.id,
            filing.lease_token,
            source.document_id,
            DocumentRow.id,
            latest,
            filing.filing_date,
            selected.c.created_at.label("job_created_at"),
        )
        .select_from(item)
        .join(selected, selected.c.id == item.job_id)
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
                (
                    item.document_version_id.is_(None)
                    | (item.document_version_id == source.document_version_id)
                ),
                DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
            ),
        )
        .where(item.workspace_id == workspace)
        .order_by(
            selected.c.is_open.desc(),
            selected.c.created_at.desc(),
            item.job_id.desc(),
            item.position,
        )
    ).all()
    for key, group in groupby(rows, key=lambda row: row[0].job_id):
        entries = list(group)
        busy = {
            fid
            for entry, fid, token, _, _, _, _, _ in entries
            if token is not None or entry.status in _OPEN
        }
        items = []
        for entry, fid, _, bound, active, state, filing_date, _ in entries:
            captured = entry.document_version_id is not None
            unavailable = bound is not None and active is None
            if captured and active is None:
                # Never expose IDs for deleted or superseded versions.
                items.append(
                    SecImportStatusItem(
                        position=entry.position,
                        label=None,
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
                        label=None
                        if unavailable or entry.error == "SOURCE_UNAVAILABLE"
                        else SecImportLabel(
                            cik=entry.cik,
                            accession_number=entry.accession_number,
                            filing_date=filing_date,
                            document_type=entry.document_type,
                            sequence=str(entry.sequence),
                        ),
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
        yield entries[0][-1], SecImportSnapshot(import_id=key, items=tuple(items))


def _snapshot(session: Session, workspace: UUID, import_id: UUID) -> SecImportSnapshot:
    record = next(_snapshots(session, workspace, import_id), None)
    if record is None:
        raise SecImportNotFoundError
    return record[1]


class PostgresSecImportMonitor:
    def __init__(self, sessions: SessionFactory) -> None:
        self._sessions = sessions

    def archived_files(self, context: WorkspaceContext, accession: str) -> dict[str, ArchiveStatus]:
        """Resolve all retained files for one filing independently of its issuer and job history."""
        source, run = SecDocumentSourceRow, ProcessingRunRow
        latest = (
            select(run.state)
            .where(
                run.workspace_id == source.workspace_id,
                run.document_version_id == source.document_version_id,
            )
            .order_by(*latest_processing_run_order())
            .limit(1)
            .correlate(source)
            .scalar_subquery()
        )
        statement = (
            select(source.filename, latest)
            .join(
                DocumentRow,
                and_(
                    DocumentRow.workspace_id == source.workspace_id,
                    DocumentRow.id == source.document_id,
                    DocumentRow.current_version_id == source.document_version_id,
                    DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
                ),
            )
            .where(
                source.workspace_id == context.workspace_id, source.accession_number == accession
            )
        )
        with self._sessions() as session:
            return {
                filename: "PROCESSING_FAILED" if state == "FAILED" else "ARCHIVED"
                for filename, state in session.execute(statement)
            }

    def recent(self, context: WorkspaceContext) -> tuple[SecImportSummary, ...]:
        with self._sessions() as session:
            return tuple(
                SecImportSummary.from_snapshot(created, snapshot)
                for created, snapshot in _snapshots(session, context.workspace_id, None)
            )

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
