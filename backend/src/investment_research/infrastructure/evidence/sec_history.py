"""Private SEC citation replay. No retrieval or product route registration."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select

from investment_research.infrastructure.database.sec_extraction import ExtractionSummary
from investment_research.infrastructure.database.session import SessionFactory
from investment_research.infrastructure.evidence.postgresql import (
    PostgresCanonicalEvidenceSpanReader,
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
from investment_research.modules.processing.html_publication import verify_manifest_block
from investment_research.modules.processing.persistence import ProcessingRunRow
from investment_research.modules.sec.html_extraction import (
    NORMALIZATION,
    PARSER,
    RUN_PARSER,
    ExtractRequest,
)
from investment_research.modules.sec.html_transfer import MAX_HTML
from investment_research.modules.sec.persistence import SecDocumentSourceRow, SecHtmlExtractionRow
from investment_research.modules.sec.sources import SecSourceUnavailableError


@dataclass(frozen=True, slots=True)
class SecCitation:
    span: EvidenceSpan
    document_id: UUID
    version_number: int
    is_current_version: bool
    answer_id: UUID | None


@dataclass(frozen=True, slots=True)
class SecCitationHistory:
    sessions: SessionFactory
    storage: ObjectStorage
    temporary: ResolveEvidenceSpanService

    def saved(self, context: WorkspaceContext, answer_id: UUID, span_id: UUID) -> SecCitation:
        if not isinstance(answer_id, UUID):
            raise EvidenceSpanUnavailableError("evidence span is unavailable")
        return self._read(context, span_id, answer_id)

    def incognito(self, context: WorkspaceContext, reference: UUID) -> SecCitation:
        span_id = self.temporary.require_incognito_span_id(context, reference)
        citation = self._read(context, span_id, None)
        if self.temporary.require_incognito_span_id(context, reference) != span_id:
            raise EvidenceSpanUnavailableError("evidence span is unavailable")
        return citation

    def _read(
        self, context: WorkspaceContext, span_id: UUID, answer_id: UUID | None
    ) -> SecCitation:
        try:
            citation, original = self._snapshot(context, span_id, answer_id)
            request = ExtractRequest.create(
                original.byte_size, original.checksum_sha256, MAX_HTML, 2000000
            )
            # Do not hold a database transaction during object storage I/O.
            with self.storage.open(context, original.storage_key) as stream:
                request.verify(stream.read(original.byte_size + 1))
            if self._snapshot(context, span_id, answer_id) != (citation, original):
                raise SecSourceUnavailableError
            return citation
        except ValueError, TypeError, ObjectStorageError, OSError, SecSourceUnavailableError:
            raise EvidenceSpanUnavailableError("evidence span is unavailable") from None

    def _snapshot(
        self, context: WorkspaceContext, span_id: UUID, answer_id: UUID | None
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
                select(OriginalArtifactRow, DocumentVersionRow.version_number, SecHtmlExtractionRow)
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
                    ProcessingRunRow.parser_version == RUN_PARSER,
                    ProcessingRunRow.parser_config_version == NORMALIZATION,
                    SecHtmlExtractionRow.workspace_id == scope,
                    SecHtmlExtractionRow.original_sha256 == OriginalArtifactRow.checksum_sha256,
                    SecHtmlExtractionRow.parser_version == PARSER,
                    SecHtmlExtractionRow.normalization_version == NORMALIZATION,
                )
            ).one_or_none()
            if row is None:
                raise SecSourceUnavailableError
            artifact, number, record = row
            if ExtractionSummary.from_record(record).status == "REVIEW_REQUIRED":
                raise SecSourceUnavailableError
            entry = next(
                (item for item in record.block_manifest if item["ordinal"] == block.ordinal), None
            )
            if entry is None:
                raise SecSourceUnavailableError
            verify_manifest_block(block, entry)
            return SecCitation(
                span, source.document_id, number, current, answer_id
            ), artifact.to_domain()
