"""PostgreSQL reader for canonical evidence-validation source state."""

from dataclasses import replace
from uuid import UUID

from sqlalchemy import and_, cast, func, or_, select
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.document_titles import (
    display_title,
    original_title,
)
from investment_research.infrastructure.evidence.sec_members import selected_members
from investment_research.modules.documents.domain import (
    PAGE_LOCATORS,
    DocumentCategory,
    SourceLocatorKind,
)
from investment_research.modules.documents.persistence import (
    DocumentRow,
    DocumentSourceAttributionRow,
    DocumentVersionRow,
    document_has_company,
    document_matches_source_attribution,
    document_source_attribution_columns,
)
from investment_research.modules.evidence.contracts import (
    M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION,
    M1_5_SUPPORT_CONTEXT_CHARACTER_LIMIT,
    PDF_ATTRIBUTION_BLOCK_LIMIT,
    BoundCandidate,
    CanonicalEvidenceSource,
    CanonicalEvidenceSpanSource,
    ImageRowSource,
    OriginalSupportContext,
    OriginalSupportRange,
)
from investment_research.modules.evidence.persistence import EvidenceSpanRow, StatementEvidenceRow
from investment_research.modules.evidence.support_context import (
    original_attribution_disclosure_range,
    original_attribution_prefix_range,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.domain import StructureBlock
from investment_research.modules.processing.image_evidence_persistence import (
    ImageEvidenceRow,
    text_layer_run,
)
from investment_research.modules.processing.pdf_table_pairs import (
    TABLE_PAIR_CHUNK_LIMIT,
    TABLE_PAIR_PAGES,
    PdfTablePair,
    TablePart,
    has_table_row,
    read_table_pair,
)
from investment_research.modules.processing.pdf_table_units import (
    PDF_TABLE_PAGE_BLOCK_LIMIT,
    has_table_number_rows,
    pdf_page_table_unit_header,
)
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ProcessingRunRow,
    StructureBlockRow,
)
from investment_research.modules.processing.preview_layout import PREVIEW_CHUNKER
from investment_research.modules.processing.transcript_context import (
    TRANSCRIPT_CONTEXT_BLOCK_LIMIT,
    TranscriptSourceContext,
    build_transcript_source_context,
)
from investment_research.modules.research.domain import AnswerState, StatementSupportStatus
from investment_research.modules.research.persistence import AnswerRow, AnswerStatementRow
from investment_research.modules.search.persistence import (
    RetrievalCandidateRow,
    RetrievalRunRow,
)
from investment_research.modules.sec.sources import SecSourceUnavailableError


