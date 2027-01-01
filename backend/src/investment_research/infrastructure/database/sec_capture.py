"""Join a verified SEC transfer to the existing immutable archive transaction."""

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from functools import partial
from time import monotonic
from typing import Protocol

from sqlalchemy import DateTime, func, or_, select
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.sec_sources import (
    bind_captured_source,
    lock_owned_source,
    lock_source_workspace,
    provenance,
)
from investment_research.infrastructure.database.session import (
    SessionFactory,
    transactional_session,
)
from investment_research.infrastructure.database.unit_of_work import sqlalchemy_capture_unit_of_work
from investment_research.modules.documents.application import CaptureDocumentService
from investment_research.modules.documents.contracts import (
    CaptureDocumentResult,
    DocumentCaptureMetadata,
    PdfCaptureInput,
)
from investment_research.modules.documents.domain import (
    DocumentLifecycleState,
    OriginalArtifact,
)
from investment_research.modules.documents.persistence import DocumentRow, OriginalArtifactRow
from investment_research.modules.documents.ports import (
    CaptureCommitUncertainError,
    CaptureUnitOfWork,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.ports import DocumentParserError, ParserTransportError
from investment_research.modules.sec import SecDeadlineError, SecTransportError
from investment_research.modules.sec.categories import sec_document_category
from investment_research.modules.sec.contracts import SecResolvedDocument
from investment_research.modules.sec.downloads import (
    SecInvalidOriginalError,
    SecPdfDownloader,
    SecTransferBudget,
    SecUnsupportedFormatError,
)
from investment_research.modules.sec.html_transfer import (
    HtmlAdmission,
    HtmlAdmitter,
    HtmlReceipt,
    candidate,
)
from investment_research.modules.sec.persistence import SecDocumentSourceRow
from investment_research.modules.sec.sources import (
    SecSourceClaim,
    SecSourceConflictError,
    SecSourceUnavailableError,
)


class HtmlStager(Protocol):
    def stage_html(
        self, resolved: SecResolvedDocument, *, budget: SecTransferBudget, execution_deadline: float
    ) -> bytes: ...


class SecCaptureRolledBackError(SecTransportError):
    """The failed commit was confirmed absent while the original claim was still owned."""


class SecArchiveCapture:
    def __init__(
        self,
        sessions: SessionFactory,
        downloader: SecPdfDownloader,
        archive: CaptureDocumentService,
        *,
        stager: HtmlStager | None = None,
        admitter: HtmlAdmitter | None = None,
        character_limit: int = 2_000_000,
    ) -> None:
        self._stager = stager
        self._admitter = admitter
        self._character_limit = character_limit
        self._sessions = sessions
        self._downloader = downloader
        self._archive = archive

    def capture(
        self,
        context: WorkspaceContext,
        claim: SecSourceClaim,
        *,
        execution_deadline: float,
    ) -> CaptureDocumentResult:
        """Caller owns attempts and failure settlement. Never hold a lock over network I/O."""
        resolved = claim.work.resolved
        filing, doc = resolved.filing, resolved.document
        claim.work.validate_target()
        # An exhibit gets its final category with its first extracted text.
        category = sec_document_category(doc.document_type)
        metadata = DocumentCaptureMetadata(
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
        deadline = min(execution_deadline, start + remaining)
        with ExitStack() as stack:
            receipt = None
            pdf = None
            if claim.work.is_html:
                content, receipt = self._stage(claim, deadline)
                digest, size = receipt.original_sha256, receipt.original_size
            else:
                pdf = stack.enter_context(
                    self._downloader.download_pdf(
                        resolved, budget=claim.budget, execution_deadline=deadline
                    )
                )
                digest, size = pdf.sha256, pdf.size_bytes

            @contextmanager
            def transaction(
                result: CaptureDocumentResult, original: OriginalArtifact
            ) -> Iterator[CaptureUnitOfWork]:
                if original.checksum_sha256 != digest or original.byte_size != size:
                    raise SecSourceConflictError("SEC download and stored original differ")

                def finalize(session: Session) -> None:
                    bind = (
                        bind_captured_source
                        if receipt is None
                        else partial(bind_captured_source, receipt=receipt)
                    )
                    bind(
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
                    self._reconcile(context, claim, result, original, receipt)

            if pdf is None:
                return self._archive.capture_sec_html(
                    context, metadata, content, transaction=transaction
                )
            pdf_input = PdfCaptureInput(
                filename=doc.filename,
                media_type="application/pdf",
                title=metadata.title,
                document_type=category,
            )
            return self._archive.capture_pdf(
                context, pdf_input, pdf.stream, transaction=transaction
            )

    def _stage(self, claim: SecSourceClaim, deadline: float) -> tuple[bytes, HtmlReceipt]:
        resolved = claim.work.resolved
        expected = resolved.document.size_bytes
        if self._stager is None or self._admitter is None or not expected:
            raise SecUnsupportedFormatError("HTML admission disabled")
        allowance = claim.budget.remaining
        body = self._stager.stage_html(resolved, budget=claim.budget, execution_deadline=deadline)
        if monotonic() >= deadline:
            raise SecDeadlineError("SEC staging deadline")
        try:
            request = HtmlAdmission.create(body, expected, allowance, self._character_limit)
            receipt = self._admitter.admit(body, request, deadline=deadline)
            original, verified = candidate(body, request)
        except ParserTransportError:
            raise SecTransportError("HTML admission unavailable") from None
        except ValueError, DocumentParserError:
            raise SecInvalidOriginalError("HTML admission failed") from None
        if receipt != verified or allowance - claim.budget.remaining < len(body):
            raise SecInvalidOriginalError("invalid HTML receipt")
        if monotonic() >= deadline:
            raise SecDeadlineError("SEC admission deadline")
        return original, verified

    def _reconcile(
        self,
        context: WorkspaceContext,
        claim: SecSourceClaim,
        result: CaptureDocumentResult,
        original: OriginalArtifact,
        receipt: HtmlReceipt | None,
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
                        or (
                            receipt is not None
                            and (
                                source.size_bytes != receipt.original_size
                                or any(
                                    getattr(source, key) != value
                                    for key, value in provenance(receipt).items()
                                )
                            )
                        )
                    ):
                        raise SecSourceUnavailableError
                    committed = True
        except BaseException:
            # The archive compensates other exceptions. Preserve the object if the
            # reconciliation read itself failed or the claim was superseded.
            raise CaptureCommitUncertainError("SEC capture outcome is uncertain") from None
        if not committed:
            raise SecCaptureRolledBackError("SEC capture rolled back")
