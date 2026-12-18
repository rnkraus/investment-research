"""Join a verified SEC transfer to the existing immutable archive transaction."""

from collections.abc import Iterator
from contextlib import contextmanager
from time import monotonic

from sqlalchemy import DateTime, func, or_, select
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.sec_sources import (
    bind_captured_source,
    lock_owned_source,
    lock_source_workspace,
)
from investment_research.infrastructure.database.session import (
    SessionFactory,
    transactional_session,
)
from investment_research.infrastructure.database.unit_of_work import sqlalchemy_capture_unit_of_work
from investment_research.modules.documents.application import CaptureDocumentService
from investment_research.modules.documents.contracts import CaptureDocumentResult, PdfCaptureInput
from investment_research.modules.documents.domain import (
    DocumentCategory,
    DocumentLifecycleState,
    OriginalArtifact,
)
from investment_research.modules.documents.persistence import DocumentRow, OriginalArtifactRow
from investment_research.modules.documents.ports import (
    CaptureCommitUncertainError,
    CaptureUnitOfWork,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.sec.downloads import SecPdfDownloader
from investment_research.modules.sec.persistence import SecDocumentSourceRow
from investment_research.modules.sec.sources import (
    SecSourceClaim,
    SecSourceConflictError,
    SecSourceUnavailableError,
)


class SecCaptureRolledBackError(Exception):
    """The failed commit was confirmed absent while the original claim was still owned."""


class SecArchiveCapture:
    def __init__(
        self,
        sessions: SessionFactory,
        downloader: SecPdfDownloader,
        archive: CaptureDocumentService,
    ) -> None:
        self._sessions = sessions
        self._downloader = downloader
        self._archive = archive

    def capture(
        self,
        context: WorkspaceContext,
        claim: SecSourceClaim,
        *,
        category: DocumentCategory,
        execution_deadline: float,
    ) -> CaptureDocumentResult:
        """Caller owns attempts and failure settlement. Never hold a lock over network I/O."""
        resolved = claim.work.resolved
        filing, doc = resolved.filing, resolved.document
        claim.work.validate_target()
        metadata = PdfCaptureInput(
            filename=doc.filename,
            media_type="application/pdf",
            document_type=category,
            title=(f"SEC {filing.form} · CIK {filing.cik} · {filing.filing_date} · {doc.filename}")[
                :300
            ],
        )
        start = monotonic()
        with transactional_session(self._sessions) as session:
            lock_owned_source(session, context, claim)
            now = session.execute(
                select(func.clock_timestamp(type_=DateTime(timezone=True)))
            ).scalar_one()
            remaining = (claim.expires_at - now).total_seconds()
        if remaining <= 0:
            raise SecSourceUnavailableError
        with self._downloader.download_pdf(
            resolved,
            budget=claim.budget,
            execution_deadline=min(execution_deadline, start + remaining),
        ) as pdf:

            @contextmanager
            def transaction(
                result: CaptureDocumentResult, original: OriginalArtifact
            ) -> Iterator[CaptureUnitOfWork]:
                if original.checksum_sha256 != pdf.sha256 or original.byte_size != pdf.size_bytes:
                    raise SecSourceConflictError("SEC download and stored original differ")

                def finalize(session: Session) -> None:
                    bind_captured_source(
                        session,
                        context,
                        claim,
                        document_id=result.document_id,
                        version_id=result.document_version_id,
                        byte_size=original.byte_size,
                    )

                try:
                    with sqlalchemy_capture_unit_of_work(
                        self._sessions, finalize=finalize
                    ) as repositories:
                        yield repositories
                except CaptureCommitUncertainError:
                    self._reconcile(context, claim, result, original)

            return self._archive.capture_pdf(context, metadata, pdf.stream, transaction=transaction)

    def _reconcile(
        self,
        context: WorkspaceContext,
        claim: SecSourceClaim,
        result: CaptureDocumentResult,
        original: OriginalArtifact,
    ) -> None:
        """Only positive evidence of rollback allows exact-object compensation."""
        try:
            with transactional_session(self._sessions) as session:
                # The prior transaction held this lock through COMMIT. Wait for its outcome
                # before taking a fresh READ COMMITTED snapshot on another transaction.
                lock_source_workspace(session, context.workspace_id)
                stored = session.scalars(
                    select(OriginalArtifactRow)
                    .where(
                        OriginalArtifactRow.workspace_id == context.workspace_id,
                        or_(
                            OriginalArtifactRow.id == original.id,
                            OriginalArtifactRow.storage_key == original.storage_key,
                        ),
                    )
                    .with_for_update()
                ).one_or_none()
                if stored is None:
                    lock_owned_source(session, context, claim)
                    committed = False
                else:
                    doc = claim.work.resolved.document
                    source = session.get(
                        SecDocumentSourceRow,
                        (context.workspace_id, doc.accession_number, doc.filename),
                        with_for_update=True,
                    )
                    document = session.scalar(
                        select(DocumentRow.id)
                        .where(
                            DocumentRow.workspace_id == context.workspace_id,
                            DocumentRow.id == result.document_id,
                            DocumentRow.current_version_id == result.document_version_id,
                            DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
                        )
                        .with_for_update()
                    )
                    if (
                        stored.to_domain() != original
                        or source is None
                        or document is None
                        or source.document_id != result.document_id
                        or source.document_version_id != result.document_version_id
                    ):
                        raise SecSourceUnavailableError
                    committed = True
        except BaseException:
            # The archive compensates other exceptions. Preserve the object if the
            # reconciliation read itself failed or the claim was superseded.
            raise CaptureCommitUncertainError("SEC capture outcome is uncertain") from None
        if not committed:
            raise SecCaptureRolledBackError("SEC capture rolled back")
