"""PostgreSQL adapters for canonical lexical retrieval and dense qualification."""

import re
from calendar import month_abbr, month_name
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import date
from typing import Any, Literal, cast
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import (
    ColumnElement,
    Select,
    Text,
    and_,
    case,
    func,
    literal,
    or_,
    select,
    text,
    true,
    tuple_,
)
from sqlalchemy.dialects.postgresql import TSQUERY, array
from sqlalchemy.orm import Session, aliased

from investment_research.infrastructure.database.document_titles import (
    display_title,
    graded_title,
    original_title,
)
from investment_research.modules.companies.contracts import CompanySummary
from investment_research.modules.companies.domain import CompanyTicker
from investment_research.modules.companies.persistence import CompanyRow
from investment_research.modules.documents.domain import (
    RESEARCH_LOCATORS,
    DocumentCategory,
    DocumentLifecycleState,
    SourceLocatorKind,
)
from investment_research.modules.documents.persistence import (
    DocumentCompanyRow,
    DocumentRow,
    DocumentSourceAttributionRow,
    DocumentVersionRow,
    OriginalArtifactRow,
    document_selection_predicates,
    matches_attribution_filter,
    publication_date_predicates,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.domain import ProcessingState
from investment_research.modules.processing.image_evidence import (
    IMAGE_EVIDENCE_CHUNKER,
    IMAGE_EVIDENCE_PROFILE,
)
from investment_research.modules.processing.image_evidence_persistence import (
    ImageEvidenceRow,
    text_layer_run,
)
from investment_research.modules.processing.pdf_table_pairs import (
    TABLE_PAIR_CHUNK_LIMIT,
    TABLE_PAIR_PAGES,
)
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ProcessingRunRow,
    StructureBlockRow,
)
from investment_research.modules.research.report_scope import (
    LOCAL_LIMIT,
    PROTECTED,
    Issuer,
    Report,
    resolve,
    supplement,
)
from investment_research.modules.search.archive import (
    ARCHIVE_SEARCH_LIMIT,
    ArchiveDocumentHit,
    ArchiveSearchCandidate,
    ArchiveSearchCandidates,
)
from investment_research.modules.search.contracts import (
    DenseQualificationRequest,
    LexicalSearchHit,
    LexicalSearchQuery,
    LexicalSearchStrategy,
    PassageLabel,
    QualifiedDenseHit,
)
from investment_research.modules.search.domain import FocusVersion, RetrievalFilters
from investment_research.modules.search.image_evidence import ImageRowWords, rank_image_rows
from investment_research.modules.search.observation_dates import contains_observation_date
from investment_research.modules.search.page_context import (
    PAGE_CONTEXT_SLOTS,
    PdfNeighbor,
    term_weights,
    weighted_overlap,
)
from investment_research.modules.search.quarter_context import (
    QUARTER_COMPARISON_DOCUMENT_LIMIT,
    QUARTER_PASSAGE_LIMIT,
    QUARTER_REPORT_LIMIT,
    QuarterPassage,
    QuarterReport,
)
from investment_research.modules.search.report_source_context import requested_citation_report
from investment_research.modules.search.table_headings import NearbyPdfChunk
from investment_research.modules.search.text_neighbors import TEXT_NEIGHBOR_RADIUS, TextNeighbor

type LexicalStatement = Select[
    tuple[UUID, UUID, UUID, UUID, SourceLocatorKind, int | None, str, float]
]
TICKER_ADAPTER = TypeAdapter(CompanyTicker)
WEIGHTED_OR_TERM_LIMIT = 16
# A word that stands only in the added search context counts half. See ADR-0030.
CONTEXT_WEIGHT = 0.5
_EXPLICIT_WEBSEARCH_SYNTAX = re.compile(r'"|(?:^|\s)-|\bor\b')
_QUARTER_TITLE_PATTERN = r"\m(q[1-4]|[1-4]q[0-9]*|(first|second|third|fourth)[ -]quarter)\M"
_FIXED_JOIN_ORDER = "fixed_join_order"


@contextmanager
def _join_order_scope(session: Session, statement: Select[Any]) -> Iterator[None]:
    """Join the tables of a marked select as written, starting with the chunks.

    The eligibility rules depend on each other, so PostgreSQL expects one row instead of the whole
    archive. It then compares every block with its chunk set, which takes seconds. Read all rows
    of a streamed result before leaving, because the rollback closes its cursor.
    """
    if not statement.get_execution_options().get(_FIXED_JOIN_ORDER):
        yield
        return
    with session.begin_nested() as scope:
        session.execute(text("SET LOCAL join_collapse_limit = 1"))
        yield
        # Rolling back the read-only savepoint restores the caller's prior planner setting.
        scope.rollback()


def term_query(term: str) -> ColumnElement[str]:
    """Let PostgreSQL quote one already stemmed word as a query."""
    return func.array_to_tsvector(array([term])).cast(Text).cast(TSQUERY)


def within_filters[Statement: Select[Any]](
    statement: Statement, filters: RetrievalFilters
) -> Statement:
    """Limit documents and versions of a statement to the explicit filters of a search."""
    statement = statement.where(*publication_date_predicates(filters))
    if filters.document_ids:
        statement = statement.where(DocumentRow.id.in_(filters.document_ids))
    if filters.has_attribution:
        statement = statement.outerjoin_from(DocumentVersionRow, DocumentSourceAttributionRow)
    statement = statement.where(*document_selection_predicates(filters))
    if filters.available_at_cutoff is not None:
        statement = statement.where(
            DocumentVersionRow.available_at.is_not(None),
            DocumentVersionRow.available_at <= filters.available_at_cutoff,
        )
    if filters.captured_at_cutoff is not None:
        statement = statement.where(DocumentVersionRow.captured_at <= filters.captured_at_cutoff)
    return statement


