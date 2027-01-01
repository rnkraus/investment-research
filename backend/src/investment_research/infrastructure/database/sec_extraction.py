"""Private SEC text staging. No lexical output or indexing before activation."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic
from uuid import UUID, uuid4

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from investment_research.modules.companies.persistence import CompanyRow
from investment_research.modules.documents.domain import (
    DocumentLifecycleState,
    OriginalArtifact,
    SourceLocatorKind,
)
from investment_research.modules.documents.persistence import (
    DocumentRow,
    DocumentVersionRow,
    OriginalArtifactRow,
)
from investment_research.modules.documents.ports import ObjectStorage
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.domain import (
    ProcessingRun,
    ProcessingState,
    StructureBlock,
    StructureBlockType,
)
from investment_research.modules.processing.html_chunking import (
    REVIEW_CONFIG,
    REVIEW_CONFIGS,
    SECTION_LAYOUTS,
)
from investment_research.modules.processing.html_notice_review import (
    NoticeMetadata,
    Ranking,
    Window,
    review_sections,
)
from investment_research.modules.processing.html_publication import (
    HtmlProcessingInput,
    prepare_html_input,
)
from investment_research.modules.processing.html_sections import (
    Section,
    SectionBlock,
    section_key,
)
from investment_research.modules.processing.persistence import ProcessingRunRow, StructureBlockRow
from investment_research.modules.processing.ports import ParserProtocolError, ParserTransportError
from investment_research.modules.sec.html_extraction import (
    NORMALIZATION,
    PARSER,
    RUN_PARSER,
    ExtractDiagnostics,
    ExtractionResult,
    ExtractRequest,
    HtmlExtractor,
)
from investment_research.modules.sec.html_transfer import MAX_HTML
from investment_research.modules.sec.persistence import (
    SecCompanyGroupRow,
    SecDocumentSourceRow,
    SecHtmlExtractionRow,
    SecSourceIssuerRow,
)
from investment_research.modules.sec.sources import SecSourceUnavailableError

from .sec_categories import classify_first_extraction
from .sec_sources import lock_source_workspace
from .sec_titles import store_title
from .session import SessionFactory, transactional_session


@dataclass(frozen=True, slots=True)
class ExtractionSummary:
    status: str
    block_count: int
    omitted_images: int
    withheld_blocks: int

    @classmethod
    def from_record(cls, record: SecHtmlExtractionRow) -> ExtractionSummary:
        try:
            diagnostics = ExtractDiagnostics.model_validate(record.diagnostics)
            layouts = {
                section_key(item) for item in record.block_manifest if isinstance(item, dict)
            }
        except ValueError:
            raise SecSourceUnavailableError from None
        withheld = set(diagnostics.withheld_ordinals)
        review = record.status == "REVIEW_REQUIRED"
        expected = (
            [] if review else [i for i in range(diagnostics.output_blocks) if i not in withheld]
        )
        if (
            record.status != diagnostics.expected_status
            or (review and withheld)
            or any(not isinstance(item, dict) for item in record.block_manifest)
            or len(layouts) > 1
            or [item.get("ordinal") for item in record.block_manifest] != expected
        ):
            raise SecSourceUnavailableError
        return cls(
            record.status,
            len(expected),
            diagnostics.warnings.get("image_omitted", 0),
            diagnostics.output_blocks - len(expected),
        )


def html_original(scope: UUID, version: UUID) -> Select[tuple[OriginalArtifactRow]]:
    """Bind the archived HTML to the active version and its SEC source."""
    return (
        select(OriginalArtifactRow)
        .join(DocumentVersionRow, DocumentVersionRow.id == OriginalArtifactRow.document_version_id)
        .join(DocumentRow, DocumentRow.id == DocumentVersionRow.document_id)
        .join(
            SecDocumentSourceRow, SecDocumentSourceRow.document_version_id == DocumentVersionRow.id
        )
        .where(
            OriginalArtifactRow.workspace_id == scope,
            OriginalArtifactRow.document_version_id == version,
            OriginalArtifactRow.media_type == "text/html",
            DocumentVersionRow.workspace_id == scope,
            DocumentRow.workspace_id == scope,
            DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
            DocumentRow.current_version_id == version,
            SecDocumentSourceRow.workspace_id == scope,
            SecDocumentSourceRow.document_id == DocumentRow.id,
            SecDocumentSourceRow.html_policy == "sec-html-v1",
            SecDocumentSourceRow.original_sha256 == OriginalArtifactRow.checksum_sha256,
            SecDocumentSourceRow.size_bytes == OriginalArtifactRow.byte_size,
            DocumentVersionRow.content_sha256 == OriginalArtifactRow.checksum_sha256,
        )
    )


def _source(
    session: Session,
    context: WorkspaceContext,
    run_id: UUID,
    *,
    allow_ready: bool = False,
    claim: ProcessingRun | None = None,
) -> tuple[OriginalArtifact, SecHtmlExtractionRow | None, str]:
    """Lock the active source and run only for snapshot or publication."""
    scope = context.workspace_id
    # Purge takes the SEC source fence before document and processing rows.
    # Release it before reading storage or starting the parser.
    lock_source_workspace(session, scope)
    states = [ProcessingState.CAPTURED]
    if claim is not None:
        states = [ProcessingState.PARSING]
    elif allow_ready:
        states.append(ProcessingState.LEXICAL_READY)
    run = session.scalar(
        select(ProcessingRunRow)
        .where(
            ProcessingRunRow.workspace_id == scope,
            ProcessingRunRow.id == run_id,
            ProcessingRunRow.parser_version == RUN_PARSER,
            ProcessingRunRow.parser_config_version == NORMALIZATION,
            ProcessingRunRow.state.in_(states),
        )
        .with_for_update()
    )
    if run is None:
        raise SecSourceUnavailableError
    if claim is not None and (
        run.to_domain() != claim
        or claim.lease_expires_at is None
        or claim.lease_expires_at <= datetime.now(UTC)
    ):
        raise SecSourceUnavailableError
    version = run.document_version_id
    artifact = session.scalar(html_original(scope, version).with_for_update())
    if artifact is None:
        raise SecSourceUnavailableError
    existing = session.get(SecHtmlExtractionRow, (scope, run_id))
    if existing is None:
        return artifact.to_domain(), None, run.chunking_config_version
    if (
        existing.document_version_id != version
        or existing.original_sha256 != artifact.checksum_sha256
        or existing.parser_version != PARSER
        or existing.normalization_version != NORMALIZATION
    ):
        raise SecSourceUnavailableError
    if existing.block_manifest:
        entry = existing.block_manifest[0]
        layout = SECTION_LAYOUTS.get(run.chunking_config_version)
        try:
            if not isinstance(entry, dict) or section_key(entry) != (layout[0] if layout else None):
                raise SecSourceUnavailableError
        except ValueError:
            raise SecSourceUnavailableError from None
    return artifact.to_domain(), existing, run.chunking_config_version


def _metadata(
    session: Session, context: WorkspaceContext, version: UUID, blocks: list[SectionBlock]
) -> NoticeMetadata | None:
    scope = context.workspace_id
    source = SecDocumentSourceRow
    issuer = SecSourceIssuerRow
    row = session.execute(
        select(issuer.form, source.document_type, CompanyRow.ticker, CompanyRow.name)
        .select_from(issuer)
        .join(
            source,
            (source.workspace_id == issuer.workspace_id)
            & (source.document_version_id == issuer.document_version_id)
            & (source.accession_number == issuer.accession_number)
            & (source.filename == issuer.filename),
        )
        .outerjoin(
            SecCompanyGroupRow,
            (SecCompanyGroupRow.workspace_id == issuer.workspace_id)
            & (SecCompanyGroupRow.cik == issuer.cik),
        )
        .outerjoin(
            CompanyRow,
            (CompanyRow.workspace_id == issuer.workspace_id)
            & (CompanyRow.id == SecCompanyGroupRow.company_id),
        )
        .where(issuer.workspace_id == scope, issuer.document_version_id == version)
        .order_by((issuer.cik == source.archive_cik).desc(), issuer.cik)
        .limit(1)
    ).first()
    if row is None:
        return None
    form, kind, ticker, name = row

    # A user can edit the local company. Never export private aliases or notes.
    def public(value: str | None) -> str | None:
        if value and any(value in b.text for b in blocks):
            return value
        return None

    alias = public(name)
    return NoticeMetadata(form, kind, len(blocks), public(ticker), (alias,) if alias else ())


type NoticeReview = Callable[
    [WorkspaceContext, UUID, NoticeMetadata, Window, Callable[[], None]], Ranking | None
]


@dataclass(frozen=True, slots=True)
class SecHtmlExtractionService:
    sessions: SessionFactory
    storage: ObjectStorage
    parser: HtmlExtractor
    max_bytes: int = MAX_HTML
    max_characters: int = 2000000
    claim: ProcessingRun | None = None
    review: NoticeReview | None = None

    def prepare_for_chunking(
        self, context: WorkspaceContext, run_id: UUID
    ) -> HtmlProcessingInput | None:
        """Stage once, then reopen the committed source under the same deletion fences."""
        self.extract(context, run_id)
        with transactional_session(self.sessions) as session:
            return self.load_chunk_input(session, context, run_id)

    def load_chunk_input(
        self,
        session: Session,
        context: WorkspaceContext,
        run_id: UUID,
        *,
        allow_ready: bool = False,
    ) -> HtmlProcessingInput | None:
        """Hold source, run and deletion locks through the caller's publication transaction."""
        original, record, _ = _source(
            session, context, run_id, allow_ready=allow_ready, claim=self.claim
        )
        if record is None:
            raise SecSourceUnavailableError
        summary = ExtractionSummary.from_record(record)
        rows = session.scalars(
            select(StructureBlockRow)
            .where(
                StructureBlockRow.workspace_id == context.workspace_id,
                StructureBlockRow.processing_run_id == run_id,
            )
            .order_by(StructureBlockRow.ordinal)
            .limit(summary.block_count + 1)
        ).all()
        try:
            diagnostics = ExtractDiagnostics.model_validate(record.diagnostics)
            if (
                diagnostics.input_bytes != original.byte_size
                or original.byte_size > self.max_bytes
                or diagnostics.output_characters + max(0, diagnostics.output_blocks - 1)
                > min(self.max_characters, 2000000)
            ):
                raise SecSourceUnavailableError
            return prepare_html_input(
                workspace_id=context.workspace_id,
                version_id=original.document_version_id,
                run_id=run_id,
                diagnostics=diagnostics,
                manifest=record.block_manifest,
                blocks=tuple(
                    StructureBlock.model_validate(row, from_attributes=True) for row in rows
                ),
            )
        except TypeError, ValueError:
            raise SecSourceUnavailableError from None

    def extract(self, context: WorkspaceContext, run_id: UUID) -> ExtractionSummary:
        with transactional_session(self.sessions) as session:
            original, existing, initial_config = _source(session, context, run_id, claim=self.claim)
            if existing is not None:
                return ExtractionSummary.from_record(existing)
        request = ExtractRequest.create(
            original.byte_size,
            original.checksum_sha256,
            min(self.max_bytes, MAX_HTML),
            min(self.max_characters, 2000000),
        )
        if original.byte_size > request.limit:
            raise ParserProtocolError("HTML original exceeds processing limit")
        with self.storage.open(context, original.storage_key) as stream:
            body = stream.read(original.byte_size + 1)
        try:
            request.verify(body)
            deadline = monotonic() + 30
            result = self.parser.extract(body, request, deadline=deadline)
            # Recheck even in-process adapters that bypass normal JSON validation.
            validated = ExtractionResult.checked(result.model_dump_json().encode(), request)
        except ValueError, RecursionError:
            raise ParserProtocolError("invalid SEC extraction binding") from None
        if monotonic() >= deadline:
            raise ParserTransportError("SEC extraction deadline exceeded")
        reviewed = None
        if initial_config in REVIEW_CONFIGS and validated.publishable_blocks:
            blocks = [
                SectionBlock(b.ordinal, b.text, b.kind, b.continues_paragraph)
                for b in validated.publishable_blocks
            ]

            def check_source() -> None:
                with transactional_session(self.sessions) as session:
                    checked, staged, config = _source(session, context, run_id, claim=self.claim)
                    if checked != original or config != initial_config or staged is not None:
                        raise SecSourceUnavailableError

            with transactional_session(self.sessions) as session:
                checked, existing, config = _source(session, context, run_id, claim=self.claim)
                if checked != original or config != initial_config:
                    raise SecSourceUnavailableError
                if existing is not None:
                    return ExtractionSummary.from_record(existing)
                metadata = _metadata(session, context, original.document_version_id, blocks)
            # Unstaged legacy runs retain text rather than invoking a newer policy.
            callback = self.review if initial_config == REVIEW_CONFIG else None
            if metadata and callback:
                names = (*metadata.company_aliases, metadata.ticker or "")
                reviewed = review_sections(
                    blocks,
                    names,
                    lambda window: callback(context, run_id, metadata, window, check_source),
                    metadata=metadata,
                )
            else:
                reviewed = review_sections(blocks, (), None)
        with transactional_session(self.sessions) as session:
            current, existing, config = _source(session, context, run_id, claim=self.claim)
            if current != original or config != initial_config:
                raise SecSourceUnavailableError
            if existing is not None:
                return ExtractionSummary.from_record(existing)
            summary = _publish(session, original, run_id, validated, config, reviewed=reviewed)
            # Text that waits for a review must not reach a title.
            blocks_shown = validated.publishable_blocks if summary.block_count else ()
            texts = [b.text for b in blocks_shown if b.cell is None]
            cell_texts = [b.text for b in blocks_shown if b.cell is not None]
            if summary.block_count:
                classify_first_extraction(
                    session,
                    context.workspace_id,
                    original.document_version_id,
                    run_id,
                    texts,
                )
            store_title(
                session, context.workspace_id, original.document_version_id, texts, cell_texts
            )
            return summary


