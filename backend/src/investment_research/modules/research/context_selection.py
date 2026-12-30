"""Select and expand research context from canonically qualified retrieval lanes."""

import re
from collections.abc import Set
from dataclasses import dataclass
from itertools import islice
from typing import NamedTuple
from uuid import UUID

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import (
    trace_operation,
)
from investment_research.modules.operations.ports import OperationSpan, OperationTracer
from investment_research.modules.processing.pdf_table_pairs import (
    ends_with_open_table,
    has_table_row,
)
from investment_research.modules.research.company_priority import CompanyPriorityReader
from investment_research.modules.research.focus_selection import FocusPolicy
from investment_research.modules.search.application import (
    normalize_lexical_query,
)
from investment_research.modules.search.company_metric_context import (
    best_company_metric_passage,
    company_metric_comparison,
    has_release_revenue,
    published_release_comparison,
    reserve_company_metric_passages,
)
from investment_research.modules.search.contracts import (
    M1_LANE_CANDIDATE_LIMIT,
    DenseQualificationRequest,
    LexicalSearchHit,
    LexicalSearchQuery,
    M1SelectionProfile,
    QualifiedDenseHit,
    SelectedRetrievalCandidate,
)
from investment_research.modules.search.fusion import (
    fit_rrf_context,
    fuse_rrf_hits,
    prioritize_documents,
)
from investment_research.modules.search.fusion_contracts import (
    COMPANY_PAGE_RRF_SELECTOR_VERSION,
    RrfFusedCandidate,
    RrfSelectionProfile,
)
from investment_research.modules.search.image_evidence import (
    IMAGE_EVIDENCE_LIMIT,
    add_image_evidence,
)
from investment_research.modules.search.observation_dates import (
    ends_with_observation_date,
    requested_observation_date,
)
from investment_research.modules.search.page_context import (
    PAGE_SELECTOR_VERSION,
    PDF_NEIGHBOR_ANCHOR_LIMIT,
    add_observation_context,
    add_page_context,
    add_pdf_neighbor,
    observation_metric,
    reserve_context_passages,
)
from investment_research.modules.search.ports import (
    CitedImageCheck,
    LexicalSearch,
)
from investment_research.modules.search.quarter_context import (
    QUARTER_COMPARISON_DOCUMENT_LIMIT,
    ReportingQuarter,
    add_quarter_context,
    comparison_quarters,
    prefer_quarter_releases,
    report_quarter,
    requested_single_quarter,
    restrict_requested_quarter_call,
    revenue_forecast_actual_passages,
)
from investment_research.modules.search.ranked_report_evidence import (
    ranked_financing_terms,
    ranked_report_passage,
    requested_ranked_report,
)
from investment_research.modules.search.report_source_context import (
    report_source_passages,
    requested_citation_report,
    requested_report_period,
    requested_report_source,
)
from investment_research.modules.search.selection import ranked_m1_candidates, select_m1_context
from investment_research.modules.search.table_headings import TableSelection, complete_tables
from investment_research.modules.search.text_neighbors import (
    TEXT_NEIGHBOR_ANCHOR_LIMIT,
    TEXT_NEIGHBOR_CONTEXT_LIMIT,
    TEXT_NEIGHBOR_SELECTOR_VERSION,
    select_text_neighbors,
)

type CanonicalRetrievalHit = LexicalSearchHit | QualifiedDenseHit
_COMPANY_POSSESSIVE = re.compile(r"(?<=\w)[\u2019']s\b", re.IGNORECASE)


class ContextSelection(NamedTuple):
    candidates: tuple[SelectedRetrievalCandidate, ...]
    fused_ranks: dict[UUID, int]
    selector_version: str
    chunk_limit: int