class PostgresLexicalSearch:
    """Select eligible canonical chunks through PostgreSQL full-text search."""

    def __init__(self, session: Session, *, strategy: LexicalSearchStrategy = "websearch") -> None:
        self._session = session
        self._strategy = strategy

    def eligible_focus_versions(
        self, context: WorkspaceContext, query: LexicalSearchQuery, document_ids: tuple[UUID, ...]
    ) -> tuple[FocusVersion, ...]:
        """Use the archive eligibility predicates, independent of text rank or top-K."""

        statement = (
            self._eligible_chunks(context, query)
            .with_only_columns(DocumentVersionRow.document_id, DocumentVersionRow.id)
            .where(DocumentRow.id.in_(document_ids))
            .distinct()
            .order_by(DocumentVersionRow.document_id)
        )
        return tuple(
            FocusVersion(document_id=document_id, document_version_id=version_id)
            for document_id, version_id in self._session.execute(statement)
        )

    def eligible_versions(
        self, context: WorkspaceContext, query: LexicalSearchQuery, limit: int
    ) -> tuple[UUID, ...]:
        """Apply the same eligibility as the search, so the vector search gets a closed scope."""

        eligible = (
            self._eligible_chunks(context, query)
            .with_only_columns(DocumentVersionRow.id, DocumentVersionRow.published_at)
            .distinct()
            .subquery()
        )
        return tuple(
            self._session.scalars(
                select(eligible.c.id)
                .order_by(eligible.c.published_at.desc().nulls_last(), eligible.c.id)
                .limit(limit)
            )
        )

    def passage_labels(
        self, context: WorkspaceContext, query: LexicalSearchQuery, chunk_ids: Sequence[UUID]
    ) -> dict[UUID, PassageLabel]:
        """The search words of a chunk start with its title. Further lines are the heading."""

        statement = (
            self._eligible_chunks(context, query)
            .with_only_columns(ChunkRow.id, graded_title(), ChunkRow.search_context)
            .where(ChunkRow.id.in_(chunk_ids))
            .execution_options(fixed_join_order=True)
        )
        with _join_order_scope(self._session, statement):
            rows = self._session.execute(statement).all()
        return {
            chunk_id: PassageLabel(
                report=title, heading=(words or "").partition("\n")[2].strip() or None
            )
            for chunk_id, title, words in rows
        }

    def search(
        self,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
    ) -> tuple[LexicalSearchHit, ...]:
        """Return bounded hits after all canonical eligibility predicates pass."""

        statement, terms = self._ranking(context, query)
        hits = self._read_lexical(context, statement)
        question = query.report_question
        if (
            not terms
            or len(hits) <= PROTECTED
            or question is None
            or requested_citation_report(question) is None
        ):
            return hits
        _, version = resolve(question, self._pdf_reports(context, query), distinguish_calls=True)
        if version is None:
            return hits
        local = self._read_lexical(
            context, self.build_weighted_or_statement(context, query, terms, report_version=version)
        )
        # Retain global scores on overlap. Only lane positions contribute to RRF.
        by_id = {hit.chunk_id: hit for hit in (*local, *hits)}
        order = supplement([hit.chunk_id for hit in hits], [hit.chunk_id for hit in local])
        return tuple(by_id[key] for key in order)

    def _pdf_reports(self, context: WorkspaceContext, query: LexicalSearchQuery) -> list[Report]:
        """Resolve against all eligible PDFs, including titles outside the lexical top K."""
        link = DocumentCompanyRow
        eligible = (
            self._eligible_chunks(context, query)
            .where(StructureBlockRow.source_locator_kind == SourceLocatorKind.PDF_PAGE)
            .with_only_columns(
                DocumentVersionRow.id,
                DocumentVersionRow.title,
                DocumentVersionRow.document_id,
                DocumentRow.document_type,
            )
            .distinct()
            .subquery()
        )
        rows = self._session.execute(
            select(
                eligible.c.id,
                eligible.c.title,
                eligible.c.document_type,
                CompanyRow.id,
                CompanyRow.normalized_name,
                CompanyRow.ticker,
            )
            .select_from(eligible)
            .join(
                link,
                and_(
                    link.workspace_id == context.workspace_id,
                    link.document_id == eligible.c.document_id,
                    link.review_status == "REVIEWED",
                ),
            )
            .join(
                CompanyRow,
                and_(
                    CompanyRow.workspace_id == link.workspace_id, CompanyRow.id == link.company_id
                ),
            )
            .order_by(eligible.c.id, CompanyRow.id)
            .limit(QUARTER_REPORT_LIMIT + 1)
        ).all()
        # A truncated set could turn an ambiguous issuer or title into a unique match.
        if len(rows) > QUARTER_REPORT_LIMIT:
            return []
        issuers: dict[UUID, list[Issuer]] = defaultdict(list)
        titles: dict[UUID, tuple[str, DocumentCategory]] = {}
        for version, title, category, company, name, ticker in rows:
            if category not in DocumentCategory:
                return []
            titles[version] = (title, DocumentCategory(category))
            issuers[version].append(Issuer(company, name, ticker))
        return [
            Report(version, title, category, tuple(issuers[version]))
            for version, (title, category) in titles.items()
        ]

    def _read_lexical(
        self, context: WorkspaceContext, statement: LexicalStatement
    ) -> tuple[LexicalSearchHit, ...]:
        with _join_order_scope(self._session, statement):
            rows = self._session.execute(statement).tuples().all()
        return tuple(
            LexicalSearchHit(
                chunk_id=chunk_id,
                document_id=document_id,
                document_version_id=document_version_id,
                structure_block_id=structure_block_id,
                source_locator_kind=source_locator_kind,
                page_number=page_number,
                text=text,
                raw_score=float(raw_score),
            )
            for (
                chunk_id,
                document_id,
                document_version_id,
                structure_block_id,
                source_locator_kind,
                page_number,
                text,
                raw_score,
            ) in rows
        )

    def ranked_statement(
        self, context: WorkspaceContext, query: LexicalSearchQuery
    ) -> LexicalStatement:
        """Build the selected lexical ranking for both research and archive discovery."""
        return self._ranking(context, query)[0]

    def _ranking(
        self, context: WorkspaceContext, query: LexicalSearchQuery
    ) -> tuple[LexicalStatement, tuple[str, ...]]:
        strategy = query.lexical_strategy or self._strategy
        if strategy != "websearch" and _EXPLICIT_WEBSEARCH_SYNTAX.search(query.normalized_query):
            strategy = "websearch"
        if strategy == "weighted_or":
            terms = tuple(
                self._session.scalar(
                    select(
                        func.tsvector_to_array(func.to_tsvector("english", query.normalized_query))
                    )
                )
                or ()
            )
            if 0 < len(terms) <= WEIGHTED_OR_TERM_LIMIT:
                return self.build_weighted_or_statement(context, query, terms), terms
        return self.build_statement(context, query, use_disjunction=strategy == "plain_or"), ()

    @classmethod
    def build_statement(
        cls,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        *,
        use_disjunction: bool = False,
    ) -> LexicalStatement:
        """Build one query that filters canonical state before ranking and limiting."""

        if use_disjunction:
            # Rewrite only the operators emitted by the fixed English plain-text parser.
            conjunction = func.plainto_tsquery("english", query.normalized_query).cast(Text)
            text_query: ColumnElement[str] = func.replace(conjunction, " & ", " | ").cast(TSQUERY)
        else:
            text_query = func.websearch_to_tsquery("english", query.normalized_query)
        raw_score = func.ts_rank_cd(ChunkRow.search_vector, text_query).label("raw_score")

        return (
            cls._eligible_chunks(context, query)
            .add_columns(raw_score)
            .where(ChunkRow.search_vector.bool_op("@@")(text_query), raw_score > 0)
            .order_by(raw_score.desc(), ChunkRow.id.asc())
            .limit(query.candidate_limit)
        )

    @classmethod
    def build_weighted_or_statement(
        cls,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        terms: tuple[str, ...],
        *,
        report_version: UUID | None = None,
    ) -> LexicalStatement:
        """Rank partial chunk matches with IDF from the same eligible scope."""
        if not 0 < len(terms) <= WEIGHTED_OR_TERM_LIMIT or len(set(terms)) != len(terms):
            raise ValueError("weighted OR requires bounded distinct lexemes")

        operands = tuple(term_query(term) for term in terms)
        term_predicates = tuple(ChunkRow.search_vector.bool_op("@@")(term) for term in operands)
        context_predicates = tuple(ChunkRow.context_vector.bool_op("@@")(term) for term in operands)
        eligible = cls._eligible_chunks(context, query)
        limit = query.candidate_limit
        if report_version is not None:
            eligible = eligible.where(
                DocumentVersionRow.id == report_version,
                StructureBlockRow.source_locator_kind == SourceLocatorKind.PDF_PAGE,
            )
            limit = min(limit, LOCAL_LIMIT)
        # Reuse the same eligible matches for frequencies and ranking, without materializing text.
        scoped_matches = (
            eligible.with_only_columns(
                ChunkRow.id.label("chunk_id"),
                *(predicate.label(f"term_{i}") for i, predicate in enumerate(term_predicates)),
                *(added.label(f"context_{i}") for i, added in enumerate(context_predicates)),
            )
            .cte("scoped_lexeme_matches")
            .prefix_with("MATERIALIZED")
        )
        matches = tuple(scoped_matches.c[f"term_{i}"] for i in range(len(terms)))
        context_matches = tuple(scoped_matches.c[f"context_{i}"] for i in range(len(terms)))
        frequencies = (
            select(
                func.count().label("total"),
                *(func.count().filter(match).label(f"df_{i}") for i, match in enumerate(matches)),
            )
            .select_from(scoped_matches)
            .cte("scoped_lexeme_frequencies")
        )
        score: ColumnElement[float] = literal(0.0)
        for i, (match, in_context) in enumerate(zip(matches, context_matches, strict=True)):
            # Only the text decides how rare a word is. A title repeats its words in every chunk.
            frequency = frequencies.c[f"df_{i}"]
            rarity = func.ln(1.0 + (frequencies.c.total - frequency + 0.5) / (frequency + 0.5))
            score = score + case((match, rarity), (in_context, CONTEXT_WEIGHT * rarity), else_=0.0)
        raw_score = score.label("raw_score")
        ranked = (
            select(scoped_matches.c.chunk_id, raw_score)
            .select_from(scoped_matches.join(frequencies, true()))
            .where(or_(*matches, *context_matches))
            .order_by(raw_score.desc(), scoped_matches.c.chunk_id.asc())
            .limit(limit)
            .subquery()
        )
        statement = (
            eligible.join_from(ChunkRow, ranked, ranked.c.chunk_id == ChunkRow.id)
            .add_columns(ranked.c.raw_score)
            .order_by(ranked.c.raw_score.desc(), ChunkRow.id.asc())
        )
        return statement.execution_options(fixed_join_order=query.filters == RetrievalFilters())

    _locators: tuple[SourceLocatorKind, ...] = RESEARCH_LOCATORS

    @classmethod
    def _eligible_chunks(
        cls, context: WorkspaceContext, query: LexicalSearchQuery | DenseQualificationRequest
    ) -> Select[tuple[UUID, UUID, UUID, UUID, SourceLocatorKind, int | None, str]]:
        statement = (
            select(
                ChunkRow.id,
                DocumentVersionRow.document_id,
                ChunkRow.document_version_id,
                ChunkRow.structure_block_id,
                cast(ColumnElement[SourceLocatorKind], StructureBlockRow.source_locator_kind),
                StructureBlockRow.page_number,
                ChunkRow.text,
            )
            .select_from(ChunkRow)
            .join(
                ChunkSetRow,
                and_(
                    ChunkSetRow.workspace_id == ChunkRow.workspace_id,
                    ChunkSetRow.id == ChunkRow.chunk_set_id,
                    ChunkSetRow.processing_run_id == ChunkRow.processing_run_id,
                    ChunkSetRow.document_version_id == ChunkRow.document_version_id,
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
                    StructureBlockRow.source_locator_kind.in_(cls._locators),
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
                    DocumentRow.current_version_id == DocumentVersionRow.id,
                ),
            )
            .where(
                ChunkRow.workspace_id == context.workspace_id,
                DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
                ChunkSetRow.is_active.is_(True),
                ChunkSetRow.lexical_config_version == query.lexical_config_version,
                ProcessingRunRow.state.in_(
                    (ProcessingState.LEXICAL_READY, ProcessingState.SEARCHABLE)
                ),
                ProcessingRunRow.lexical_config_version == query.lexical_config_version,
            )
        )
        return within_filters(statement, query.filters)

    @staticmethod
    def _searchable_chunks(
        context: WorkspaceContext, query: LexicalSearchQuery, index: DenseQualificationRequest
    ) -> Select[tuple[UUID, UUID, UUID, UUID, SourceLocatorKind, int | None, str]]:
        return PostgresLexicalSearch._eligible_chunks(context, query).where(
            ProcessingRunRow.state == ProcessingState.SEARCHABLE,
            ChunkRow.text == StructureBlockRow.text,
            ProcessingRunRow.embedding_config_version == index.embedding_config_version,
            ProcessingRunRow.dense_index_config_version == index.dense_index_config_version,
        )

    def search_pages(
        self, context: WorkspaceContext, query: LexicalSearchQuery, index: DenseQualificationRequest
    ) -> tuple[LexicalSearchHit, ...]:
        """Rank the vocabulary of complete pages before loading a few canonical passages."""
        terms = frozenset(
            self._session.scalar(
                select(func.tsvector_to_array(func.to_tsvector("english", query.normalized_query)))
            )
            or ()
        )
        if not terms:
            return ()
        eligible = self._searchable_chunks(context, query, index).execution_options(
            fixed_join_order=True
        )
        statement = eligible.with_only_columns(
            ChunkRow.id,
            ChunkRow.document_version_id,
            StructureBlockRow.page_number,
            func.tsvector_to_array(ChunkRow.search_vector),
        )
        vocabulary: dict[tuple[UUID, int], set[str]] = defaultdict(set)
        matched: dict[tuple[UUID, int], list[tuple[UUID, frozenset[str]]]] = defaultdict(list)
        with _join_order_scope(self._session, statement):
            for chunk_id, version, page, words in self._session.execute(
                statement.execution_options(yield_per=128)
            ).tuples():
                key = (version, page or 0)
                vocabulary[key].update(words)
                if terms.intersection(words):
                    matched[key].append((chunk_id, frozenset(words)))
        pages = {key: frozenset(words) for key, words in vocabulary.items()}
        weights = term_weights(terms, pages.values())
        ranked = sorted(matched, key=lambda key: (-weighted_overlap(pages[key], weights), key))
        seen: set[frozenset[str]] = set()
        scores: dict[UUID, float] = {}
        for key in ranked:
            signature = pages[key]
            if signature in seen:
                continue
            seen.add(signature)
            chunk_id, words = min(
                matched[key], key=lambda item: (-weighted_overlap(item[1], weights), item[0])
            )
            scores[chunk_id] = weighted_overlap(words, weights)
            if len(scores) == PAGE_CONTEXT_SLOTS:
                break
        if not scores:
            return ()
        with _join_order_scope(self._session, eligible):
            rows = self._session.execute(eligible.where(ChunkRow.id.in_(scores))).tuples().all()
        hits = {row[0]: _page_hit(*row, scores[row[0]]) for row in rows}
        return tuple(hits[key] for key in scores if key in hits)

    def pdf_neighbors(
        self,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        index: DenseQualificationRequest,
        anchors: Sequence[UUID],
    ) -> tuple[PdfNeighbor, ...]:
        """Find the preceding and following chunks within each anchor's physical page."""
        if not anchors:
            return ()
        anchor = aliased(ChunkRow)
        anchor_block = aliased(StructureBlockRow)
        # Bound the lookup by anchor and ordinal before joining the eligibility tables.
        neighbor_keys = (
            select(
                anchor.id.label("anchor_id"),
                ChunkRow.id.label("chunk_id"),
                anchor_block.page_number.label("page_number"),
            )
            .select_from(anchor)
            .join(
                anchor_block,
                and_(
                    anchor_block.workspace_id == anchor.workspace_id,
                    anchor_block.id == anchor.structure_block_id,
                    anchor_block.document_version_id == anchor.document_version_id,
                    anchor_block.processing_run_id == anchor.processing_run_id,
                    anchor_block.text == anchor.text,
                ),
            )
            .join(
                ChunkRow,
                and_(
                    ChunkRow.workspace_id == anchor.workspace_id,
                    ChunkRow.chunk_set_id == anchor.chunk_set_id,
                    ChunkRow.ordinal.in_((anchor.ordinal - 1, anchor.ordinal + 1)),
                    ChunkRow.document_version_id == anchor.document_version_id,
                    ChunkRow.processing_run_id == anchor.processing_run_id,
                ),
            )
            .where(
                anchor.workspace_id == context.workspace_id,
                anchor.id.in_(anchors),
                anchor_block.source_locator_kind == SourceLocatorKind.PDF_PAGE,
            )
            .cte("pdf_neighbor_keys")
            .prefix_with("MATERIALIZED")
        )
        statement = (
            self._searchable_chunks(context, query, index)
            .join_from(ChunkRow, neighbor_keys, ChunkRow.id == neighbor_keys.c.chunk_id)
            .where(
                StructureBlockRow.source_locator_kind == SourceLocatorKind.PDF_PAGE,
                StructureBlockRow.page_number == neighbor_keys.c.page_number,
            )
            .add_columns(neighbor_keys.c.anchor_id)
            .execution_options(fixed_join_order=True)
        )
        with _join_order_scope(self._session, statement):
            rows = self._session.execute(statement).tuples().all()
        return tuple(
            PdfNeighbor(
                anchor_id, _page_hit(chunk_id, document_id, version, block, kind, page, body, 1.0)
            )
            for chunk_id, document_id, version, block, kind, page, body, anchor_id in rows
        )

    def earlier_pdf_chunks(
        self,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        index: DenseQualificationRequest,
        anchors: Sequence[UUID],
    ) -> tuple[NearbyPdfChunk, ...]:
        """Read the preceding chunks of the same chunk set from up to two pages before."""
        return self._nearby_pdf_chunks(context, query, index, anchors, step=-1)

    def later_pdf_chunks(
        self,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        index: DenseQualificationRequest,
        anchors: Sequence[UUID],
    ) -> tuple[NearbyPdfChunk, ...]:
        """Read the following chunks of the same chunk set from up to two pages after."""
        return self._nearby_pdf_chunks(context, query, index, anchors, step=1)

    def _nearby_pdf_chunks(
        self,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        index: DenseQualificationRequest,
        anchors: Sequence[UUID],
        *,
        step: Literal[-1, 1],
    ) -> tuple[NearbyPdfChunk, ...]:
        """Read the chunks on one side of each anchor. A negative step reads backwards."""
        if not anchors:
            return ()
        anchor = aliased(ChunkRow)
        anchor_block = aliased(StructureBlockRow)
        # Bound the lookup by anchor and ordinal before joining the eligibility tables.
        distance_limits = sorted((step, step * TABLE_PAIR_CHUNK_LIMIT))
        page_limits = sorted((0, step * TABLE_PAIR_PAGES))
        nearby_keys = (
            select(
                anchor.id.label("anchor_id"),
                func.abs(ChunkRow.ordinal - anchor.ordinal).label("distance"),
                ChunkRow.id.label("chunk_id"),
                anchor_block.page_number.label("page_number"),
            )
            .select_from(anchor)
            .join(
                anchor_block,
                and_(
                    anchor_block.workspace_id == anchor.workspace_id,
                    anchor_block.id == anchor.structure_block_id,
                    anchor_block.document_version_id == anchor.document_version_id,
                    anchor_block.processing_run_id == anchor.processing_run_id,
                    anchor_block.text == anchor.text,
                ),
            )
            .join(
                ChunkRow,
                and_(
                    ChunkRow.workspace_id == anchor.workspace_id,
                    ChunkRow.chunk_set_id == anchor.chunk_set_id,
                    ChunkRow.ordinal.between(
                        anchor.ordinal + distance_limits[0], anchor.ordinal + distance_limits[1]
                    ),
                    ChunkRow.document_version_id == anchor.document_version_id,
                    ChunkRow.processing_run_id == anchor.processing_run_id,
                ),
            )
            .where(
                anchor.workspace_id == context.workspace_id,
                anchor.id.in_(anchors),
                anchor_block.source_locator_kind == SourceLocatorKind.PDF_PAGE,
            )
            .cte("nearby_pdf_chunk_keys")
            .prefix_with("MATERIALIZED")
        )
        statement = (
            self._searchable_chunks(context, query, index)
            .join_from(ChunkRow, nearby_keys, ChunkRow.id == nearby_keys.c.chunk_id)
            .where(
                StructureBlockRow.source_locator_kind == SourceLocatorKind.PDF_PAGE,
                StructureBlockRow.page_number.between(
                    nearby_keys.c.page_number + page_limits[0],
                    nearby_keys.c.page_number + page_limits[1],
                ),
            )
            .add_columns(nearby_keys.c.anchor_id, nearby_keys.c.distance)
            .execution_options(fixed_join_order=True)
        )
        with _join_order_scope(self._session, statement):
            rows = self._session.execute(statement).tuples().all()
        return tuple(
            NearbyPdfChunk(
                anchor_id,
                distance,
                _page_hit(chunk_id, document_id, version, block, kind, page, body, 1.0),
            )
            for chunk_id, document_id, version, block, kind, page, body, anchor_id, distance in rows
        )

    def image_evidence(
        self, context: WorkspaceContext, query: LexicalSearchQuery, index: DenseQualificationRequest
    ) -> tuple[LexicalSearchHit, ...]:
        """Compare the question with the rows and with all words of their page."""
        terms = tuple(
            self._session.scalar(
                select(func.tsvector_to_array(func.to_tsvector("english", query.normalized_query)))
            )
            or ()
        )
        if not terms:
            return ()
        # The configuration of the text layer decides, also for the readings beside it.
        eligible = ImageRowReader.eligible(context, index)
        page_vector = ChunkRow.search_vector.concat(ChunkRow.context_vector)
        found: dict[UUID, ImageRowWords] = {
            chunk_id: ImageRowWords(
                *(
                    frozenset(term for term, match in zip(terms, matches, strict=True) if match)
                    for matches in (rows, page)
                )
            )
            for chunk_id, rows, page in self._session.execute(
                eligible.with_only_columns(
                    ChunkRow.id,
                    *(
                        array([vector.bool_op("@@")(term_query(term)) for term in terms])
                        for vector in (ChunkRow.search_vector, page_vector)
                    ),
                )
            )
        }
        weights = term_weights(frozenset(terms), (words.page for words in found.values()))
        scores = rank_image_rows(found, weights)
        if not scores:
            return ()
        hits = {
            row[0]: _page_hit(*row, scores[row[0]])
            for row in self._session.execute(eligible.where(ChunkRow.id.in_(scores))).tuples()
        }
        return tuple(hits[key] for key in scores if key in hits)

    def quarter_reports(
        self, context: WorkspaceContext, query: LexicalSearchQuery, index: DenseQualificationRequest
    ) -> dict[UUID, QuarterReport]:
        # The database prefilter checks syntax only. Resolve the full period in the application.
        statement = (
            self._searchable_chunks(context, query, index)
            .with_only_columns(
                DocumentVersionRow.document_id,
                DocumentVersionRow.title,
                DocumentRow.document_type,
                DocumentVersionRow.published_at,
            )
            .where(
                func.replace(DocumentVersionRow.title, "_", " ").bool_op("~*")(
                    _QUARTER_TITLE_PATTERN
                )
            )
            .distinct()
            .limit(QUARTER_REPORT_LIMIT + 1)
            .execution_options(fixed_join_order=True)
        )
        with _join_order_scope(self._session, statement):
            rows = self._session.execute(statement).tuples().all()
        return (
            {
                document_id: QuarterReport(title, DocumentCategory(category), published_at)
                for document_id, title, category, published_at in rows
            }
            if len(rows) <= QUARTER_REPORT_LIMIT
            else {}
        )

    def quarter_passages(
        self,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        index: DenseQualificationRequest,
        document_ids: frozenset[UUID],
    ) -> tuple[tuple[QuarterPassage, ...], frozenset[str]]:
        if not 0 < len(document_ids) <= QUARTER_COMPARISON_DOCUMENT_LIMIT:
            return (), frozenset()
        statement = (
            self._searchable_chunks(context, query, index)
            .where(DocumentVersionRow.document_id.in_(document_ids))
            .add_columns(func.tsvector_to_array(ChunkRow.search_vector))
            .limit(QUARTER_PASSAGE_LIMIT + 1)
        )
        rows = self._session.execute(statement).tuples().all()
        if len(rows) > QUARTER_PASSAGE_LIMIT:
            return (), frozenset()
        query_terms = self._session.scalar(
            select(func.tsvector_to_array(func.to_tsvector("english", query.normalized_query)))
        )
        return (
            tuple(
                QuarterPassage(
                    _page_hit(chunk, document, version, block, kind, page, body, 1.0),
                    frozenset(terms),
                )
                for chunk, document, version, block, kind, page, body, terms in rows
            ),
            frozenset(query_terms or ()),
        )

    def search_observation(
        self,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        index: DenseQualificationRequest,
        metric: str,
        observation_date: date,
        selected_pages: Sequence[tuple[UUID, int]],
    ) -> LexicalSearchHit | None:
        """Weight the named metric above date terms and require the full date in the passage."""
        metric_query = func.plainto_tsquery("english", metric)
        suffix = f"{observation_date.day} {observation_date.year}"
        date_query = func.websearch_to_tsquery(
            "english",
            f"{month_name[observation_date.month]} {suffix} OR "
            f"{month_abbr[observation_date.month]} {suffix}",
        )
        score = (
            3 * func.ts_rank_cd(ChunkRow.search_vector, metric_query)
            + func.ts_rank_cd(ChunkRow.search_vector, date_query)
        ).label("observation_score")
        statement = (
            self._searchable_chunks(context, query, index)
            .add_columns(score)
            .where(
                ChunkRow.search_vector.bool_op("@@")(metric_query),
                func.strpos(ChunkRow.text, str(observation_date.year)) > 0,
            )
            .order_by(score.desc(), ChunkRow.id.asc())
            .limit(32)
        )
        if selected_pages:
            statement = statement.where(
                tuple_(
                    ChunkRow.document_version_id, func.coalesce(StructureBlockRow.page_number, 0)
                ).not_in(selected_pages)
            )
        for row in self._session.execute(statement).tuples():
            if contains_observation_date(row[6], observation_date):
                return _page_hit(*row)
        return None

    def text_neighbors(
        self,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        anchors: Sequence[UUID],
        *,
        embedding_config_version: str,
        dense_index_config_version: str,
    ) -> tuple[TextNeighbor, ...]:
        """Read the adjacent ordinals of selected chunks in the same active text chunk set."""
        if not anchors:
            return ()
        anchor = aliased(ChunkRow)
        offset = ChunkRow.ordinal - anchor.ordinal
        statement = (
            self._eligible_chunks(context, query)
            .join_from(
                ChunkRow,
                anchor,
                and_(
                    anchor.workspace_id == ChunkRow.workspace_id,
                    anchor.document_version_id == ChunkRow.document_version_id,
                    anchor.chunk_set_id == ChunkRow.chunk_set_id,
                    anchor.processing_run_id == ChunkRow.processing_run_id,
                    anchor.id.in_(anchors),
                    ChunkRow.ordinal.between(
                        anchor.ordinal - TEXT_NEIGHBOR_RADIUS, anchor.ordinal + TEXT_NEIGHBOR_RADIUS
                    ),
                    offset != 0,
                ),
            )
            .where(
                StructureBlockRow.source_locator_kind == SourceLocatorKind.TEXT_PASSAGE,
                ProcessingRunRow.state == ProcessingState.SEARCHABLE,
                ChunkRow.text == StructureBlockRow.text,
                ProcessingRunRow.embedding_config_version == embedding_config_version,
                ProcessingRunRow.dense_index_config_version == dense_index_config_version,
            )
            .add_columns(
                anchor.id,
                offset,
                func.tsvector_to_array(anchor.search_vector),
                func.tsvector_to_array(ChunkRow.search_vector),
                func.tsvector_to_array(func.to_tsvector("english", query.normalized_query)),
            )
        )
        return tuple(
            TextNeighbor(
                anchor_id=anchor_id,
                offset=position,
                hit=LexicalSearchHit(
                    chunk_id=chunk_id,
                    document_id=document_id,
                    document_version_id=version,
                    structure_block_id=block,
                    source_locator_kind=kind,
                    page_number=page,
                    text=body,
                    raw_score=1.0,
                ),
                anchor_terms=frozenset(anchor_terms),
                neighbor_terms=frozenset(neighbor_terms),
                query_terms=frozenset(query_terms),
            )
            for (
                chunk_id,
                document_id,
                version,
                block,
                kind,
                page,
                body,
                anchor_id,
                position,
                anchor_terms,
                neighbor_terms,
                query_terms,
            ) in self._session.execute(statement).tuples()
        )