def _publish(
    session: Session,
    original: OriginalArtifact,
    run_id: UUID,
    result: ExtractionResult,
    config: str,
    *,
    reviewed: dict[int, Section] | None = None,
) -> ExtractionSummary:
    manifest: list[dict[str, object]] = []
    now = datetime.now(UTC)
    if result.status != "REVIEW_REQUIRED":
        blocks = result.publishable_blocks
        layout = SECTION_LAYOUTS.get(config)
        if config in REVIEW_CONFIGS and reviewed is None:
            raise SecSourceUnavailableError
        sections = (
            layout[1](
                [SectionBlock(b.ordinal, b.text, b.kind, b.continues_paragraph) for b in blocks]
            )
            if layout and layout[1] is not None
            else reviewed
        )
        for data in blocks:
            block = StructureBlock(
                id=uuid4(),
                workspace_id=original.workspace_id,
                document_version_id=original.document_version_id,
                processing_run_id=run_id,
                source_locator_kind=SourceLocatorKind.HTML_BLOCK,
                page_number=None,
                block_type=StructureBlockType(data.kind),
                ordinal=data.ordinal,
                text=data.text,
                start_character=data.start_character,
                end_character=data.end_character,
                created_at=now,
            )
            session.add(StructureBlockRow.from_domain(block))
            manifest.append(
                dict(
                    id=str(block.id),
                    ordinal=block.ordinal,
                    digest=data.digest,
                    cell=data.cell,
                    continues_paragraph=data.continues_paragraph,
                )
            )
            if data.grid is not None:
                manifest[-1]["grid"] = data.grid
            if sections is not None and layout:
                manifest[-1][layout[0]] = sections.get(data.ordinal)
    record = SecHtmlExtractionRow(
        workspace_id=original.workspace_id,
        processing_run_id=run_id,
        document_version_id=original.document_version_id,
        original_sha256=original.checksum_sha256,
        parser_version=result.request.parser,
        normalization_version=result.request.configuration,
        status=result.status,
        diagnostics=result.diagnostics.model_dump(),
        block_manifest=manifest,
    )
    session.add(record)
    session.flush()
    return ExtractionSummary.from_record(record)