class PostgresCanonicalEvidenceSpanReader:
    """Load a citation span with its current document and published-answer state."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_span_source(
        self,
        context: WorkspaceContext,
        evidence_span_id: UUID,
        *,
        answer_id: UUID | None = None,
    ) -> CanonicalEvidenceSpanSource | None:
        """Return canonical citation state from the trusted workspace only."""

        linked_to_streamed_answer = (
            select(StatementEvidenceRow.id)
            .join(
                AnswerStatementRow,
                and_(
                    AnswerStatementRow.workspace_id == StatementEvidenceRow.workspace_id,
                    AnswerStatementRow.id == StatementEvidenceRow.answer_statement_id,
                ),
            )
            .join(
                AnswerRow,
                and_(
                    AnswerRow.workspace_id == AnswerStatementRow.workspace_id,
                    AnswerRow.id == AnswerStatementRow.answer_id,
                ),
            )
            .where(
                StatementEvidenceRow.workspace_id == EvidenceSpanRow.workspace_id,
                StatementEvidenceRow.evidence_span_id == EvidenceSpanRow.id,
                AnswerStatementRow.support_status == StatementSupportStatus.VALIDATED,
                AnswerRow.state == AnswerState.STREAMED,
            )
            .exists()
        )
        if answer_id is not None:
            linked_to_streamed_answer = linked_to_streamed_answer.where(AnswerRow.id == answer_id)
        statement = (
            select(
                EvidenceSpanRow,
                StructureBlockRow,
                DocumentVersionRow.document_id,
                display_title(),
                *document_source_attribution_columns(),
                DocumentVersionRow.published_at,
                DocumentRow.lifecycle_state,
                DocumentRow.current_version_id,
                linked_to_streamed_answer.label("linked_to_streamed_answer"),
            )
            .join_from(
                EvidenceSpanRow,
                StructureBlockRow,
                and_(
                    StructureBlockRow.workspace_id == EvidenceSpanRow.workspace_id,
                    StructureBlockRow.document_version_id == EvidenceSpanRow.document_version_id,
                    StructureBlockRow.id == EvidenceSpanRow.structure_block_id,
                ),
            )
            .join(
                DocumentVersionRow,
                and_(
                    DocumentVersionRow.workspace_id == EvidenceSpanRow.workspace_id,
                    DocumentVersionRow.id == EvidenceSpanRow.document_version_id,
                ),
            )
            .join(
                DocumentRow,
                and_(
                    DocumentRow.workspace_id == DocumentVersionRow.workspace_id,
                    DocumentRow.id == DocumentVersionRow.document_id,
                ),
            )
            .outerjoin_from(DocumentVersionRow, DocumentSourceAttributionRow)
            .where(
                EvidenceSpanRow.workspace_id == context.workspace_id,
                EvidenceSpanRow.id == evidence_span_id,
            )
        )
        row = self._session.execute(statement).one_or_none()
        if row is None:
            return None

        (
            span,
            block,
            document_id,
            title,
            author_name,
            username,
            published_at,
            lifecycle_state,
            current_version_id,
            is_linked,
        ) = row
        return CanonicalEvidenceSpanSource(
            span=span.to_domain(),
            document_id=document_id,
            document_title=title,
            author_name=author_name,
            username=username,
            published_at=published_at,
            document_lifecycle_state=lifecycle_state,
            document_current_version_id=current_version_id,
            linked_to_streamed_answer=is_linked,
            structure_block=StructureBlock.model_validate(block, from_attributes=True),
        )


class PostgresCanonicalEvidenceSourceReader:
    """Reload one selected candidate and every canonical eligibility dependency."""

    def __init__(
        self,
        session: Session,
        *,
        include_document_attribution: bool = False,
        include_transcript_context: bool = False,
        include_pdf_table_units: bool = False,
        include_table_pairs: bool = False,
        include_sec_html: bool = False,
    ) -> None:
        self._session = session
        self._include_table_pairs = include_table_pairs
        self._include_sec_html = include_sec_html
        self._bindings: dict[tuple[UUID, UUID], dict[UUID, BoundCandidate]] = {}
        self._include_document_attribution = include_document_attribution
        self._include_transcript_context = (
            include_transcript_context or include_document_attribution
        )
        self._include_pdf_table_units = include_pdf_table_units or include_document_attribution
        self._table_unit_headers: dict[tuple[UUID, UUID, UUID, int], str | None] = {}
        self._transcripts: dict[
            tuple[UUID, UUID, UUID], dict[UUID, tuple[TranscriptSourceContext, ...]]
        ] = {}

    def _pdf_table_unit_header(self, block: StructureBlockRow | StructureBlock) -> str | None:
        page = block.page_number
        if (
            block.source_locator_kind is not SourceLocatorKind.PDF_PAGE
            or page is None
            or not has_table_number_rows(block.text)
        ):
            return None
        key = (block.workspace_id, block.document_version_id, block.processing_run_id, page)
        if key not in self._table_unit_headers:
            texts = self._session.scalars(
                select(StructureBlockRow.text)
                .where(
                    StructureBlockRow.workspace_id == block.workspace_id,
                    StructureBlockRow.document_version_id == block.document_version_id,
                    StructureBlockRow.processing_run_id == block.processing_run_id,
                    StructureBlockRow.source_locator_kind == SourceLocatorKind.PDF_PAGE,
                    StructureBlockRow.page_number == page,
                )
                .order_by(StructureBlockRow.ordinal)
                .limit(PDF_TABLE_PAGE_BLOCK_LIMIT + 1)
            ).all()
            self._table_unit_headers[key] = pdf_page_table_unit_header(texts)
        return self._table_unit_headers[key]

    def _pdf_table_pair(self, block: StructureBlockRow) -> PdfTablePair | None:
        """Find the column labels from the original blocks, not from the selected sources."""
        page = block.page_number
        if (
            block.source_locator_kind is not SourceLocatorKind.PDF_PAGE
            or page is None
            or not has_table_row(block.text)
        ):
            return None
        earlier = (
            self._session.execute(
                select(
                    StructureBlockRow.id,
                    StructureBlockRow.page_number,
                    StructureBlockRow.text,
                    StructureBlockRow.value_edges,
                    StructureBlockRow.word_spans,
                )
                .where(
                    StructureBlockRow.workspace_id == block.workspace_id,
                    StructureBlockRow.document_version_id == block.document_version_id,
                    StructureBlockRow.processing_run_id == block.processing_run_id,
                    StructureBlockRow.source_locator_kind == SourceLocatorKind.PDF_PAGE,
                    StructureBlockRow.page_number.between(page - TABLE_PAIR_PAGES, page),
                    StructureBlockRow.ordinal.between(
                        block.ordinal - TABLE_PAIR_CHUNK_LIMIT, block.ordinal - 1
                    ),
                )
                .order_by(StructureBlockRow.ordinal)
            )
            .tuples()
            .all()
        )
        return read_table_pair(
            [
                TablePart(each, number or 0, text, edges, words)
                for each, number, text, edges, words in earlier
            ],
            TablePart(block.id, page, block.text, block.value_edges, block.word_spans),
        )

    def _image_row(
        self, block: StructureBlockRow, retrieval_run: RetrievalRunRow
    ) -> ImageRowSource | None:
        """Require the page image and the text layer that the retrieval run searched."""
        embedding = retrieval_run.embedding_config_version
        dense_index = retrieval_run.dense_index_config_version
        if embedding is None or dense_index is None:
            return None
        evidence = self._session.get(ImageEvidenceRow, (block.workspace_id, block.id))
        text_run_id = self._session.scalar(
            text_layer_run(
                block.workspace_id,
                block.document_version_id,
                lexical_config_version=retrieval_run.lexical_config_version,
                embedding_config_version=embedding,
                dense_index_config_version=dense_index,
            )
        )
        if evidence is None or text_run_id is None:
            return None
        return ImageRowSource(text_run_id=text_run_id, unit_header=evidence.unit_header)

    def _transcript_context(
        self, block: StructureBlockRow | StructureBlock
    ) -> tuple[TranscriptSourceContext, ...]:
        """Parse one version and processing run at most once in this canonical read scope."""
        key = (block.workspace_id, block.document_version_id, block.processing_run_id)
        if key not in self._transcripts:
            rows = self._session.scalars(
                select(StructureBlockRow)
                .where(
                    StructureBlockRow.workspace_id == block.workspace_id,
                    StructureBlockRow.document_version_id == block.document_version_id,
                    StructureBlockRow.processing_run_id == block.processing_run_id,
                )
                .order_by(StructureBlockRow.ordinal)
                .limit(TRANSCRIPT_CONTEXT_BLOCK_LIMIT + 1)
            ).all()
            self._transcripts[key] = build_transcript_source_context(
                [StructureBlock.model_validate(row, from_attributes=True) for row in rows]
            )
        return self._transcripts[key].get(block.id, ())

    def _document_attribution_context(
        self,
        context: WorkspaceContext,
        document_id: UUID,
        document_version_id: UUID,
        processing_run_id: UUID,
        source_locator_kind: SourceLocatorKind,
    ) -> OriginalSupportContext | None:
        """Read bounded opening ranges from the candidate's own processing output."""

        blocks = self._session.scalars(
            select(StructureBlockRow)
            .where(
                StructureBlockRow.workspace_id == context.workspace_id,
                StructureBlockRow.document_version_id == document_version_id,
                StructureBlockRow.processing_run_id == processing_run_id,
            )
            .order_by(StructureBlockRow.ordinal)
            .limit(PDF_ATTRIBUTION_BLOCK_LIMIT if source_locator_kind in PAGE_LOCATORS else 1)
        ).all()
        ranges: list[OriginalSupportRange] = []
        remaining = M1_5_SUPPORT_CONTEXT_CHARACTER_LIMIT
        for block in blocks:
            if remaining <= 0 or (ranges and block.page_number != 1):
                break
            start, end = original_attribution_prefix_range(block.text, character_limit=remaining)
            if end <= start:
                break
            ranges.append(
                OriginalSupportRange(
                    structure_block_id=block.id,
                    start_character=start,
                    end_character=end,
                    text=block.text[start:end],
                )
            )
            remaining -= end - start + 2  # Separate the original ranges with a blank line.
        if not ranges:
            return None
        if source_locator_kind in PAGE_LOCATORS and blocks[0].page_number == 1:
            for block in blocks:
                if block.page_number != 2:
                    continue
                disclosure = original_attribution_disclosure_range(
                    block.text, character_limit=remaining
                )
                if disclosure is not None:
                    start, end = disclosure
                    ranges.append(
                        OriginalSupportRange(
                            structure_block_id=block.id,
                            start_character=start,
                            end_character=end,
                            text=block.text[start:end],
                        )
                    )
                    break
        return OriginalSupportContext(
            policy_version=M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION,
            workspace_id=context.workspace_id,
            processing_run_id=processing_run_id,
            document_id=document_id,
            document_version_id=document_version_id,
            structure_block_id=ranges[0].structure_block_id,
            start_character=ranges[0].start_character,
            end_character=ranges[0].end_character,
            text=ranges[0].text,
            additional_ranges=tuple(ranges[1:]),
        )

    def get_structure_block(
        self, context: WorkspaceContext, structure_block_id: UUID
    ) -> StructureBlock | None:
        """Read the immutable block without disclosing foreign or unknown identifiers."""

        row = self._session.scalar(
            select(StructureBlockRow).where(
                StructureBlockRow.workspace_id == context.workspace_id,
                StructureBlockRow.id == structure_block_id,
            )
        )
        return None if row is None else StructureBlock.model_validate(row, from_attributes=True)

    def get_source(
        self,
        context: WorkspaceContext,
        retrieval_run_id: UUID,
        retrieval_candidate_id: UUID,
    ) -> CanonicalEvidenceSource | None:
        """Return scoped canonical state for one candidate in one retrieval run."""

        company_id = RetrievalRunRow.filter_snapshot["company_id"].as_string()
        attribution = RetrievalRunRow.filter_snapshot["source_attribution"].as_string()
        attribution_kind = RetrievalRunRow.filter_snapshot["source_attribution_kind"].as_string()
        # Each set is correlated to this run. Missing keys belong to legacy snapshots.
        snapshot = RetrievalRunRow.filter_snapshot
        companies = func.jsonb_array_elements_text(snapshot["company_ids"]).table_valued("value")
        authors = func.jsonb_array_elements_text(snapshot["source_authors"]).table_valued("value")
        handles = func.jsonb_array_elements_text(snapshot["source_handles"]).table_valued("value")
        company_match = (
            select(1)
            .select_from(companies)
            .where(document_has_company(cast(companies.c.value, PG_UUID)))
            .correlate(RetrievalRunRow, DocumentRow)
            .exists()
        )
        author_match = (
            select(1)
            .select_from(authors)
            .where(document_matches_source_attribution(authors.c.value, "author"))
            .correlate(RetrievalRunRow, DocumentVersionRow, DocumentSourceAttributionRow)
            .exists()
        )
        handle_match = (
            select(1)
            .select_from(handles)
            .where(document_matches_source_attribution(handles.c.value, "handle"))
            .correlate(RetrievalRunRow, DocumentVersionRow, DocumentSourceAttributionRow)
            .exists()
        )
        statement = (
            select(
                RetrievalCandidateRow,
                RetrievalRunRow,
                ChunkRow,
                ChunkSetRow,
                ProcessingRunRow,
                StructureBlockRow,
                DocumentVersionRow,
                original_title(),
                display_title(),
                DocumentRow,
                document_source_attribution_columns()[0],
            )
            .join(
                RetrievalRunRow,
                and_(
                    RetrievalRunRow.workspace_id == RetrievalCandidateRow.workspace_id,
                    RetrievalRunRow.id == RetrievalCandidateRow.retrieval_run_id,
                ),
            )
            .join(
                ChunkRow,
                and_(
                    ChunkRow.workspace_id == RetrievalCandidateRow.workspace_id,
                    ChunkRow.id == RetrievalCandidateRow.chunk_id,
                ),
            )
            .join(
                ChunkSetRow,
                and_(
                    ChunkSetRow.workspace_id == ChunkRow.workspace_id,
                    ChunkSetRow.id == ChunkRow.chunk_set_id,
                ),
            )
            .join(
                ProcessingRunRow,
                and_(
                    ProcessingRunRow.workspace_id == ChunkRow.workspace_id,
                    ProcessingRunRow.id == ChunkRow.processing_run_id,
                    ProcessingRunRow.document_version_id == ChunkRow.document_version_id,
                ),
            )
            .join(
                StructureBlockRow,
                and_(
                    StructureBlockRow.workspace_id == ChunkRow.workspace_id,
                    StructureBlockRow.id == ChunkRow.structure_block_id,
                    StructureBlockRow.processing_run_id == ChunkRow.processing_run_id,
                    StructureBlockRow.document_version_id == ChunkRow.document_version_id,
                ),
            )
            .join(
                DocumentVersionRow,
                and_(
                    DocumentVersionRow.workspace_id == ChunkRow.workspace_id,
                    DocumentVersionRow.id == ChunkRow.document_version_id,
                ),
            )
            .join(
                DocumentRow,
                and_(
                    DocumentRow.workspace_id == DocumentVersionRow.workspace_id,
                    DocumentRow.id == DocumentVersionRow.document_id,
                ),
            )
            .outerjoin_from(DocumentVersionRow, DocumentSourceAttributionRow)
            .where(
                RetrievalCandidateRow.workspace_id == context.workspace_id,
                RetrievalCandidateRow.retrieval_run_id == retrieval_run_id,
                RetrievalCandidateRow.id == retrieval_candidate_id,
                or_(
                    and_(
                        company_id.is_(None),
                        attribution.is_(None),
                        snapshot["company_ids"].is_(None),
                        snapshot["source_authors"].is_(None),
                        snapshot["source_handles"].is_(None),
                    ),
                    company_match,
                    author_match,
                    handle_match,
                    document_has_company(cast(company_id, PG_UUID)),
                    and_(
                        attribution.is_not(None),
                        document_matches_source_attribution(attribution, attribution_kind),
                    ),
                ),
            )
        )
        row = self._session.execute(statement).one_or_none()
        if row is None:
            return None

        (
            candidate,
            retrieval_run,
            chunk,
            chunk_set,
            processing_run,
            structure_block,
            document_version,
            title,
            shown_title,
            document,
            author_name,
        ) = row
        binding = None
        html = structure_block.source_locator_kind == SourceLocatorKind.HTML_BLOCK
        if html or processing_run.chunker_version == PREVIEW_CHUNKER:
            if (html and not self._include_sec_html) or candidate.selection_rank is None:
                return None
            try:
                # The reader is scoped to one transaction. Persistence gets a fresh reader.
                key = (context.workspace_id, retrieval_run_id)
                if key not in self._bindings:
                    members = selected_members(
                        self._session, context, retrieval_run_id, retrieval_run.research_request_id
                    )
                    self._bindings[key] = {m.source.retrieval_candidate_id: m for m in members}
                binding = self._bindings[key][candidate.id]
                selected = binding.source
                if (
                    selected.chunk_id != chunk.id
                    or selected.structure_block_id != structure_block.id
                    or selected.text != chunk.text
                    or selected.document_id != document.id
                    or selected.document_version_id != document_version.id
                ):
                    return None
            except ValueError, TypeError, KeyError, SecSourceUnavailableError:
                return None
        image_row = None
        if structure_block.source_locator_kind is SourceLocatorKind.PDF_IMAGE_REGION:
            image_row = self._image_row(structure_block, retrieval_run)
            if image_row is None:
                return None
        table_block: StructureBlockRow | StructureBlock = structure_block
        is_transcript = (
            self._include_transcript_context
            and document.document_type == DocumentCategory.TRANSCRIPT
        )
        if binding is not None and not html:
            # All members are on one verified page. The first can be a heading.
            if self._include_pdf_table_units:
                for member in binding.members:
                    if has_table_number_rows(member.block.text):
                        table_block = member.block
                        break
            if is_transcript:
                binding = replace(
                    binding,
                    members=tuple(
                        replace(member, transcript_contexts=self._transcript_context(member.block))
                        for member in binding.members
                    ),
                )
        return CanonicalEvidenceSource(
            html_binding=binding,
            image_row=image_row,
            workspace_id=context.workspace_id,
            retrieval_candidate_id=candidate.id,
            retrieval_selector_config_version=retrieval_run.selector_config_version,
            retrieval_run_id=retrieval_run.id,
            origin=candidate.origin,
            selection_rank=candidate.selection_rank,
            chunk_id=chunk.id,
            chunk_text=chunk.text,
            chunk_set_is_active=chunk_set.is_active,
            chunk_set_lexical_config_version=chunk_set.lexical_config_version,
            processing_state=processing_run.state,
            processing_run_id=processing_run.id,
            table_unit_header=(
                None
                if not self._include_pdf_table_units
                else image_row.unit_header
                if image_row is not None
                else self._pdf_table_unit_header(table_block)
            ),
            table_pair=(
                self._pdf_table_pair(structure_block)
                if self._include_table_pairs and binding is None
                else None
            ),
            block_ordinal=(
                structure_block.ordinal
                if self._include_table_pairs
                and binding is None
                and structure_block.source_locator_kind is SourceLocatorKind.PDF_PAGE
                else None
            ),
            transcript_contexts=(
                self._transcript_context(structure_block)
                if is_transcript and binding is None
                else ()
            ),
            document_attribution_context=(
                self._document_attribution_context(
                    context,
                    document.id,
                    document_version.id,
                    # A reading of an image does not name its document. The text layer does.
                    processing_run.id if image_row is None else image_row.text_run_id,
                    structure_block.source_locator_kind,
                )
                if self._include_document_attribution
                else None
            ),
            processing_lexical_config_version=processing_run.lexical_config_version,
            processing_embedding_config_version=processing_run.embedding_config_version,
            processing_dense_index_config_version=processing_run.dense_index_config_version,
            document_id=document.id,
            document_lifecycle_state=document.lifecycle_state,
            document_current_version_id=document.current_version_id,
            document_version_id=document_version.id,
            document_title=title,
            shown_title=shown_title,
            document_category=document.document_type,
            text_source_author=(
                author_name
                if structure_block.source_locator_kind is SourceLocatorKind.TEXT_PASSAGE
                else None
            ),
            version_published_at=document_version.published_at,
            version_available_at=document_version.available_at,
            version_captured_at=document_version.captured_at,
            structure_block_id=structure_block.id,
            source_locator_kind=structure_block.source_locator_kind,
            page_number=structure_block.page_number,
            structure_block_text=structure_block.text,
            structure_block_start_character=structure_block.start_character,
            structure_block_end_character=structure_block.end_character,
            retrieval_filters=retrieval_run.to_domain().filters,
            retrieval_mode=retrieval_run.mode,
            retrieval_lexical_config_version=retrieval_run.lexical_config_version,
            retrieval_embedding_config_version=retrieval_run.embedding_config_version,
            retrieval_dense_index_config_version=retrieval_run.dense_index_config_version,
        )