def _page_hit(
    chunk_id: UUID,
    document_id: UUID,
    version: UUID,
    block: UUID,
    kind: SourceLocatorKind,
    page: int | None,
    body: str,
    score: float,
) -> LexicalSearchHit:
    return LexicalSearchHit(
        chunk_id=chunk_id,
        document_id=document_id,
        document_version_id=version,
        structure_block_id=block,
        source_locator_kind=kind,
        page_number=page,
        text=body,
        raw_score=float(score),
    )


class ImageRowReader(PostgresLexicalSearch):
    """Select table rows read from images. No other search returns them."""

    _locators = (SourceLocatorKind.PDF_IMAGE_REGION,)

    @classmethod
    def eligible(
        cls, context: WorkspaceContext, index: DenseQualificationRequest
    ) -> Select[tuple[UUID, UUID, UUID, UUID, SourceLocatorKind, int | None, str]]:
        """Require the active reading, its page image and the active text layer beside it."""
        request = index.model_copy(update={"lexical_config_version": IMAGE_EVIDENCE_PROFILE})
        text_layer = text_layer_run(
            ChunkRow.workspace_id,
            ChunkRow.document_version_id,
            lexical_config_version=index.lexical_config_version,
            embedding_config_version=index.embedding_config_version,
            dense_index_config_version=index.dense_index_config_version,
        )
        return cls._eligible_chunks(context, request).where(
            ProcessingRunRow.chunker_version == IMAGE_EVIDENCE_CHUNKER,
            ProcessingRunRow.state == ProcessingState.LEXICAL_READY,
            ChunkRow.text == StructureBlockRow.text,
            select(ImageEvidenceRow.structure_block_id)
            .where(
                ImageEvidenceRow.workspace_id == ChunkRow.workspace_id,
                ImageEvidenceRow.structure_block_id == ChunkRow.structure_block_id,
            )
            .exists(),
            text_layer.exists(),
        )

    def qualify(
        self, context: WorkspaceContext, request: DenseQualificationRequest
    ) -> dict[UUID, QualifiedDenseHit]:
        """Check again which of the given chunks are still eligible rows."""
        scores = {hit.chunk_id: hit.raw_score for hit in request.provider_hits}
        if not scores:
            return {}
        rows = self._session.execute(
            self.eligible(context, request).where(ChunkRow.id.in_(scores))
        ).tuples()
        return {
            row[0]: QualifiedDenseHit.model_validate(_page_hit(*row, scores[row[0]]).model_dump())
            for row in rows
        }


