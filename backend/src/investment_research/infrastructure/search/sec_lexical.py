"""SEC retrieval and mixed archive search for isolated acceptance."""

from itertools import groupby
from uuid import UUID

from sqlalchemy import Select, and_, case, exists, or_, select, tuple_
from sqlalchemy.orm import Session, aliased

from investment_research.infrastructure.database.document_titles import display_title
from investment_research.modules.documents.domain import (
    RESEARCH_LOCATORS,
    DocumentCategory,
    OriginalMediaType,
    SourceLocatorKind,
)
from investment_research.modules.documents.persistence import (
    DocumentRow,
    DocumentVersionRow,
    OriginalArtifactRow,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.domain import ProcessingState
from investment_research.modules.processing.html_chunking import HTML_CHUNKER, READABLE_CONFIGS
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ChunkSourceRangeRow,
    ProcessingRunRow,
    StructureBlockRow,
)
from investment_research.modules.processing.preview_layout import PREVIEW_CHUNKER, preview_config
from investment_research.modules.search.archive import ArchiveSearchCandidate
from investment_research.modules.search.contracts import (
    DenseQualificationRequest,
    LexicalSearchHit,
    LexicalSearchQuery,
    QualifiedDenseHit,
)
from investment_research.modules.sec.html_extraction import NORMALIZATION, READABLE_PARSERS
from investment_research.modules.sec.persistence import SecDocumentSourceRow, SecHtmlExtractionRow
from investment_research.modules.sec.sources import SecSourceUnavailableError

from .postgresql import (
    LexicalStatement,
    PostgresArchiveSearchReader,
    PostgresDenseCandidateQualifier,
    PostgresLexicalSearch,
    _join_order_scope,
)


