"""Recheck the current source, execution, provider ledger and delivery in one transaction."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4, uuid5

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from investment_research.modules.delivery.domain import OutboxEvent, OutboxKind
from investment_research.modules.delivery.persistence import OutboxEventRow
from investment_research.modules.documents.domain import DocumentLifecycleState, OriginalMediaType
from investment_research.modules.documents.persistence import DocumentRow, OriginalArtifactRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import (
    ProviderBudgetPolicy,
    utc_month_window,
)
from investment_research.modules.operations.domain import (
    ProviderOperationErrorCode,
    ProviderOperationKind,
    ProviderOperationState,
)
from investment_research.modules.operations.persistence import (
    ProviderOperationRow,
    SqlAlchemyProviderOperationRepository,
)
from investment_research.modules.processing.application import (
    M1_PROCESSING_PROFILE,
    ProcessingProfile,
    ProcessingRunConflictError,
    ProcessingRunUnavailableError,
    create_captured_processing_run,
    html_processing_profile,
)
from investment_research.modules.processing.domain import ProcessingRun, ProcessingState
from investment_research.modules.processing.html_chunking import (
    HTML_CHUNK_CONFIG,
    READABLE_CONFIGS,
    REVIEW_CONFIG,
    REVIEW_CONFIGS,
)
from investment_research.modules.processing.pdf_batch import (
    ConfirmPdfBatch,
    PdfBatchPreview,
    PdfBatchResult,
    PdfSelection,
)
from investment_research.modules.processing.pdf_preview import ConfirmPdfUpgrade, PdfLayoutPreview
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ProcessingRunRow,
    SqlAlchemyProcessingRepository,
    latest_processing_run_order,
)
from investment_research.modules.processing.retry import (
    ProcessingRecovery,
    RetryProcessing,
    resume_indexing,
    retry_allowed,
)
from investment_research.modules.sec.html_extraction import (
    NORMALIZATION,
    READABLE_PARSERS,
    RUN_PARSER,
    ExtractDiagnostics,
)
from investment_research.modules.sec.persistence import SecHtmlExtractionRow

from .outbox import SqlAlchemyOutboxRepository
from .pdf_batch import batch_status, preview_batch, queue_batch
from .pdf_preview import PreviousSpaces, preview_pdf
from .pdf_upgrade import queue_pdf
from .sec_extraction import ExtractionSummary, html_original
from .sec_sources import lock_source_workspace
from .session import SessionFactory


def _html_record(db: Session, run: ProcessingRun) -> SecHtmlExtractionRow | None:
    record = db.get(SecHtmlExtractionRow, (run.workspace_id, run.id))
    if (
        record is None
        or record.document_version_id != run.document_version_id
        or (run.parser_version, record.parser_version) not in READABLE_PARSERS
        or run.parser_config_version != NORMALIZATION
        or record.normalization_version != NORMALIZATION
    ):
        return None
    return record


def _review(db: Session, run: ProcessingRun, record: SecHtmlExtractionRow) -> tuple[str, bool]:
    """Explain a withheld extraction without returning stored text or CSS."""
    unavailable = ("HTML requires review before it can be indexed.", False)
    if record.block_manifest:
        return unavailable
    try:
        diagnostic = ExtractDiagnostics.model_validate(record.diagnostics)
    except ValueError:
        return unavailable
    scope, version = run.workspace_id, run.document_version_id
    original = db.scalar(html_original(scope, version))
    if (
        original is None
        or original.checksum_sha256 != record.original_sha256
        or original.byte_size != diagnostic.input_bytes
        or diagnostic.expected_status != record.status
        or diagnostic.withheld_ordinals
    ):
        return unavailable
    warnings = diagnostic.warnings
    if "sparse_text" in warnings or "empty" in warnings or not diagnostic.output_characters:
        message = "Too little searchable text."
        if "image_omitted" in warnings:
            message += " Text in images is not supported yet."
        return message, False
    if "mostly_excluded" in warnings:
        return "Too much text was excluded to index this document reliably.", False

    profile = html_processing_profile(M1_PROCESSING_PROFILE)
    # This upgrade only targets inline formatting. Never reparse published output.
    eligible = (
        # _html_record already verified the exact readable run/receipt pair.
        run.parser_version != RUN_PARSER
        and run.chunker_version == profile.chunker_version
        and run.chunking_config_version in READABLE_CONFIGS
        and "unsupported_css" in warnings
        and set(warnings)
        <= {
            "unsupported_css",
            "unknown_tag",
            "image_omitted",
            "text_free_translation",
            "text_free_indent",
        }
        and db.scalar(
            select(ChunkSetRow.id)
            .where(ChunkSetRow.workspace_id == scope, ChunkSetRow.document_version_id == version)
            .limit(1)
        )
        is None
        and db.scalar(
            select(ProviderOperationRow.processing_run_id)
            .where(
                ProviderOperationRow.workspace_id == scope,
                ProviderOperationRow.processing_run_id == run.id,
            )
            .limit(1)
        )
        is None
    )
    return "HTML formatting requires review before indexing.", eligible


def _published(db: Session, run: ProcessingRun, media: str) -> bool:
    """Only reuse active output. Never send withheld HTML or inactive chunks."""
    scope = run.workspace_id
    if media == "text/html":
        extraction = _html_record(db, run)
        if extraction is None or extraction.status not in (
            "SUCCESS",
            "SUCCESS_WITH_WARNINGS",
        ):
            return False
    elif any(run.parser_version == pair[0] for pair in READABLE_PARSERS) or media not in tuple(
        OriginalMediaType
    ):
        return False
    return (
        db.scalar(
            select(ChunkSetRow.id)
            .join(ChunkRow, ChunkRow.chunk_set_id == ChunkSetRow.id)
            .where(
                ChunkSetRow.workspace_id == scope,
                ChunkSetRow.processing_run_id == run.id,
                ChunkSetRow.document_version_id == run.document_version_id,
                ChunkSetRow.lexical_config_version == run.lexical_config_version,
                ChunkSetRow.chunker_version == run.chunker_version,
                ChunkSetRow.chunking_config_version == run.chunking_config_version,
                ChunkSetRow.is_active.is_(True),
                ChunkRow.workspace_id == scope,
                ChunkRow.processing_run_id == run.id,
                ChunkRow.document_version_id == run.document_version_id,
            )
            .limit(1)
        )
        is not None
    )


def _rejected(db: Session, run: ProcessingRun) -> bool:
    """Do not replay completed batches or calls of uncertain outcome."""
    op = ProviderOperationRow
    attempts = db.execute(
        select(op.state, op.safe_error_code).where(
            op.workspace_id == run.workspace_id,
            op.processing_run_id == run.id,
            op.operation == ProviderOperationKind.DOCUMENT_EMBEDDING,
        )
    ).all()
    return bool(attempts) and all(
        state == ProviderOperationState.FAILED and code == ProviderOperationErrorCode.CONFIGURATION
        for state, code in attempts
    )


@dataclass(frozen=True, slots=True)
class PostgresProcessingRecovery:
    sessions: SessionFactory
    enabled: bool
    include_sec_html: bool
    review_sec_notices: bool = False

    enable_pdf_upgrade: bool = False

    previous_pdf_spaces: PreviousSpaces = frozenset()

    # Offers to read outdated PDFs again with this profile. None keeps it off (ADR-0027).
    pdf_profile: ProcessingProfile | None = None

    @property
    def _pdf_updates(self) -> bool:
        return self.enable_pdf_upgrade or self.pdf_profile is not None

    def preview_pdf_batch(
        self, context: WorkspaceContext, selection: PdfSelection, budget: ProviderBudgetPolicy
    ) -> PdfBatchPreview:
        if not self.enabled:
            raise ProcessingRunUnavailableError
        with self.sessions.begin() as db:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            return preview_batch(
                db,
                context,
                selection,
                budget,
                enabled=self._pdf_updates,
                previous_spaces=self.previous_pdf_spaces,
                reread=self.pdf_profile,
            )

    def queue_pdf_batch(
        self, context: WorkspaceContext, command: ConfirmPdfBatch, budget: ProviderBudgetPolicy
    ) -> PdfBatchResult:
        if not self.enabled or not self._pdf_updates:
            raise ProcessingRunUnavailableError
        with self.sessions.begin() as db:
            return queue_batch(
                db, context, command, budget, self.previous_pdf_spaces, self.pdf_profile
            )

    def pdf_batch_status(self, context: WorkspaceContext, request_id: UUID) -> PdfBatchResult:
        if not self.enabled:
            raise ProcessingRunUnavailableError
        with self.sessions() as db:
            return batch_status(db, context, request_id)

    def queue_pdf(
        self,
        context: WorkspaceContext,
        version: UUID,
        budget: ProviderBudgetPolicy,
        command: ConfirmPdfUpgrade,
    ) -> UUID:
        if not self.enabled or not self._pdf_updates:
            raise ProcessingRunUnavailableError
        with self.sessions.begin() as db:
            return queue_pdf(db, context, version, budget, command, self.pdf_profile)

    def preview_pdf(
        self,
        context: WorkspaceContext,
        version: UUID,
        expected_run: UUID,
        budget: ProviderBudgetPolicy,
    ) -> PdfLayoutPreview:
        if not self.enabled:
            raise ProcessingRunUnavailableError
        with self.sessions.begin() as db:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            return preview_pdf(
                db,
                context,
                version,
                expected_run,
                budget,
                enabled=self._pdf_updates,
                reread=self.pdf_profile,
            )

    def preview_html(
        self, context: WorkspaceContext, version: UUID, budget: ProviderBudgetPolicy
    ) -> dict[str, str | int | bool]:
        """Metadata only. No parser, publication, queue, provider or reservation."""
        if not self.enabled or not self.include_sec_html:
            raise ProcessingRunUnavailableError
        with self.sessions.begin() as db:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            return self._preview(db, context, version, budget)

    def queue_html(
        self,
        context: WorkspaceContext,
        version: UUID,
        budget: ProviderBudgetPolicy,
        *,
        expected_run: UUID,
        request_id: UUID,
        expected_parser: str | None = None,
    ) -> UUID:
        """Submit one confirmed current-version upgrade, replaying only matching intent."""
        if not self.enabled or not self.include_sec_html:
            raise ProcessingRunUnavailableError
        scope = context.workspace_id
        key = uuid5(scope, f"sec-html-reprocess:{request_id}")
        with self.sessions.begin() as db:
            lock_source_workspace(db, scope)
            if db.scalar(html_original(scope, version).with_for_update()) is None:
                raise ProcessingRunUnavailableError
            prior = db.scalar(
                select(ProcessingRunRow).where(
                    ProcessingRunRow.workspace_id == scope, ProcessingRunRow.id == key
                )
            )
            if prior is not None:
                if (
                    prior.document_version_id != version
                    or prior.replaces_run_id != expected_run
                    or (expected_parser is not None and prior.parser_version != expected_parser)
                ):
                    raise ProcessingRunConflictError
                return key
            if expected_parser is not None and expected_parser != RUN_PARSER:
                raise ProcessingRunConflictError
            preview = self._preview(db, context, version, budget)
            now = datetime.now(UTC)
            latest = db.scalar(
                select(ProcessingRunRow.created_at)
                .where(
                    ProcessingRunRow.workspace_id == scope,
                    ProcessingRunRow.document_version_id == version,
                )
                .order_by(ProcessingRunRow.created_at.desc())
                .limit(1)
            )
            if (
                not preview["can_submit"]
                or preview["active_run_id"] != str(expected_run)
                or latest is None
                or latest >= now
            ):
                raise ProcessingRunConflictError
            run = create_captured_processing_run(
                context=context,
                document_version_id=version,
                processing_run_id=key,
                created_at=now,
                profile=html_processing_profile(
                    M1_PROCESSING_PROFILE, review_notices=self.review_sec_notices
                ),
            )
            candidate = ProcessingRunRow.from_domain(run)
            candidate.replaces_run_id = expected_run
            db.add(candidate)
            db.flush()
            event = OutboxEvent.for_processing(
                workspace_id=scope, processing_run_id=key, created_at=now
            )
            if SqlAlchemyOutboxRepository(db).add_processing_event(context, event) != event:
                raise ProcessingRunConflictError
            return key

    def _preview(
        self, db: Session, context: WorkspaceContext, version: UUID, budget: ProviderBudgetPolicy
    ) -> dict[str, str | int | bool]:
        scope = context.workspace_id
        original = db.scalar(html_original(scope, version))
        row = db.scalar(
            select(ProcessingRunRow)
            .where(
                ProcessingRunRow.workspace_id == scope,
                ProcessingRunRow.document_version_id == version,
            )
            .order_by(*latest_processing_run_order())
            .limit(1)
        )
        if original is None or row is None or row.state != ProcessingState.SEARCHABLE:
            raise ProcessingRunUnavailableError
        run = row.to_domain()
        record = _html_record(db, run)
        if (
            record is None
            or record.original_sha256 != original.checksum_sha256
            or record.diagnostics.get("input_bytes") != original.byte_size
            or not _published(db, run, "text/html")
        ):
            raise ProcessingRunUnavailableError
        summary = ExtractionSummary.from_record(record)
        start, end = utc_month_window(datetime.now(UTC))
        usage = SqlAlchemyProviderOperationRepository(db).summarize_cost(
            context, started_at_from=start, started_at_before=end
        )
        pending = db.scalar(
            select(ProcessingRunRow.id)
            .where(
                ProcessingRunRow.workspace_id == scope,
                ProcessingRunRow.document_version_id == version,
                ProcessingRunRow.replaces_run_id.is_not(None),
                ProcessingRunRow.state.not_in((ProcessingState.SEARCHABLE, ProcessingState.FAILED)),
            )
            .limit(1)
        )
        if run.chunking_config_version not in READABLE_CONFIGS:
            raise ProcessingRunUnavailableError
        target = REVIEW_CONFIG if self.review_sec_notices else HTML_CHUNK_CONFIG
        # Disabling the overlay must not silently downgrade an existing review.
        downgrade = run.chunking_config_version in REVIEW_CONFIGS and not self.review_sec_notices
        layout_change = not downgrade and run.chunking_config_version != target
        upgrade = not downgrade and (run.parser_version != RUN_PARSER or layout_change)
        return dict(
            layout_change=layout_change,
            active_run_id=str(run.id),
            pending_run_id=str(pending) if pending else "",
            current_parser=run.parser_version,
            target_parser=RUN_PARSER,
            upgrade_available=upgrade,
            original_bytes=original.byte_size,
            published_blocks=summary.block_count,
            withheld_blocks=summary.withheld_blocks,
            monthly_limit_micro_usd=budget.monthly_limit_micro_usd,
            remaining_micro_usd=max(
                0, budget.monthly_limit_micro_usd - usage.accounted_cost_micro_usd
            ),
            preview_cost_micro_usd=0,
            can_submit=pending is None
            and upgrade
            and usage.accounted_cost_micro_usd < budget.monthly_limit_micro_usd,
        )

    def inspect(self, context: WorkspaceContext, version: UUID) -> ProcessingRecovery:
        return self._check(context, version, None)

    def submit(
        self, context: WorkspaceContext, version: UUID, command: RetryProcessing
    ) -> ProcessingRecovery:
        return self._check(context, version, command)

    def _check(
        self, context: WorkspaceContext, version: UUID, command: RetryProcessing | None
    ) -> ProcessingRecovery:
        scope = context.workspace_id
        with self.sessions.begin() as db:
            source = (
                select(OriginalArtifactRow.media_type)
                .select_from(DocumentRow)
                .join(
                    OriginalArtifactRow,
                    OriginalArtifactRow.document_version_id == DocumentRow.current_version_id,
                )
                .where(
                    DocumentRow.workspace_id == scope,
                    DocumentRow.current_version_id == version,
                    DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
                    OriginalArtifactRow.workspace_id == scope,
                )
            )
            latest = (
                select(ProcessingRunRow)
                .where(
                    ProcessingRunRow.workspace_id == scope,
                    ProcessingRunRow.document_version_id == version,
                )
                .order_by(*latest_processing_run_order())
                .limit(1)
            )
            delivery = (
                select(OutboxEventRow)
                .where(
                    OutboxEventRow.workspace_id == scope,
                    OutboxEventRow.kind == OutboxKind.PROCESS_DOCUMENT,
                )
                .order_by(OutboxEventRow.generation.desc())
                .limit(1)
            )
            if command is not None:
                if command.action == "reparse_html":
                    lock_source_workspace(db, scope)
                source = source.with_for_update(of=DocumentRow)
                latest = latest.with_for_update()
                delivery = delivery.with_for_update()
            media = db.scalar(source)
            if media is None or (media == "text/html" and not self.include_sec_html):
                raise ProcessingRunUnavailableError
            row = db.scalar(latest)
            if row is None:
                raise ProcessingRunUnavailableError
            run = row.to_domain()
            receipt = db.scalar(delivery.where(OutboxEventRow.processing_run_id == run.id))
            event = receipt.to_domain() if receipt else None
            retry = None
            message = run.error_summary
            allowed = self.enabled and retry_allowed(run, event)
            record = (
                _html_record(db, run)
                if media == "text/html" and run.state == ProcessingState.FAILED
                else None
            )
            if record is not None and record.status == "REVIEW_REQUIRED":
                message, eligible = _review(db, run, record)
                if (
                    allowed
                    and eligible
                    and (
                        run.chunking_config_version not in REVIEW_CONFIGS or self.review_sec_notices
                    )
                ):
                    retry = RetryProcessing(
                        processing_run_id=run.id, attempt=run.attempt_count, action="reparse_html"
                    )
                if command is not None:
                    now = datetime.now(UTC)
                    if command != retry or now <= run.created_at:
                        raise ProcessingRunConflictError
                    run = create_captured_processing_run(
                        context=context,
                        document_version_id=version,
                        processing_run_id=uuid4(),
                        created_at=now,
                        profile=html_processing_profile(
                            M1_PROCESSING_PROFILE, review_notices=self.review_sec_notices
                        ),
                    )
                    SqlAlchemyProcessingRepository(db).add_run(context, run)
                    db.flush()
                    successor = OutboxEvent.for_processing(
                        workspace_id=scope, processing_run_id=run.id, created_at=now
                    )
                    if (
                        SqlAlchemyOutboxRepository(db).add_processing_event(context, successor)
                        != successor
                    ):
                        raise ProcessingRunConflictError
                    message = None
                    retry = None
            elif (
                allowed and event is not None and _published(db, run, media) and _rejected(db, run)
            ):
                if command is None:
                    retry = RetryProcessing(processing_run_id=run.id, attempt=run.attempt_count)
                    if message == "Dense indexing failed safely":
                        message = (
                            "Embedding request rejected. Check the document API key, "
                            "permissions and quota."
                        )
                else:
                    run, successor = resume_indexing(run, event, command, datetime.now(UTC))
                    row.apply_state(run)
                    stored = SqlAlchemyOutboxRepository(db).add_processing_event(context, successor)
                    if stored != successor:
                        raise ProcessingRunConflictError
                    message = None
            elif command is not None:
                raise ProcessingRunConflictError
            return ProcessingRecovery(
                document_version_id=version,
                processing_run_id=run.id,
                state=run.state,
                error_summary=message,
                retry=retry,
            )
