"""Private SEC citation replay. No retrieval or product route registration."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.sec_extraction import ExtractionSummary
from investment_research.infrastructure.database.session import SessionFactory
from investment_research.infrastructure.evidence.postgresql import (
    PostgresCanonicalEvidenceSpanReader,
)
from investment_research.infrastructure.evidence.sec_periods import (
    load_period_lines,
    period_entries,
)
from investment_research.infrastructure.evidence.sec_reading import (
    ReadingPage,
    read_page,
    verify_original,
)
from investment_research.infrastructure.evidence.sec_tables import (
    load_html_table,
    table_entries,
)
from investment_research.modules.documents.domain import (
    DocumentLifecycleState,
    OriginalArtifact,
    SourceLocatorKind,
)
from investment_research.modules.documents.persistence import (
    DocumentVersionRow,
    OriginalArtifactRow,
)
from investment_research.modules.documents.ports import ObjectStorage, ObjectStorageError
from investment_research.modules.evidence.application import (
    EvidenceSpanUnavailableError,
    ResolveEvidenceSpanService,
)
from investment_research.modules.evidence.domain import EvidenceSpan
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.domain import StructureBlock
from investment_research.modules.processing.html_publication import verify_manifest_block
from investment_research.modules.processing.html_tables import HtmlTable
from investment_research.modules.processing.persistence import ProcessingRunRow, StructureBlockRow
from investment_research.modules.sec.html_extraction import (
    NORMALIZATION,
    READABLE_PARSERS,
    ExtractBlock,
)
from investment_research.modules.sec.persistence import SecDocumentSourceRow, SecHtmlExtractionRow
from investment_research.modules.sec.sources import SecSourceUnavailableError


@dataclass(frozen=True, slots=True)
class SecCitation:
    span: EvidenceSpan
    document_id: UUID
    version_number: int
    is_current_version: bool
    answer_id: UUID | None
    document_title: str
    accession_number: str
    document_type: str
    block: ExtractBlock
    before: ExtractBlock | None
    after: ExtractBlock | None
    omitted_images: int
    withheld_blocks: int
    gap_before: bool
    gap_after: bool
    # Labels of the cited table cell, read again from the same immutable extraction.
    table: HtmlTable | None = None
    reading: ReadingPage | None = None
    # The line above the cited paragraph that names its period, from the same extraction.
    period_line: str | None = None


def _window(
    db: Session, block: StructureBlock, record: SecHtmlExtractionRow
) -> tuple[ExtractBlock | None, ExtractBlock, ExtractBlock | None]:
    """Resolve only consecutive published ordinals from this immutable extraction."""
    center = block.ordinal
    entries = {
        ordinal: item
        for item in record.block_manifest
        if isinstance(ordinal := item["ordinal"], int) and abs(ordinal - center) <= 1
    }
    if center not in entries:
        raise SecSourceUnavailableError
    verified = {center: verify_manifest_block(block, entries[center])}
    neighbors = set(entries) - {center}
    if neighbors:
        rows = db.scalars(
            select(StructureBlockRow).where(
                StructureBlockRow.workspace_id == block.workspace_id,
                StructureBlockRow.document_version_id == block.document_version_id,
                StructureBlockRow.processing_run_id == block.processing_run_id,
                StructureBlockRow.source_locator_kind == SourceLocatorKind.HTML_BLOCK,
                StructureBlockRow.ordinal.in_(neighbors),
            )
        )
        for row in rows:
            adjacent = StructureBlock.model_validate(row, from_attributes=True)
            verified[row.ordinal] = verify_manifest_block(adjacent, entries[row.ordinal])
    if verified.keys() != entries.keys():
        raise SecSourceUnavailableError
    return verified.get(center - 1), verified[center], verified.get(center + 1)


@dataclass(frozen=True, slots=True)
class SecCitationHistory:
    sessions: SessionFactory
    storage: ObjectStorage
    temporary: ResolveEvidenceSpanService

    def saved(
        self,
        context: WorkspaceContext,
        answer_id: UUID,
        span_id: UUID,
        *,
        reading: bool = False,
        page: int | None = None,
    ) -> SecCitation:
        if not isinstance(answer_id, UUID):
            raise EvidenceSpanUnavailableError("evidence span is unavailable")
        return self._read(context, span_id, answer_id, reading, page)

    def incognito(
        self,
        context: WorkspaceContext,
        reference: UUID,
        *,
        reading: bool = False,
        page: int | None = None,
    ) -> SecCitation:
        span_id = self.temporary.require_incognito_span_id(context, reference)
        citation = self._read(context, span_id, None, reading, page)
        if self.temporary.require_incognito_span_id(context, reference) != span_id:
            raise EvidenceSpanUnavailableError("evidence span is unavailable")
        return citation

    def _read(
        self,
        context: WorkspaceContext,
        span_id: UUID,
        answer_id: UUID | None,
        reading: bool,
        page: int | None,
    ) -> SecCitation:
        try:
            citation, original = self._snapshot(context, span_id, answer_id, reading, page)
            verify_original(self.storage, context, original)
            if self._snapshot(context, span_id, answer_id, reading, page) != (citation, original):
                raise SecSourceUnavailableError
            return citation
        except ValueError, TypeError, ObjectStorageError, OSError, SecSourceUnavailableError:
            raise EvidenceSpanUnavailableError("evidence span is unavailable") from None

    def _snapshot(
        self,
        context: WorkspaceContext,
        span_id: UUID,
        answer_id: UUID | None,
        reading: bool,
        page: int | None,
    ) -> tuple[SecCitation, OriginalArtifact]:
        scope = context.workspace_id
        with self.sessions() as db:
            db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            source = PostgresCanonicalEvidenceSpanReader(db).get_span_source(
                context, span_id, answer_id=answer_id
            )
            if source is None or source.document_lifecycle_state != DocumentLifecycleState.ACTIVE:
                raise SecSourceUnavailableError
            span, block = source.span, source.structure_block
            version = span.document_version_id
            current = source.document_current_version_id == version
            if (
                (answer_id is None and not current)
                or (answer_id is not None and not source.linked_to_streamed_answer)
                or span.source_locator_kind != SourceLocatorKind.HTML_BLOCK
                or block is None
                or block.source_locator_kind != SourceLocatorKind.HTML_BLOCK
                or span.end_character > len(block.text)
                or block.text[span.start_character : span.end_character] != span.exact_text
            ):
                raise SecSourceUnavailableError

            # A retained extraction is anchored to its run, never to today's chunk set.
            row = db.execute(
                select(
                    OriginalArtifactRow,
                    DocumentVersionRow.version_number,
                    SecHtmlExtractionRow,
                    SecDocumentSourceRow.accession_number,
                    SecDocumentSourceRow.document_type,
                )
                .join_from(
                    OriginalArtifactRow,
                    DocumentVersionRow,
                    DocumentVersionRow.id == OriginalArtifactRow.document_version_id,
                )
                .join(
                    SecDocumentSourceRow,
                    SecDocumentSourceRow.document_version_id == DocumentVersionRow.id,
                )
                .join(
                    SecHtmlExtractionRow,
                    SecHtmlExtractionRow.document_version_id == DocumentVersionRow.id,
                )
                .join(
                    ProcessingRunRow, ProcessingRunRow.id == SecHtmlExtractionRow.processing_run_id
                )
                .where(
                    DocumentVersionRow.workspace_id == scope,
                    DocumentVersionRow.id == version,
                    DocumentVersionRow.document_id == source.document_id,
                    DocumentVersionRow.content_sha256 == OriginalArtifactRow.checksum_sha256,
                    OriginalArtifactRow.workspace_id == scope,
                    OriginalArtifactRow.media_type == "text/html",
                    SecDocumentSourceRow.workspace_id == scope,
                    SecDocumentSourceRow.document_id == source.document_id,
                    SecDocumentSourceRow.html_policy == "sec-html-v1",
                    SecDocumentSourceRow.original_sha256 == OriginalArtifactRow.checksum_sha256,
                    SecDocumentSourceRow.size_bytes == OriginalArtifactRow.byte_size,
                    ProcessingRunRow.workspace_id == scope,
                    ProcessingRunRow.id == block.processing_run_id,
                    ProcessingRunRow.document_version_id == version,
                    tuple_(
                        ProcessingRunRow.parser_version, SecHtmlExtractionRow.parser_version
                    ).in_(READABLE_PARSERS),
                    ProcessingRunRow.parser_config_version == NORMALIZATION,
                    SecHtmlExtractionRow.workspace_id == scope,
                    SecHtmlExtractionRow.original_sha256 == OriginalArtifactRow.checksum_sha256,
                    SecHtmlExtractionRow.normalization_version == NORMALIZATION,
                )
            ).one_or_none()
            if row is None:
                raise SecSourceUnavailableError
            artifact, number, record, accession, document_type = row
            summary = ExtractionSummary.from_record(record)
            if summary.status == "REVIEW_REQUIRED":
                raise SecSourceUnavailableError
            before, cited, after = _window(db, block, record)
            total = summary.block_count + summary.withheld_blocks
            entries = None if reading else table_entries(record.block_manifest, block.ordinal)
            table = (
                load_html_table(db, scope, version, block.processing_run_id, entries)
                if entries is not None
                else None
            )
            lines = None if reading else period_entries(record.block_manifest, [block])
            periods = (
                load_period_lines(db, scope, version, block.processing_run_id, lines)
                if lines is not None
                else {}
            )
            return SecCitation(
                span=span,
                document_id=source.document_id,
                version_number=number,
                is_current_version=current,
                answer_id=answer_id,
                document_title=source.document_title,
                accession_number=accession,
                document_type=document_type,
                block=cited,
                reading=read_page(db, record, summary, page, anchor=block.ordinal)
                if reading
                else None,
                table=table,
                period_line=periods.get(block.id),
                before=before,
                after=after,
                omitted_images=summary.omitted_images,
                withheld_blocks=summary.withheld_blocks,
                gap_before=block.ordinal > 0 and before is None,
                gap_after=block.ordinal + 1 < total and after is None,
            ), artifact.to_domain()
