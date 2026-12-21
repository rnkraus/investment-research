"""End-to-end SEC capture with PostgreSQL and synthetic PDF and HTML transfers."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from time import monotonic
from uuid import uuid4

import pytest
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from investment_research.infrastructure.database import sec_capture
from investment_research.infrastructure.database.sec_capture import (
    SecArchiveCapture,
    SecCaptureRolledBackError,
)
from investment_research.infrastructure.database.sec_status import PostgresSecImportMonitor
from investment_research.infrastructure.database.session import (
    SessionFactory,
    create_session_factory,
)
from investment_research.infrastructure.database.unit_of_work import (
    create_capture_unit_of_work_factory,
    sqlalchemy_capture_unit_of_work,
)
from investment_research.infrastructure.object_storage.local import LocalObjectStorage
from investment_research.infrastructure.parsing.isolation import IsolatedParseRunner
from investment_research.modules.delivery.domain import OutboxKind
from investment_research.modules.delivery.persistence import OutboxEventRow
from investment_research.modules.documents.application import CaptureDocumentService
from investment_research.modules.documents.domain import DocumentCategory
from investment_research.modules.documents.persistence import (
    DocumentRow,
    DocumentVersionRow,
    OriginalArtifactRow,
)
from investment_research.modules.documents.ports import (
    CaptureCommitUncertainError,
    CaptureUnitOfWork,
)
from investment_research.modules.processing.persistence import ProcessingRunRow
from investment_research.modules.sec.contracts import SecResolvedDocument
from investment_research.modules.sec.downloads import SecTransferBudget
from investment_research.modules.sec.html_transfer import HtmlAdmission, HtmlReceipt
from investment_research.modules.sec.import_status import SecImportStatusService
from investment_research.modules.sec.persistence import (
    SecDocumentSourceRow,
    SecImportFilingRow,
    SecImportItemRow,
    SecImportJobRow,
    SecSourceIssuerRow,
)
from investment_research.modules.sec.sources import (
    SecSourceClaim,
    SecSourceReuse,
    SecSourceUnavailableError,
)
from tests.fakes import RecordingProcessingDispatcher
from tests.integration.test_sec_confirmation_postgresql import workspace
from tests.integration.test_sec_sources_postgresql import service, start
from tests.unit.test_sec_capture import SyntheticDownloader

BODY = b"%PDF-1.7\nsynthetic\n%%EOF".ljust(2048, b" ")


HTML = b"<html><body><p>Revenue grew.</p></body></html>".ljust(2048, b" ")
SCRIPT = b'<script src="/abc/xyz"></script>'
RAW = HTML.replace(b"</body>", SCRIPT + b"</body>")


class SyntheticHtml:
    calls = 0

    def stage_html(
        self, resolved: SecResolvedDocument, *, budget: SecTransferBudget, execution_deadline: float
    ) -> bytes:
        self.calls += 1
        budget.charge(len(RAW))
        return RAW

    def admit(self, body: bytes, request: HtmlAdmission, *, deadline: float) -> HtmlReceipt:
        return IsolatedParseRunner(timeout_seconds=20, max_concurrent_children=1).admit(
            body, request
        )


@pytest.mark.parametrize("html", [False, True])
@pytest.mark.parametrize(
    "scenario", ["success", "lost_ack", "lost_rollback", "stale", "after_binding"]
)
def test_sec_capture_transaction(
    integration_database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
    html: bool,
) -> None:
    engine = integration_database_engine
    context = workspace(engine)
    scope = context.workspace_id
    sessions = create_session_factory(engine)
    reservations = service(engine)
    work = start(engine, context, html=html)
    claim = reservations.reserve(context, work)
    assert isinstance(claim, SecSourceClaim)
    claim.budget.charge(32)
    dispatcher = RecordingProcessingDispatcher()
    archive = CaptureDocumentService(
        object_storage=LocalObjectStorage(tmp_path / "objects"),
        unit_of_work_factory=create_capture_unit_of_work_factory(sessions),
        max_upload_bytes=4096,
        processing_dispatcher=dispatcher,
    )
    download = SyntheticDownloader(BODY)
    staged = SyntheticHtml() if html else None
    capture = SecArchiveCapture(sessions, download, archive, stager=staged, admitter=staged)

    @contextmanager
    def transaction(
        factory: SessionFactory, *, finalize: Callable[[Session], None]
    ) -> Iterator[CaptureUnitOfWork]:
        if scenario == "stale":
            # Simulate lease loss after transfer and object storage, before the final fence.
            with engine.begin() as conn:
                conn.execute(
                    update(SecImportFilingRow)
                    .where(
                        SecImportFilingRow.workspace_id == scope,
                        SecImportFilingRow.id == work.filing_id,
                    )
                    .values(lease_token=uuid4())
                )

        def close(session: Session) -> None:
            finalize(session)
            if scenario == "after_binding":
                raise RuntimeError("Rollback after binding")
            if scenario == "lost_rollback":
                raise CaptureCommitUncertainError

        with sqlalchemy_capture_unit_of_work(factory, finalize=close) as repos:
            yield repos
        if scenario == "lost_ack":
            raise CaptureCommitUncertainError

    if scenario != "success":
        monkeypatch.setattr(sec_capture, "sqlalchemy_capture_unit_of_work", transaction)
    if scenario in ("stale", "after_binding", "lost_rollback"):
        error = {
            "stale": SecSourceUnavailableError,
            "after_binding": RuntimeError,
            "lost_rollback": SecCaptureRolledBackError,
        }[scenario]
        with pytest.raises(error):
            capture.capture(
                context,
                claim,
                category=DocumentCategory.EARNINGS_BRIEF,
                execution_deadline=monotonic() + 60,
            )
        assert not dispatcher.jobs
        assert not list(tmp_path.rglob("*.pdf"))
        assert not list(tmp_path.rglob("*.html"))
        with Session(engine) as session:
            for model in (
                DocumentRow,
                DocumentVersionRow,
                OriginalArtifactRow,
                ProcessingRunRow,
                SecSourceIssuerRow,
            ):
                assert (
                    session.scalar(select(model.workspace_id).where(model.workspace_id == scope))
                    is None
                )
            assert (
                session.scalar(
                    select(OutboxEventRow.event_id).where(
                        OutboxEventRow.workspace_id == scope,
                        OutboxEventRow.kind == OutboxKind.PROCESS_DOCUMENT,
                    )
                )
                is None
            )
            source = session.scalars(
                select(SecDocumentSourceRow).where(SecDocumentSourceRow.workspace_id == scope)
            ).one()
            assert source.document_version_id is None and source.claim_token == claim.token
            item = session.scalars(
                select(SecImportItemRow).where(SecImportItemRow.workspace_id == scope)
            ).one()
            assert (item.status, item.reserved_bytes) == ("RUNNING", 4096)
        return

    result = capture.capture(
        context,
        claim,
        category=DocumentCategory.EARNINGS_BRIEF,
        execution_deadline=monotonic() + 60,
    )
    with pytest.raises(SecSourceUnavailableError):
        capture.capture(
            context,
            claim,
            category=DocumentCategory.EARNINGS_BRIEF,
            execution_deadline=monotonic() + 60,
        )
    assert download.calls == (0 if html else 1)
    if staged:
        assert staged.calls == 1
    assert (
        len(dispatcher.jobs) == 1
        and dispatcher.jobs[0].processing_run_id == result.processing_run_id
    )
    assert [path.read_bytes() for path in tmp_path.rglob("*.html" if html else "*.pdf")] == [
        HTML if html else BODY
    ]
    with Session(engine) as session:
        job = session.scalars(
            select(SecImportJobRow).where(SecImportJobRow.workspace_id == scope)
        ).one()
        captured_id = job.id
        assert (job.reserved_bytes, job.charged_bytes) == (0, len(RAW if html else BODY) + 32)
        captured_item = session.get(SecImportItemRow, (scope, job.id, 0))
        assert captured_item is not None
        assert (
            captured_item.status,
            captured_item.reserved_bytes,
            captured_item.document_version_id,
        ) == (
            "CAPTURED",
            0,
            result.document_version_id,
        )
        source = session.scalars(
            select(SecDocumentSourceRow).where(SecDocumentSourceRow.workspace_id == scope)
        ).one()
        assert source.claim_token is None and source.document_id == result.document_id
        if html:
            assert source.html_policy == "sec-html-v1" and source.html_action == "delivery_removed"
            assert source.transfer_sha256 == sha256(RAW).hexdigest()
            assert source.original_sha256 == sha256(HTML).hexdigest()
            assert source.transfer_bytes == len(RAW) and source.size_bytes == len(HTML)
            assert RAW[source.exclusion_start : source.exclusion_end] == SCRIPT
        issuer = session.scalars(
            select(SecSourceIssuerRow).where(SecSourceIssuerRow.workspace_id == scope)
        ).one()
        assert issuer.cik == work.resolved.filing.cik and issuer.form == work.resolved.filing.form
        assert issuer.filing_date == work.resolved.filing.filing_date
        original = session.get(OriginalArtifactRow, result.original_artifact_id)
        assert original is not None
        assert original.checksum_sha256 == (sha256(HTML).hexdigest() if html else download.digest)
        assert original.media_type == ("text/html" if html else "application/pdf")
        version = session.get(DocumentVersionRow, result.document_version_id)
        assert version is not None and version.published_at is None and version.available_at is None
    outcome = reservations.reserve(context, start(engine, context, "0000000043", html=html))
    assert outcome == SecSourceReuse(result.document_id, result.document_version_id, result.state)
    with Session(engine) as session:
        assert session.scalars(
            select(OutboxEventRow.target_id).where(
                OutboxEventRow.workspace_id == scope,
                OutboxEventRow.kind == OutboxKind.PROCESS_DOCUMENT,
            )
        ).all() == [result.processing_run_id]

        reused_id = session.scalars(
            select(SecImportJobRow.id).where(
                SecImportJobRow.workspace_id == scope, SecImportJobRow.id != captured_id
            )
        ).one()
    monitor = SecImportStatusService(PostgresSecImportMonitor(sessions))
    for job_id, expected in ((captured_id, "CAPTURED"), (reused_id, "ALREADY_PRESENT")):
        snapshot = monitor.status(context, job_id)
        assert snapshot.progress.status == "COMPLETED"
        entry = snapshot.items[0]
        assert entry.status == expected and not entry.can_retry
        assert entry.document_id == result.document_id
        assert entry.document_version_id == result.document_version_id
        assert entry.processing_state == result.state
    assert download.calls == (0 if html else 1)
    if staged:
        assert staged.calls == 1