@dataclass(frozen=True, slots=True, kw_only=True)
class ResearchContextSelector:
    """Apply the same selection policy before reranking and during canonical revalidation."""

    company_priority: CompanyPriorityReader | None
    expand_text_neighbors: bool
    expand_page_context: bool
    tracer: OperationTracer | None
    focus_target: int = 5
    lane_limit: int = M1_LANE_CANDIDATE_LIMIT
    table_headings: bool = False
    # Rows read from images are only used while their page images can be checked.
    cited_images: CitedImageCheck | None = None

    def select(
        self,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        qualification_request: DenseQualificationRequest,
        question: str,
        profile: M1SelectionProfile | RrfSelectionProfile,
        reader: LexicalSearch,
        lexical_hits: tuple[LexicalSearchHit, ...],
        dense_hits: tuple[QualifiedDenseHit, ...],
        *,
        span: OperationSpan | None = None,
    ) -> ContextSelection:
        """Select eligible passages using the caller's scoped reader and context limits."""

        profile, selector_version, chunk_limit = self._effective_profile(profile)
        preferred_documents = self._preferred_documents(
            context, query, question, selector_version, lexical_hits, dense_hits, span
        )
        policy = FocusPolicy(query.filters.focus_versions, self.focus_target)
        selected_candidates, fused_ranks = self._select_context(
            policy=policy,
            lexical_hits=lexical_hits,
            dense_hits=dense_hits,
            profile=profile,
            preferred_documents=preferred_documents,
        )
        original = selected_candidates
        if selector_version == PAGE_SELECTOR_VERSION:
            selected_candidates = self._expand_pages(
                context,
                query,
                qualification_request,
                question,
                profile,
                reader,
                selected_candidates,
            )
        if self.expand_text_neighbors and isinstance(profile, RrfSelectionProfile):
            selected_candidates = self._add_text_neighbors(
                context,
                query,
                qualification_request,
                question,
                profile,
                reader,
                selected_candidates,
            )
        if selector_version == PAGE_SELECTOR_VERSION:
            selected_candidates = self._reserve_page_evidence(
                context,
                query,
                qualification_request,
                question,
                profile,
                reader,
                selected_candidates,
                lexical_hits,
                dense_hits,
                fused_ranks,
                preferred_documents,
            )
        if preferred_documents:
            selector_version = COMPANY_PAGE_RRF_SELECTOR_VERSION
        if policy.pins and selected_candidates != original:
            selected_candidates = self._fit_expansion(
                policy, selected_candidates, original, chunk_limit, profile.context_character_limit
            )
        return ContextSelection(selected_candidates, fused_ranks, selector_version, chunk_limit)

    def add_table_headings(
        self,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        index: DenseQualificationRequest,
        question: str,
        reader: LexicalSearch,
        selected: tuple[SelectedRetrievalCandidate, ...],
        *,
        chunk_limit: int,
        character_limit: int,
    ) -> TableSelection:
        """Complete the final selection, after any reranking that could drop a bare heading."""

        tables = tuple(
            item.chunk_id
            for item in selected
            if item.source_locator_kind is SourceLocatorKind.PDF_PAGE and has_table_row(item.text)
        )
        open_tables = tuple(
            item.chunk_id
            for item in selected
            if item.source_locator_kind is SourceLocatorKind.PDF_PAGE
            and ends_with_open_table(item.text)
        )
        return complete_tables(
            question,
            selected,
            reader.earlier_pdf_chunks(context, query, index, tables) if tables else (),
            reader.later_pdf_chunks(context, query, index, open_tables) if open_tables else (),
            chunk_limit=chunk_limit,
            character_limit=character_limit,
            # Focus documents have reserved slots, so an added chunk may only use free space.
            may_replace=not query.filters.focus_versions,
        )

    def add_image_evidence(
        self,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        index: DenseQualificationRequest,
        question: str,
        reader: LexicalSearch,
        selected: tuple[SelectedRetrievalCandidate, ...],
        *,
        chunk_limit: int,
        character_limit: int,
        keep: frozenset[UUID],
    ) -> tuple[SelectedRetrievalCandidate, ...]:
        """Add table rows read from images. If the question names one company, only from it."""

        hits = tuple(reader.image_evidence(context, query, index))
        if (
            hits
            and self.company_priority is not None
            and not query.filters.has_single_company_scope
        ):
            match = self.company_priority.resolve(
                context, question, {hit.document_id for hit in hits}
            )
            if match.matched_company_count == 1:
                hits = tuple(hit for hit in hits if hit.document_id in match.document_ids)
        check = self.cited_images
        intact = (hit for hit in hits if check and check.is_intact(context, hit.structure_block_id))
        return add_image_evidence(
            selected,
            tuple(islice(intact, IMAGE_EVIDENCE_LIMIT)),
            chunk_limit=chunk_limit,
            character_limit=character_limit,
            may_replace=not query.filters.focus_versions,
            keep=keep,
        )

    @staticmethod
    def _fit_expansion(
        policy: FocusPolicy,
        expanded: tuple[SelectedRetrievalCandidate, ...],
        original: tuple[SelectedRetrievalCandidate, ...],
        limit: int,
        characters: int,
    ) -> tuple[SelectedRetrievalCandidate, ...]:
        """Recover displaced groups while retaining canonical rank order for lane hits."""
        selected = policy.select((*expanded, *original), limit, characters)
        positions = {hit.chunk_id: i for i, hit in enumerate(original)}
        ordered = iter(
            sorted(
                (hit for hit in selected if hit.chunk_id in positions),
                key=lambda hit: positions[hit.chunk_id],
            )
        )
        return tuple(
            (next(ordered) if hit.chunk_id in positions else hit).model_copy(
                update={"selection_rank": rank}
            )
            for rank, hit in enumerate(selected, 1)
        )

    def _effective_profile[ProfileT: M1SelectionProfile | RrfSelectionProfile](
        self, profile: ProfileT
    ) -> tuple[ProfileT, str, int]:
        """Return the profile, selector version, and chunk limit after expansion caps."""

        if not (self.expand_text_neighbors or self.expand_page_context) or not isinstance(
            profile, RrfSelectionProfile
        ):
            return profile, profile.selector_config_version, profile.context_chunk_limit
        chunk_limit = min(profile.context_chunk_limit, TEXT_NEIGHBOR_CONTEXT_LIMIT)
        selector_version = (
            PAGE_SELECTOR_VERSION if self.expand_page_context else TEXT_NEIGHBOR_SELECTOR_VERSION
        )
        return (
            profile.model_copy(update={"context_chunk_limit": chunk_limit}),
            selector_version,
            chunk_limit,
        )

    def _preferred_documents(
        self,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        question: str,
        selector_version: str,
        lexical_hits: tuple[LexicalSearchHit, ...],
        dense_hits: tuple[QualifiedDenseHit, ...],
        span: OperationSpan | None,
    ) -> frozenset[UUID]:
        """Resolve question-named company documents and record only safe priority counts."""

        preferred_documents: frozenset[UUID] = frozenset()
        if query.filters.has_single_company_scope:
            priority_reason = "explicit_company_filter"
        elif self.company_priority is None or selector_version != PAGE_SELECTOR_VERSION:
            priority_reason = "priority_unavailable"
        else:
            match = self.company_priority.resolve(
                context,
                question,
                {hit.document_id for hit in lexical_hits} | {hit.document_id for hit in dense_hits},
            )
            preferred_documents = match.document_ids
            priority_reason = match.reason
            if span is not None and match.matched_company_count is not None:
                span.set_attribute(
                    "company_priority.matched_company_count", match.matched_company_count
                )
        if span is not None:
            span.set_attribute("company_priority.reason", priority_reason)
            span.set_attribute(
                "company_priority.preferred_document_count", len(preferred_documents)
            )
        return preferred_documents

    def _add_text_neighbors(
        self,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        qualification_request: DenseQualificationRequest,
        question: str,
        profile: RrfSelectionProfile,
        reader: LexicalSearch,
        selected_candidates: tuple[SelectedRetrievalCandidate, ...],
    ) -> tuple[SelectedRetrievalCandidate, ...]:
        """Add adjacent text passages around the leading text anchors."""

        anchors = tuple(
            item.chunk_id
            for item in selected_candidates[:TEXT_NEIGHBOR_ANCHOR_LIMIT]
            if item.source_locator_kind is SourceLocatorKind.TEXT_PASSAGE
        )
        if not anchors:
            return selected_candidates
        expanded, _ = select_text_neighbors(
            question,
            selected_candidates,
            reader.text_neighbors(
                context,
                query,
                anchors,
                embedding_config_version=qualification_request.embedding_config_version,
                dense_index_config_version=qualification_request.dense_index_config_version,
            ),
            chunk_limit=profile.context_chunk_limit,
            character_limit=profile.context_character_limit,
        )
        return expanded

    def _reserve_page_evidence(
        self,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        qualification_request: DenseQualificationRequest,
        question: str,
        profile: M1SelectionProfile | RrfSelectionProfile,
        reader: LexicalSearch,
        selected_candidates: tuple[SelectedRetrievalCandidate, ...],
        lexical_hits: tuple[LexicalSearchHit, ...],
        dense_hits: tuple[QualifiedDenseHit, ...],
        fused_ranks: dict[UUID, int],
        preferred_documents: frozenset[UUID],
    ) -> tuple[SelectedRetrievalCandidate, ...]:
        """Apply the page selector's neighbor, metric, quarter, and report reservations in order."""

        pdf_anchors = tuple(
            item.chunk_id
            for item in selected_candidates[:PDF_NEIGHBOR_ANCHOR_LIMIT]
            if item.source_locator_kind is SourceLocatorKind.PDF_PAGE
        )
        if pdf_anchors:
            selected_candidates = add_pdf_neighbor(
                question,
                selected_candidates,
                reader.pdf_neighbors(context, query, qualification_request, pdf_anchors),
                chunk_limit=profile.context_chunk_limit,
                character_limit=profile.context_character_limit,
            )
        expanded = self._expand_company_metrics(
            context,
            query,
            qualification_request,
            question,
            profile,
            reader,
            selected_candidates,
        )
        selected_candidates = (
            expanded
            if expanded is not None
            else self._expand_quarters(
                context,
                query,
                qualification_request,
                question,
                profile,
                reader,
                selected_candidates,
            )
        )
        selected_candidates = self._reserve_ranked_report_evidence(
            context,
            query,
            qualification_request,
            question,
            profile,
            reader,
            selected_candidates,
            (*lexical_hits, *dense_hits),
            fused_ranks,
            preferred_documents,
        )
        selected_candidates = self._reserve_ordinal_release(
            context,
            query,
            qualification_request,
            question,
            profile,
            reader,
            selected_candidates,
            lexical_hits,
            preferred_documents,
        )
        selected_candidates = self._reserve_published_release_comparison(
            context,
            query,
            qualification_request,
            question,
            profile,
            reader,
            selected_candidates,
            lexical_hits,
        )
        terms = ranked_financing_terms(question, lexical_hits, fused_ranks, selected_candidates)
        if terms is None:
            return selected_candidates
        return add_page_context(
            selected_candidates,
            (terms,),
            chunk_limit=profile.context_chunk_limit,
            character_limit=profile.context_character_limit,
        )

    def _reserve_ordinal_release(
        self,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        index: DenseQualificationRequest,
        question: str,
        profile: M1SelectionProfile | RrfSelectionProfile,
        reader: LexicalSearch,
        selected: tuple[SelectedRetrievalCandidate, ...],
        lexical_hits: tuple[LexicalSearchHit, ...],
        preferred_documents: frozenset[UUID],
    ) -> tuple[SelectedRetrievalCandidate, ...]:
        request = requested_citation_report(question)
        if request is None or not request.ordinal_release:
            return selected
        documents = (
            {hit.document_id for hit in lexical_hits}
            if query.filters.has_single_company_scope
            else preferred_documents
        )
        if not documents:
            return selected
        reports = reader.quarter_reports(context, query, index)
        matching = {
            doc
            for doc, report in reports.items()
            if doc in documents
            and requested_report_period(report.title, request, category=report.category) is not None
        }
        nominee = next((hit for hit in lexical_hits if hit.document_id in matching), None)
        if nominee is None or len(matching) != 1:
            return selected
        return reserve_context_passages(
            (nominee,),
            selected,
            chunk_limit=profile.context_chunk_limit,
            character_limit=profile.context_character_limit,
        )

    def _reserve_published_release_comparison(
        self,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        index: DenseQualificationRequest,
        question: str,
        profile: M1SelectionProfile | RrfSelectionProfile,
        reader: LexicalSearch,
        selected: tuple[SelectedRetrievalCandidate, ...],
        lexical_hits: tuple[LexicalSearchHit, ...],
    ) -> tuple[SelectedRetrievalCandidate, ...]:
        if (
            self.company_priority is None
            or query.filters.has_single_company_scope
            or profile.context_chunk_limit < 2
            or not (request := published_release_comparison(question))
        ):
            return selected
        reports = {
            doc
            for doc, report in reader.quarter_reports(context, query, index).items()
            if request.matches(report)
        }
        nominees: list[LexicalSearchHit] = []
        seen: set[UUID] = set()
        for issuer in request.companies:
            match = self.company_priority.resolve(context, issuer, reports, explicit_mention=True)
            if len(match.document_ids) != 1 or seen.intersection(match.document_ids):
                return selected
            nominee = next(
                (
                    hit
                    for hit in lexical_hits
                    if hit.document_id in match.document_ids and has_release_revenue(hit)
                ),
                None,
            )
            if nominee is None:
                return selected
            nominees.append(nominee)
            seen.add(nominee.document_id)
        return reserve_company_metric_passages(
            nominees,
            selected,
            chunk_limit=profile.context_chunk_limit,
            character_limit=profile.context_character_limit,
        )

    def _reserve_ranked_report_evidence(
        self,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        index: DenseQualificationRequest,
        question: str,
        profile: M1SelectionProfile | RrfSelectionProfile,
        reader: LexicalSearch,
        selected: tuple[SelectedRetrievalCandidate, ...],
        hits: tuple[CanonicalRetrievalHit, ...],
        fused_ranks: dict[UUID, int],
        preferred_documents: frozenset[UUID],
    ) -> tuple[SelectedRetrievalCandidate, ...]:
        if not (request := requested_ranked_report(question)):
            return selected
        documents = (
            {hit.document_id for hit in hits}
            if query.filters.has_single_company_scope
            else preferred_documents
        )
        if not documents and self.company_priority is not None:
            company_question = _COMPANY_POSSESSIVE.sub("", question)
            if company_question != question:
                documents = self.company_priority.resolve(
                    context, company_question, {hit.document_id for hit in hits}
                ).document_ids
        if not documents:
            return selected
        filters = query.filters.model_copy(update={"document_ids": tuple(sorted(documents))})
        reports = reader.quarter_reports(
            context,
            query.model_copy(update={"filters": filters}),
            index.model_copy(update={"filters": filters}),
        )
        hit = ranked_report_passage(
            request,
            {doc: report.title for doc, report in reports.items() if doc in documents},
            hits,
            fused_ranks,
            selected,
        )
        if hit is None:
            return selected
        return reserve_context_passages(
            (hit,),
            selected,
            chunk_limit=profile.context_chunk_limit,
            character_limit=profile.context_character_limit,
        )

    def _expand_company_metrics(
        self,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        index: DenseQualificationRequest,
        question: str,
        profile: M1SelectionProfile | RrfSelectionProfile,
        reader: LexicalSearch,
        selected: tuple[SelectedRetrievalCandidate, ...],
    ) -> tuple[SelectedRetrievalCandidate, ...] | None:
        if (
            query.filters.has_single_company_scope
            or self.company_priority is None
            or profile.context_chunk_limit < 2
            or not (requests := company_metric_comparison(question))
        ):
            return None
        titles = {
            doc: report.title
            for doc, report in reader.quarter_reports(context, query, index).items()
        }
        seen_documents: set[UUID] = set()
        nominees: list[LexicalSearchHit] = []
        for request in requests:
            company_documents = self.company_priority.resolve(
                context, request.company, titles.keys(), explicit_mention=True
            ).document_ids
            if not company_documents or seen_documents & company_documents:
                return None
            seen_documents.update(company_documents)
            reports = frozenset(
                doc_id
                for doc_id in company_documents
                if (period := report_quarter(titles[doc_id])) is not None
                and request.quarter.matches(period)
            )
            if not 0 < len(reports) <= QUARTER_COMPARISON_DOCUMENT_LIMIT:
                return None
            passages, _ = reader.quarter_passages(context, query, index, reports)
            nominee = best_company_metric_passage(request.metric, passages)
            if nominee is None:
                return None
            nominees.append(nominee)
        return reserve_company_metric_passages(
            nominees,
            selected,
            chunk_limit=profile.context_chunk_limit,
            character_limit=profile.context_character_limit,
        )

    def _expand_quarters(
        self,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        index: DenseQualificationRequest,
        question: str,
        profile: M1SelectionProfile | RrfSelectionProfile,
        reader: LexicalSearch,
        selected: tuple[SelectedRetrievalCandidate, ...],
    ) -> tuple[SelectedRetrievalCandidate, ...]:
        quarters = comparison_quarters(question)
        single_quarter = requested_single_quarter(question) if not quarters else None
        if single_quarter is not None:
            quarters = (single_quarter.quarter,)
        source_request = requested_report_source(question)
        if (not quarters and source_request is None) or (
            not query.filters.has_single_company_scope and self.company_priority is None
        ):
            return selected
        titles = {
            doc: report.title
            for doc, report in reader.quarter_reports(context, query, index).items()
        }
        allowed: Set[UUID]
        if not query.filters.has_single_company_scope and self.company_priority is not None:
            company_question = _COMPANY_POSSESSIVE.sub("", question)
            match = self.company_priority.resolve(context, company_question, titles.keys())
            if (
                single_quarter is not None or source_request is not None
            ) and match.reason == "no_company_match":
                mentions = set(re.findall(r"\b([A-Z][A-Za-z0-9.-]+)[\u2019']s\b", question))
                if source_request is not None:
                    mentions.update(re.findall(r"\b(?:did|does) ([A-Z][A-Za-z0-9.-]+)\b", question))
                if len(mentions) == 1:
                    match = self.company_priority.resolve(
                        context, next(iter(mentions)), titles.keys(), explicit_mention=True
                    )
            allowed = match.document_ids
        else:
            allowed = titles.keys()
        bounds = {
            "chunk_limit": profile.context_chunk_limit,
            "character_limit": profile.context_character_limit,
        }
        if source_request is not None:
            source_reports = {
                doc_id: period
                for doc_id in allowed
                if (period := requested_report_period(titles[doc_id], source_request)) is not None
            }
            if set(source_reports.values()) == set(source_request.quarters):
                content_query = query.model_copy(
                    update={
                        "normalized_query": normalize_lexical_query(source_request.content_query)
                    }
                )
                passages, terms = reader.quarter_passages(
                    context, content_query, index, frozenset(source_reports)
                )
                nominees = report_source_passages(source_request, source_reports, passages, terms)
                if nominees:
                    return reserve_context_passages(nominees, selected, **bounds)
        if not quarters:
            return selected
        reports: dict[UUID, ReportingQuarter] = {}
        for document_id in allowed:
            reported = report_quarter(titles[document_id])
            if reported is not None:
                for quarter in quarters:
                    if quarter.matches(reported):
                        reports[document_id] = quarter
                        break
        reports = prefer_quarter_releases(question, quarters, reports, titles)
        if single_quarter is not None:
            reports = restrict_requested_quarter_call(question, reports, titles)
        if (
            set(reports.values()) != set(quarters)
            or len(reports) > QUARTER_COMPARISON_DOCUMENT_LIMIT
        ):
            return selected
        passages, terms = reader.quarter_passages(context, query, index, frozenset(reports))
        expanded = add_quarter_context(
            question,
            quarters,
            reports,
            passages,
            terms,
            selected,
            require_quantity=single_quarter is None or single_quarter.require_quantity,
            **bounds,
        )
        nominees = revenue_forecast_actual_passages(question, quarters, reports, passages)
        return reserve_company_metric_passages(nominees, expanded, **bounds)

    @staticmethod
    def _expand_pages(
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        index: DenseQualificationRequest,
        question: str,
        profile: M1SelectionProfile | RrfSelectionProfile,
        reader: LexicalSearch,
        selected: tuple[SelectedRetrievalCandidate, ...],
    ) -> tuple[SelectedRetrievalCandidate, ...]:
        bounds = {
            "chunk_limit": profile.context_chunk_limit,
            "character_limit": profile.context_character_limit,
        }
        # A single dated observation must earn new context through the exact-date lane.
        if not ends_with_observation_date(question):
            selected = add_page_context(
                selected, reader.search_pages(context, query, index), **bounds
            )
        metric = observation_metric(question)
        date = requested_observation_date(question)
        if metric is not None and date is not None:
            selected_pages = tuple(
                (item.document_version_id, item.page_number)
                for item in selected
                if item.page_number is not None
            )
            hit = reader.search_observation(context, query, index, metric, date, selected_pages)
            if hit is not None:
                selected = add_observation_context(selected, hit, **bounds)
        return selected

    def fuse(
        self,
        *,
        lexical_hits: tuple[LexicalSearchHit, ...],
        dense_hits: tuple[QualifiedDenseHit, ...],
    ) -> tuple[RrfFusedCandidate, ...]:
        with trace_operation(self.tracer, "search.rrf") as span:
            candidates = fuse_rrf_hits(
                lexical_hits=lexical_hits, dense_hits=dense_hits, lane_limit=self.lane_limit
            )
            if span is not None:
                span.set_attribute("candidate.count", len(candidates))
            return candidates

    def _select_context(
        self,
        *,
        policy: FocusPolicy,
        lexical_hits: tuple[LexicalSearchHit, ...],
        dense_hits: tuple[QualifiedDenseHit, ...],
        profile: M1SelectionProfile | RrfSelectionProfile,
        preferred_documents: Set[UUID] = frozenset(),
    ) -> tuple[tuple[SelectedRetrievalCandidate, ...], dict[UUID, int]]:
        """Normalize either policy to the existing canonical source contract."""

        if isinstance(profile, M1SelectionProfile):
            if policy.pins:
                pool = tuple(ranked_m1_candidates(lexical_hits, dense_hits))
                return policy.select(
                    pool, profile.context_chunk_limit, profile.context_character_limit
                ), {}
            result = select_m1_context(
                lexical_hits=lexical_hits, dense_hits=dense_hits, profile=profile
            )
            return result.candidates, {}

        ranked = self.fuse(lexical_hits=lexical_hits, dense_hits=dense_hits)
        if policy.pins:
            pool = tuple(
                SelectedRetrievalCandidate(
                    **item.hit.model_dump(),
                    origin=item.contributions[0].origin,
                    rank=item.contributions[0].rank,
                    selection_rank=1,
                )
                for item in prioritize_documents(ranked, preferred_documents)
            )
            selected = policy.select(
                pool, profile.context_chunk_limit, profile.context_character_limit
            )
            return selected, {item.hit.chunk_id: item.fused_rank for item in ranked}
        selected = tuple(
            SelectedRetrievalCandidate(
                **item.candidate.hit.model_dump(),
                origin=item.candidate.contributions[0].origin,
                rank=item.candidate.contributions[0].rank,
                selection_rank=item.selection_rank,
            )
            for item in fit_rrf_context(ranked, profile, preferred_documents=preferred_documents)
        )
        return selected, {item.hit.chunk_id: item.fused_rank for item in ranked}