class SecLexicalProbe(PostgresLexicalSearch):
    """Apply the shared eligibility and ranking rules to staged HTML only."""

    _locators: tuple[SourceLocatorKind, ...] = (SourceLocatorKind.HTML_BLOCK,)

    @classmethod
    def _eligible_chunks(
        cls, context: WorkspaceContext, query: LexicalSearchQuery | DenseQualificationRequest
    ) -> Select[tuple[UUID, UUID, UUID, UUID, SourceLocatorKind, int | None, str]]:
        extraction = SecHtmlExtractionRow
        original = OriginalArtifactRow
        source = SecDocumentSourceRow
        # Keep HTML-only joins out of the PDF/text branch and score one shared pool.
        html_source = exists().where(
            extraction.workspace_id == ChunkRow.workspace_id,
            extraction.document_version_id == ChunkRow.document_version_id,
            extraction.processing_run_id == ChunkRow.processing_run_id,
            original.workspace_id == ChunkRow.workspace_id,
            original.document_version_id == ChunkRow.document_version_id,
            source.workspace_id == ChunkRow.workspace_id,
            source.document_version_id == ChunkRow.document_version_id,
            source.document_id == DocumentRow.id,
            tuple_(ProcessingRunRow.parser_version, extraction.parser_version).in_(
                READABLE_PARSERS
            ),
            ProcessingRunRow.parser_config_version == NORMALIZATION,
            ProcessingRunRow.chunker_version == HTML_CHUNKER,
            ProcessingRunRow.chunking_config_version.in_(READABLE_CONFIGS),
            ChunkSetRow.chunker_version == HTML_CHUNKER,
            ChunkSetRow.chunking_config_version == ProcessingRunRow.chunking_config_version,
            extraction.status.in_(("SUCCESS", "SUCCESS_WITH_WARNINGS")),
            extraction.normalization_version == NORMALIZATION,
            extraction.original_sha256 == original.checksum_sha256,
            original.media_type == "text/html",
            original.checksum_sha256 == DocumentVersionRow.content_sha256,
            source.html_policy == "sec-html-v1",
            source.original_sha256 == original.checksum_sha256,
            source.size_bytes == original.byte_size,
        )
        return (
            super()
            ._eligible_chunks(context, query)
            .where(
                or_(
                    and_(
                        StructureBlockRow.source_locator_kind == SourceLocatorKind.HTML_BLOCK,
                        html_source,
                    ),
                    and_(
                        StructureBlockRow.source_locator_kind == SourceLocatorKind.PDF_PAGE,
                        ProcessingRunRow.chunker_version == PREVIEW_CHUNKER,
                        ChunkSetRow.chunker_version == PREVIEW_CHUNKER,
                        ChunkSetRow.chunking_config_version
                        == ProcessingRunRow.chunking_config_version,
                        ProcessingRunRow.chunking_config_version.in_(
                            (
                                preview_config(DocumentCategory.TRANSCRIPT),
                                preview_config(DocumentCategory.EARNINGS_BRIEF),
                            )
                        ),
                        exists().where(
                            original.workspace_id == ChunkRow.workspace_id,
                            original.document_version_id == ChunkRow.document_version_id,
                            original.media_type == OriginalMediaType.PDF,
                            original.checksum_sha256 == DocumentVersionRow.content_sha256,
                        ),
                    ),
                    and_(
                        StructureBlockRow.source_locator_kind.in_(RESEARCH_LOCATORS),
                        ProcessingRunRow.chunker_version.not_in((HTML_CHUNKER, PREVIEW_CHUNKER)),
                        ChunkRow.text == StructureBlockRow.text,
                    ),
                )
            )
        )

    def _read_lexical(
        self, context: WorkspaceContext, statement: LexicalStatement
    ) -> tuple[LexicalSearchHit, ...]:
        """Validate all member ranges for each ranking before merging candidate IDs."""
        return self._read(statement, context, LexicalSearchHit)

    def _read[Hit: (LexicalSearchHit, QualifiedDenseHit)](
        self,
        statement: Select[tuple[UUID, UUID, UUID, UUID, SourceLocatorKind, int | None, str, float]],
        context: WorkspaceContext,
        model: type[Hit],
    ) -> tuple[Hit, ...]:
        ranked = statement.subquery()
        hit = ranked.c
        member = ChunkSourceRangeRow
        block = aliased(StructureBlockRow)
        mapped = (
            select(
                ranked,
                member.ordinal,
                member.chunk_start,
                member.chunk_end,
                block.id,
                block.ordinal.label("block_position"),
                block.text,
                block.source_locator_kind,
                block.page_number,
                ChunkSetRow.chunker_version,
            )
            .select_from(ranked)
            .join(
                ChunkRow, and_(ChunkRow.id == hit.id, ChunkRow.workspace_id == context.workspace_id)
            )
            .join(
                ChunkSetRow,
                and_(
                    ChunkSetRow.id == ChunkRow.chunk_set_id,
                    ChunkSetRow.workspace_id == context.workspace_id,
                ),
            )
            .outerjoin(
                member,
                and_(
                    member.workspace_id == context.workspace_id,
                    member.chunk_id == hit.id,
                    member.chunk_set_id == ChunkRow.chunk_set_id,
                    member.processing_run_id == ChunkRow.processing_run_id,
                    member.document_version_id == hit.document_version_id,
                ),
            )
            .outerjoin(
                block,
                and_(
                    block.workspace_id == member.workspace_id,
                    block.id == member.structure_block_id,
                    block.processing_run_id == member.processing_run_id,
                    block.document_version_id == member.document_version_id,
                ),
            )
            .order_by(hit.raw_score.desc(), hit.id, member.ordinal)
        )
        with _join_order_scope(self._session, statement):
            rows = self._session.execute(mapped).all()
        results: list[Hit] = []
        for _, group in groupby(rows, key=lambda row: row[0]):
            parts = list(group)
            key, doc, version, first, kind, page, text, score = parts[0][:8]
            packed_pdf = parts[0][-1] == PREVIEW_CHUNKER
            if kind != SourceLocatorKind.HTML_BLOCK and not packed_pdf:
                if len(parts) != 1 or parts[0][8] is not None:
                    raise SecSourceUnavailableError
            else:
                first_position = parts[0].block_position
                end = 0
                for index, row in enumerate(parts):
                    ordinal, start, stop, identity, position, value, locator, member_page, _ = row[
                        8:
                    ]
                    if (
                        ordinal != index
                        or locator != kind
                        or member_page != page
                        or (packed_pdf and index and text[end:start] != "\n")
                        or (index == 0 and identity != first)
                        or position != first_position + index
                        or start != end + bool(index)
                        or (index and text[end:start] not in (" ", "\n", "\t"))
                        or text[start:stop] != value
                        or stop > len(text)
                    ):
                        raise SecSourceUnavailableError
                    end = stop
                if end != len(text):
                    raise SecSourceUnavailableError
            results.append(
                model(
                    chunk_id=key,
                    document_id=doc,
                    document_version_id=version,
                    structure_block_id=first,
                    source_locator_kind=kind,
                    page_number=page,
                    text=text,
                    raw_score=float(score),
                )
            )
        return tuple(results)