class PostgresArchiveSearchReader:
    """Read passage metadata together with canonical search eligibility."""

    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self._session_factory = session_factory

    def read(
        self,
        context: WorkspaceContext,
        *,
        query: LexicalSearchQuery | None,
        request: DenseQualificationRequest | None,
        metadata_term: str | None,
    ) -> ArchiveSearchCandidates:
        """Load canonical lane hits and originals in one session before application ranking."""
        if query is None and request is None:
            raise ValueError("archive discovery requires a lexical or dense query")
        if (
            query is not None
            and request is not None
            and (
                query.filters != request.filters
                or query.lexical_config_version != request.lexical_config_version
            )
        ):
            raise ValueError("hybrid archive lanes require identical eligibility scope")
        with self._session_factory() as session:
            lexical, dense = self._lanes(session, context, query, request)
            return ArchiveSearchCandidates(
                lexical=lexical,
                dense=dense,
                companies=(
                    self._find_companies(session, context, query.filters, metadata_term)
                    if query is not None and metadata_term is not None
                    else ()
                ),
                documents=(
                    self._find_documents(session, context, query.filters, metadata_term)
                    if query is not None and metadata_term is not None
                    else ()
                ),
            )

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
        lexical = (
            self._read_candidates(
                session,
                PostgresLexicalSearch(session).ranked_statement(context, query),
                LexicalSearchHit,
            )
            if query is not None
            else ()
        )
        dense: tuple[ArchiveSearchCandidate[QualifiedDenseHit], ...] = ()
        if request is not None and request.provider_hits:
            # Attach the validated provider scores without changing canonical eligibility.
            loaded = self._read_candidates(
                session,
                PostgresDenseCandidateQualifier.build_statement(context, request).add_columns(
                    case(
                        {item.chunk_id: item.raw_score for item in request.provider_hits},
                        value=ChunkRow.id,
                        else_=0.0,
                    ).label("raw_score")
                ),
                QualifiedDenseHit,
            )
            by_chunk = {item.hit.chunk_id: item for item in loaded}
            dense = tuple(
                by_chunk[item.chunk_id]
                for item in request.provider_hits
                if item.chunk_id in by_chunk
            )
        return lexical, dense

    @staticmethod
    def _read_candidates[Hit: LexicalSearchHit | QualifiedDenseHit](
        session: Session,
        statement: LexicalStatement,
        hit_type: type[Hit],
    ) -> tuple[ArchiveSearchCandidate[Hit], ...]:
        """Attach original metadata to either canonical lane in the same database query."""
        statement_with_metadata = statement.add_columns(
            display_title(), DocumentVersionRow.published_at
        ).join(
            OriginalArtifactRow,
            and_(
                OriginalArtifactRow.workspace_id == DocumentVersionRow.workspace_id,
                OriginalArtifactRow.document_version_id == DocumentVersionRow.id,
            ),
        )
        with _join_order_scope(session, statement):
            rows = session.execute(statement_with_metadata).tuples().all()
        return tuple(
            ArchiveSearchCandidate(
                hit=hit_type(
                    chunk_id=chunk,
                    document_id=document,
                    document_version_id=version,
                    structure_block_id=block,
                    source_locator_kind=kind,
                    page_number=page,
                    text=text,
                    raw_score=float(score),
                ),
                title=title,
                published_at=published_at,
            )
            for (
                chunk,
                document,
                version,
                block,
                kind,
                page,
                text,
                score,
                title,
                published_at,
            ) in rows
        )

    @staticmethod
    def _find_companies(
        session: Session, context: WorkspaceContext, filters: RetrievalFilters, term: str
    ) -> tuple[CompanySummary, ...]:
        try:
            ticker = TICKER_ADAPTER.validate_python(term)
        except ValidationError:
            return ()
        statement = (
            select(CompanyRow)
            .where(CompanyRow.workspace_id == context.workspace_id, CompanyRow.ticker == ticker)
            .order_by(CompanyRow.normalized_name, CompanyRow.id)
            .limit(ARCHIVE_SEARCH_LIMIT)
        )
        if filters.has_attribution:
            match = matches_attribution_filter(filters)
            if filters.selected_companies:
                match = or_(CompanyRow.id.in_(filters.selected_companies), match)
            matching_document = (
                select(DocumentRow.id)
                .select_from(DocumentCompanyRow)
                .join(
                    DocumentRow,
                    and_(
                        DocumentRow.workspace_id == DocumentCompanyRow.workspace_id,
                        DocumentRow.id == DocumentCompanyRow.document_id,
                    ),
                )
                .join(
                    DocumentVersionRow,
                    and_(
                        DocumentVersionRow.workspace_id == DocumentRow.workspace_id,
                        DocumentVersionRow.id == DocumentRow.current_version_id,
                    ),
                )
                .outerjoin_from(DocumentVersionRow, DocumentSourceAttributionRow)
                .where(
                    DocumentCompanyRow.workspace_id == CompanyRow.workspace_id,
                    DocumentCompanyRow.company_id == CompanyRow.id,
                    DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
                    match,
                    *publication_date_predicates(filters),
                )
                .exists()
            )
            statement = statement.where(matching_document)
        elif filters.selected_companies:
            statement = statement.where(CompanyRow.id.in_(filters.selected_companies))
        return tuple(
            CompanySummary.from_company(row.to_domain()) for row in session.scalars(statement)
        )

    _include_sec_html = False

    def _find_documents(
        self, session: Session, context: WorkspaceContext, filters: RetrievalFilters, term: str
    ) -> tuple[ArchiveDocumentHit, ...]:
        if not term:
            return ()
        title = display_title()
        statement = (
            select(
                DocumentRow.id.label("document_id"),
                DocumentVersionRow.id.label("document_version_id"),
                title,
                DocumentVersionRow.published_at,
                (OriginalArtifactRow.media_type != "text/html").label("original_available"),
            )
            .select_from(DocumentRow)
            .join(
                DocumentVersionRow,
                and_(
                    DocumentVersionRow.workspace_id == DocumentRow.workspace_id,
                    DocumentVersionRow.document_id == DocumentRow.id,
                    DocumentVersionRow.id == DocumentRow.current_version_id,
                ),
            )
            .join(
                OriginalArtifactRow,
                and_(
                    OriginalArtifactRow.workspace_id == DocumentVersionRow.workspace_id,
                    OriginalArtifactRow.document_version_id == DocumentVersionRow.id,
                ),
            )
            .where(
                DocumentRow.workspace_id == context.workspace_id,
                DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
                true() if self._include_sec_html else OriginalArtifactRow.media_type != "text/html",
                or_(
                    title.icontains(term, autoescape=True),
                    # The name by form and month still finds a filing with a short title.
                    original_title().icontains(term, autoescape=True),
                    DocumentVersionRow.title.icontains(term, autoescape=True),
                ),
                *publication_date_predicates(filters),
            )
            .order_by(
                (func.lower(title) == func.lower(term)).desc(),
                title,
                DocumentRow.id,
            )
            .limit(ARCHIVE_SEARCH_LIMIT)
        )
        if filters.has_attribution:
            statement = statement.outerjoin_from(DocumentVersionRow, DocumentSourceAttributionRow)
        statement = statement.where(*document_selection_predicates(filters))
        return tuple(
            ArchiveDocumentHit.model_validate(row) for row in session.execute(statement).mappings()
        )