class MixedRetrievalProbe(SecLexicalProbe):
    """Dual-lane reader restricted to explicit HTML acceptance."""

    _locators = (*RESEARCH_LOCATORS, SourceLocatorKind.HTML_BLOCK)

    def current_document_version_ids(
        self, context: WorkspaceContext, document_ids: tuple[UUID, ...]
    ) -> tuple[UUID, ...]:
        return PostgresDenseCandidateQualifier(self._session).current_document_version_ids(
            context, document_ids
        )

    def qualify(
        self, context: WorkspaceContext, request: DenseQualificationRequest
    ) -> tuple[QualifiedDenseHit, ...]:
        """Resolve only eligible returned IDs, preserving provider order and signed scores."""
        if not request.provider_hits:
            return ()
        scores = {hit.chunk_id: hit.raw_score for hit in request.provider_hits}
        statement = (
            self._eligible_chunks(context, request)
            .where(
                ChunkRow.id.in_(scores.keys()),
                ProcessingRunRow.state == ProcessingState.SEARCHABLE,
                ProcessingRunRow.embedding_config_version == request.embedding_config_version,
                ProcessingRunRow.dense_index_config_version == request.dense_index_config_version,
            )
            .add_columns(case(scores, value=ChunkRow.id).label("raw_score"))
            .execution_options(fixed_join_order=True)
        )
        hits = self._read(statement, context, QualifiedDenseHit)
        by_id = {hit.chunk_id: hit for hit in hits}
        return tuple(by_id[key] for key in scores if key in by_id)


class MixedArchiveSearchReader(PostgresArchiveSearchReader):
    """Attach titles only after both lanes have checked complete HTML membership."""

    _include_sec_html = True

    def _lanes(
        self,
        session: Session,
        context: WorkspaceContext,
        query: LexicalSearchQuery | None,
        request: DenseQualificationRequest | None,
    ) -> tuple[
        tuple[ArchiveSearchCandidate[LexicalSearchHit], ...],
        tuple[ArchiveSearchCandidate[QualifiedDenseHit], ...],
    ]:
        reader = MixedRetrievalProbe(session)
        lexical = reader.search(context, query) if query else ()
        dense = reader.qualify(context, request) if request else ()
        versions = {hit.document_version_id for hit in lexical} | {
            hit.document_version_id for hit in dense
        }
        rows = {
            version_id: (title, published_at)
            for version_id, title, published_at in session.execute(
                select(
                    DocumentVersionRow.id, display_title(), DocumentVersionRow.published_at
                ).where(
                    DocumentVersionRow.workspace_id == context.workspace_id,
                    DocumentVersionRow.id.in_(versions),
                )
            )
        }

        def attach[Hit: (LexicalSearchHit, QualifiedDenseHit)](
            hit: Hit,
        ) -> ArchiveSearchCandidate[Hit]:
            title, published_at = rows[hit.document_version_id]
            return ArchiveSearchCandidate(hit=hit, title=title, published_at=published_at)

        return tuple(attach(hit) for hit in lexical), tuple(attach(hit) for hit in dense)