class PostgresDenseCandidateQualifier:
    """Rehydrate dense provider hits only through eligible canonical state."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def current_document_version_ids(
        self, context: WorkspaceContext, document_ids: tuple[UUID, ...]
    ) -> tuple[UUID, ...]:
        """Resolve current versions within the trusted workspace."""

        statement = (
            select(DocumentRow.current_version_id)
            .where(
                DocumentRow.workspace_id == context.workspace_id,
                DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
                DocumentRow.id.in_(document_ids),
            )
            .order_by(DocumentRow.id)
        )
        return tuple(
            version_id for version_id in self._session.scalars(statement) if version_id is not None
        )

    def qualify(
        self,
        context: WorkspaceContext,
        request: DenseQualificationRequest,
    ) -> tuple[QualifiedDenseHit, ...]:
        """Return eligible hits in provider order without disclosing rejected IDs."""

        if not request.provider_hits:
            return ()
        statement = self.build_statement(context, request)
        with _join_order_scope(self._session, statement):
            rows = self._session.execute(statement).tuples().all()
        canonical_by_chunk_id = {
            chunk_id: (
                document_id,
                document_version_id,
                structure_block_id,
                source_locator_kind,
                page_number,
                text,
            )
            for (
                chunk_id,
                document_id,
                document_version_id,
                structure_block_id,
                source_locator_kind,
                page_number,
                text,
            ) in rows
        }
        qualified: list[QualifiedDenseHit] = []
        for provider_hit in request.provider_hits:
            canonical = canonical_by_chunk_id.get(provider_hit.chunk_id)
            if canonical is None:
                continue
            (
                document_id,
                document_version_id,
                structure_block_id,
                source_locator_kind,
                page_number,
                text,
            ) = canonical
            qualified.append(
                QualifiedDenseHit(
                    chunk_id=provider_hit.chunk_id,
                    document_id=document_id,
                    document_version_id=document_version_id,
                    structure_block_id=structure_block_id,
                    source_locator_kind=source_locator_kind,
                    page_number=page_number,
                    text=text,
                    raw_score=provider_hit.raw_score,
                )
            )
        return tuple(qualified)

    @staticmethod
    def build_statement(
        context: WorkspaceContext,
        request: DenseQualificationRequest,
    ) -> Select[tuple[UUID, UUID, UUID, UUID, SourceLocatorKind, int | None, str]]:
        """Build one query that rejects stale, foreign, or misconfigured vector hits."""

        statement = (
            select(
                ChunkRow.id,
                DocumentVersionRow.document_id,
                ChunkRow.document_version_id,
                ChunkRow.structure_block_id,
                cast(ColumnElement[SourceLocatorKind], StructureBlockRow.source_locator_kind),
                StructureBlockRow.page_number,
                ChunkRow.text,
            )
            .select_from(ChunkRow)
            .join(
                ChunkSetRow,
                and_(
                    ChunkSetRow.workspace_id == ChunkRow.workspace_id,
                    ChunkSetRow.id == ChunkRow.chunk_set_id,
                    ChunkSetRow.processing_run_id == ChunkRow.processing_run_id,
                    ChunkSetRow.document_version_id == ChunkRow.document_version_id,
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
                    StructureBlockRow.source_locator_kind.in_(RESEARCH_LOCATORS),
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
                    DocumentRow.current_version_id == DocumentVersionRow.id,
                ),
            )
            .where(
                ChunkRow.workspace_id == context.workspace_id,
                ChunkRow.id.in_(hit.chunk_id for hit in request.provider_hits),
                DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
                ChunkSetRow.is_active.is_(True),
                ChunkSetRow.lexical_config_version == request.lexical_config_version,
                ProcessingRunRow.state == ProcessingState.SEARCHABLE,
                ProcessingRunRow.lexical_config_version == request.lexical_config_version,
                ProcessingRunRow.embedding_config_version == request.embedding_config_version,
                ProcessingRunRow.dense_index_config_version == request.dense_index_config_version,
                *publication_date_predicates(request.filters),
            )
        )

        if request.filters.document_ids:
            statement = statement.where(DocumentRow.id.in_(request.filters.document_ids))
        if request.filters.has_attribution:
            statement = statement.outerjoin_from(DocumentVersionRow, DocumentSourceAttributionRow)
        statement = statement.where(*document_selection_predicates(request.filters))
        if request.filters.available_at_cutoff is not None:
            statement = statement.where(
                DocumentVersionRow.available_at.is_not(None),
                DocumentVersionRow.available_at <= request.filters.available_at_cutoff,
            )
        if request.filters.captured_at_cutoff is not None:
            statement = statement.where(
                DocumentVersionRow.captured_at <= request.filters.captured_at_cutoff,
            )
        return statement.execution_options(fixed_join_order=True)
