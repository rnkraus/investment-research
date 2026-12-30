"""Research retrieval orchestration and its M1 provider policy."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from time import sleep
from typing import Literal, NamedTuple
from uuid import UUID, uuid4

from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import (
    ExecuteProviderOperationService,
    ProviderBudgetExceededError,
    ProviderUsageExceededReservationError,
    trace_operation,
)
from investment_research.modules.operations.ports import OperationSpan, OperationTracer
from investment_research.modules.research.company_priority import CompanyPriorityReader
from investment_research.modules.research.company_search import (
    CompanySearchReader,
    allows_company_search,
    company_queries,
    merge_company_hits,
)
from investment_research.modules.research.context_selection import (
    CanonicalRetrievalHit,
    ContextSelection,
    ResearchContextSelector,
)
from investment_research.modules.research.contracts import (
    CanonicalCandidateSource,
    QueryDecompositionMode,
    ResearchProgressStage,
    ResearchRetrievalInput,
    ResearchRetrievalResult,
)
from investment_research.modules.research.conversations import ConversationTurnAdmission
from investment_research.modules.research.domain import ResearchRequest, TemporalMode
from investment_research.modules.research.errors import (
    ResearchProviderUnavailableError,
    ResearchSourceIneligibleError,
)
from investment_research.modules.research.focus_retrieval import focus_query, merge_hits
from investment_research.modules.research.focus_selection import FocusPolicy
from investment_research.modules.research.luna_reranking import (
    LUNA_RERANK_POOL_LIMIT,
    AccountedLunaReranker,
)
from investment_research.modules.research.ports import (
    ResearchRetrievalUnitOfWork,
    ResearchRetrievalUnitOfWorkFactory,
)
from investment_research.modules.research.query_planning import (
    AccountedQueryPlanner,
    has_explicit_multiple_search_goals,
    search_lexical_queries,
)
from investment_research.modules.research.reranking import AccountedRerankingService
from investment_research.modules.search.application import (
    build_lexical_search_query,
)
from investment_research.modules.search.contracts import (
    COMPANY_SEARCH_LIMIT,
    M1_CONTEXT_CHARACTER_LIMIT,
    M1_CONTEXT_CHUNK_LIMIT,
    M1_LANE_CANDIDATE_LIMIT,
    M1_PROVIDER_MAX_ATTEMPTS,
    M1_PROVIDER_RETRY_DELAY_SECONDS,
    DenseQualificationRequest,
    DenseRetrievalProfile,
    DenseRetrievalQuery,
    LexicalSearchHit,
    LexicalSearchProfile,
    LexicalSearchQuery,
    M1SelectionProfile,
    QualifiedDenseHit,
    SelectedRetrievalCandidate,
    company_search_selector_version,
    image_evidence_selector_version,
    report_selector_version,
    table_heading_selector_version,
)
from investment_research.modules.search.domain import (
    LEXICAL_ORDER_SELECTOR_CONFIG_VERSION,
    RetrievalCandidate,
    RetrievalFilters,
    RetrievalMode,
    RetrievalOrigin,
    RetrievalRun,
    ScopeRanks,
)
from investment_research.modules.search.fusion_contracts import (
    LUNA_POINTWISE_SELECTORS,
    LUNA_RERANK_SELECTOR_VERSION,
    RrfSelectionProfile,
    labeled_selector_version,
)
from investment_research.modules.search.ports import (
    CitedImageCheck,
    DenseRetriever,
    EmbeddingProvider,
    LexicalSearch,
    SearchProviderContractError,
    SearchProviderError,
    SearchProviderTransientError,
)
from investment_research.modules.search.quarter_context import (
    comparison_quarters,
    revenue_forecast_actual_request,
)
from investment_research.modules.search.query_embedding import AccountedQueryEmbedding
from investment_research.modules.search.query_embedding import (
    QueryEmbeddingAccountingProfile as QueryEmbeddingAccountingProfile,
)
from investment_research.modules.search.reranking import prepare_rrf_reranking
from investment_research.modules.search.reranking_contracts import (
    RrfRerankingProfile,
    RrfRerankingSelectionResult,
)
from investment_research.modules.search.table_headings import added_headings

type Clock = Callable[[], datetime]
type IdentifierFactory = Callable[[], UUID]
type Sleeper = Callable[[float], None]


@dataclass(frozen=True, slots=True)
class M1QueryRetrievalDependencies:
    """Complete provider and policy bundle required by M1 dual-lane retrieval."""

    embedding_provider: EmbeddingProvider
    dense_retriever: DenseRetriever
    dense_profile: DenseRetrievalProfile
    selection_profile: M1SelectionProfile | RrfSelectionProfile | RrfRerankingProfile
    provider_operation_executor: ExecuteProviderOperationService
    embedding_accounting: QueryEmbeddingAccountingProfile
    retry_delay_seconds: float = M1_PROVIDER_RETRY_DELAY_SECONDS
    sleeper: Sleeper = sleep
    reranking: AccountedRerankingService | None = None

    def __post_init__(self) -> None:
        """Keep injected retry timing inside the frozen M1 policy."""

        if not 0 <= self.retry_delay_seconds <= M1_PROVIDER_RETRY_DELAY_SECONDS:
            raise ValueError("query provider retry delay must be between 0 and 0.25 seconds")
        if isinstance(self.selection_profile, RrfRerankingProfile) != (self.reranking is not None):
            raise ValueError("reranking policy and accounted service must be configured together")


# One vector query accepts this many document versions.
_COMPANY_VERSION_LIMIT = 100


class _CompanyLane(NamedTuple):
    """One company's own search with its provider hits."""

    query: LexicalSearchQuery
    dense: DenseQualificationRequest


class _LaneQuery(NamedTuple):
    """Inputs that reproduce both canonical lanes in any later transaction."""

    query: LexicalSearchQuery
    additional_queries: tuple[str, ...]
    qualification_request: DenseQualificationRequest
    focus_request: DenseQualificationRequest | None
    companies: tuple[_CompanyLane, ...] = ()


class _LaneSnapshot(NamedTuple):
    """Lexical hits and qualified dense hits read in one transaction."""

    lexical: tuple[LexicalSearchHit, ...]
    dense: tuple[QualifiedDenseHit, ...]
    ranks: ScopeRanks | None = None


class _ProviderReranking(NamedTuple):
    """Provider reranking result and the detached snapshot it was computed from."""

    result: RrfRerankingSelectionResult
    snapshot: _LaneSnapshot


class _LunaPreparation(NamedTuple):
    """Luna ranking (None on fallback) with the baseline and snapshot it must still match."""

    selection: tuple[SelectedRetrievalCandidate, ...] | None
    baseline: ContextSelection
    snapshot: _LaneSnapshot


class _DualLaneSelection(NamedTuple):
    """Final selection and audit values persisted with one dual-lane retrieval run."""

    candidates: tuple[SelectedRetrievalCandidate, ...]
    fused_ranks: dict[UUID, int]
    selector_version: str
    chunk_limit: int
    reranker_scores: dict[UUID, float]
    structured_hits: tuple[LexicalSearchHit, ...]


def _provider_unavailable(
    request_id: UUID, error: SearchProviderError
) -> ResearchProviderUnavailableError:
    """Map a classified search-provider failure to the research-facing error."""

    return ResearchProviderUnavailableError(
        request_id,
        retriable=isinstance(error, SearchProviderTransientError),
    )


def _canonical_source(
    retrieval_candidate_id: UUID,
    hit: LexicalSearchHit | SelectedRetrievalCandidate,
) -> CanonicalCandidateSource:
    """Expose one persisted candidate's canonical chunk as a research source."""

    return CanonicalCandidateSource(
        retrieval_candidate_id=retrieval_candidate_id,
        chunk_id=hit.chunk_id,
        document_id=hit.document_id,
        document_version_id=hit.document_version_id,
        structure_block_id=hit.structure_block_id,
        source_locator_kind=hit.source_locator_kind,
        page_number=hit.page_number,
        text=hit.text,
    )


def build_effective_retrieval_filters(
    retrieval_input: ResearchRetrievalInput,
) -> RetrievalFilters:
    """Translate a research time mode into the exact predicates Search must execute."""

    available_at_cutoff = None
    captured_at_cutoff = None
    if retrieval_input.temporal_mode is TemporalMode.PUBLIC_KNOWLEDGE:
        available_at_cutoff = retrieval_input.cutoff_at
    elif retrieval_input.temporal_mode is TemporalMode.PERSONAL_ARCHIVE:
        available_at_cutoff = retrieval_input.cutoff_at
        captured_at_cutoff = retrieval_input.cutoff_at

    return RetrievalFilters(
        document_ids=retrieval_input.document_ids,
        company_id=retrieval_input.company_id,
        company_ids=retrieval_input.company_ids,
        source_authors=retrieval_input.source_authors,
        source_handles=retrieval_input.source_handles,
        source_attribution=retrieval_input.source_attribution,
        source_attribution_kind=retrieval_input.source_attribution_kind,
        published_from=retrieval_input.published_from,
        published_to=retrieval_input.published_to,
        available_at_cutoff=available_at_cutoff,
        captured_at_cutoff=captured_at_cutoff,
    )


def _check_focus_versions(
    reader: LexicalSearch, context: WorkspaceContext, query: LexicalSearchQuery
) -> None:
    """Reject missing or replaced versions before committing either retrieval path."""

    pins = query.filters.focus_versions
    if (
        pins
        and reader.eligible_focus_versions(context, query, tuple(pin.document_id for pin in pins))
        != pins
    ):
        raise ResearchSourceIneligibleError("focus documents unavailable")


def _stored_run(request: ResearchRequest, run: RetrievalRun) -> RetrievalRun:
    if not request.incognito:
        return run
    marker = request.for_storage().question
    return run.model_copy(update={"query_text": marker, "normalized_query": marker})


class RetrieveResearchService:
    """Create one request and atomically persist its qualified retrieval result."""

    def __init__(
        self,
        *,
        unit_of_work_factory: ResearchRetrievalUnitOfWorkFactory,
        search_profile: LexicalSearchProfile,
        m1_query_retrieval: M1QueryRetrievalDependencies | None = None,
        query_planner: AccountedQueryPlanner | None = None,
        company_priority: CompanyPriorityReader | None = None,
        luna_reranker: AccountedLunaReranker | None = None,
        expand_text_neighbors: bool = False,
        expand_page_context: bool = False,
        report_scope: bool = False,
        company_search: int = 0,
        company_search_reader: CompanySearchReader | None = None,
        passage_labels: bool = False,
        table_headings: bool = False,
        cited_images: CitedImageCheck | None = None,
        focus_target: int = 5,
        tracer: OperationTracer | None = None,
        clock: Clock = lambda: datetime.now(UTC),
        identifier_factory: IdentifierFactory = uuid4,
    ) -> None:
        if (
            m1_query_retrieval is not None
            and isinstance(
                m1_query_retrieval.selection_profile, (RrfSelectionProfile, RrfRerankingProfile)
            )
            and max(
                search_profile.candidate_limit,
                m1_query_retrieval.dense_profile.candidate_limit,
            )
            > M1_LANE_CANDIDATE_LIMIT
        ):
            raise ValueError("RRF requires at most twenty candidates per lane")
        self._unit_of_work_factory = unit_of_work_factory
        self._search_profile = search_profile
        self._m1_query_retrieval = m1_query_retrieval
        self._query_planner = query_planner
        page_selection = (
            expand_page_context
            and m1_query_retrieval is not None
            and isinstance(m1_query_retrieval.selection_profile, RrfSelectionProfile)
        )
        self._report_scope = report_scope and page_selection
        if not 0 <= company_search <= COMPANY_SEARCH_LIMIT:
            raise ValueError(f"company search allows at most {COMPANY_SEARCH_LIMIT} candidates")
        self._company_search = company_search if page_selection else 0
        self._company_search_reader = company_search_reader
        self._passage_labels = passage_labels
        self._context_selector = ResearchContextSelector(
            focus_target=FocusPolicy((), focus_target).target,
            lane_limit=M1_LANE_CANDIDATE_LIMIT + self._company_search,
            company_priority=company_priority,
            expand_text_neighbors=expand_text_neighbors,
            expand_page_context=expand_page_context,
            table_headings=table_headings and page_selection,
            cited_images=cited_images if page_selection else None,
            tracer=tracer,
        )
        self._luna_reranker = luna_reranker
        self._tracer = tracer
        self._clock = clock
        self._identifier_factory = identifier_factory

    @property
    def query_decomposition_enabled(self) -> bool:
        return self._m1_query_retrieval is not None and self._query_planner is not None

    def luna_usage(self, context: WorkspaceContext) -> tuple[int, int] | None:
        if not self.luna_reranking_enabled or self._luna_reranker is None:
            return None
        executor = self._luna_reranker.executor
        return executor.reservation_service.reranking_usage(context, executor.clock())

    @property
    def luna_reranking_enabled(self) -> bool:
        return (
            self._luna_reranker is not None
            and self._context_selector.expand_page_context
            and self._m1_query_retrieval is not None
            and isinstance(self._m1_query_retrieval.selection_profile, RrfSelectionProfile)
        )

    def retrieve(
        self,
        context: WorkspaceContext,
        retrieval_input: ResearchRetrievalInput,
        *,
        progress: Callable[[UUID, ResearchProgressStage], None] | None = None,
        on_recorded: Callable[[UUID], None] | None = None,
    ) -> ResearchRetrievalResult:
        """Run the configured bounded retrieval mode and persist one coherent result.

        ``on_recorded`` receives the request ID once the request and any conversation turn are
        committed, so a caller can announce durable identifiers before provider calls finish.
        """

        mode = retrieval_input.effective_query_decomposition_mode
        if mode is QueryDecompositionMode.ALWAYS and not self.query_decomposition_enabled:
            raise ValueError("query decomposition is unavailable")
        if retrieval_input.rerank_with_luna and not self.luna_reranking_enabled:
            raise ValueError("Luna reranking is unavailable")
        started_at = self._aware_utc_now()
        request = ResearchRequest(
            id=self._identifier_factory(),
            workspace_id=context.workspace_id,
            question=retrieval_input.question,
            incognito=retrieval_input.incognito,
            resolved_question=(
                retrieval_input.conversation_turn.resolved_question
                if retrieval_input.conversation_turn is not None
                else None
            ),
            document_ids=retrieval_input.document_ids,
            temporal_mode=retrieval_input.temporal_mode,
            cutoff_at=retrieval_input.cutoff_at,
            created_at=started_at,
        )
        filters = build_effective_retrieval_filters(retrieval_input)
        query = build_lexical_search_query(
            query_text=request.search_question,
            filters=filters,
            lexical_config_version=self._search_profile.lexical_config_version,
            candidate_limit=self._search_profile.candidate_limit,
            lexical_strategy=retrieval_input.lexical_strategy,
        )
        if self._report_scope:
            query = query.model_copy(update={"report_question": request.search_question})
        if retrieval_input.focus_document_ids:
            query = self._pin_focus(context, query, retrieval_input.focus_document_ids)
        retrieval_run_id = self._identifier_factory()

        with trace_operation(
            self._tracer,
            "research.retrieve",
            attributes={
                "research.request.id": str(request.id),
                "retrieval.filter.document_count": len(filters.document_ids),
                "retrieval.filter.company": bool(filters.selected_companies),
                "retrieval.filter.attribution": (
                    (filters.source_attribution_kind or "any")
                    if filters.has_attribution
                    else "none"
                ),
                "retrieval.filter.published_from": filters.published_from is not None,
                "retrieval.filter.published_to": filters.published_to is not None,
                "retrieval.filter.temporal_mode": request.temporal_mode.value,
            },
        ) as span:
            if self._m1_query_retrieval is not None:
                result = self._retrieve_dual_lane(
                    context=context,
                    request=request,
                    query=query,
                    retrieval_run_id=retrieval_run_id,
                    started_at=started_at,
                    progress=progress,
                    on_recorded=on_recorded,
                    conversation_turn=retrieval_input.conversation_turn,
                    decomposition_mode=mode,
                    rerank_with_luna=retrieval_input.rerank_with_luna,
                    pointwise_cutoff=retrieval_input.pointwise_cutoff,
                    span=span,
                )
            else:
                result = self._retrieve_lexical(
                    context=context,
                    request=request,
                    query=query,
                    retrieval_run_id=retrieval_run_id,
                    started_at=started_at,
                    progress=progress,
                    on_recorded=on_recorded,
                    conversation_turn=retrieval_input.conversation_turn,
                )
            if span is not None:
                span.set_attribute(
                    "configuration.version", result.retrieval_run.selector_config_version
                )
                span.set_attribute("chunk.count", len(result.sources))
            return result

    def _pin_focus(
        self, context: WorkspaceContext, query: LexicalSearchQuery, ids: tuple[UUID, ...]
    ) -> LexicalSearchQuery:
        """Resolve the complete focus set before any provider or request write."""

        with self._unit_of_work_factory() as unit_of_work:
            pins = unit_of_work.lexical_search.eligible_focus_versions(context, query, ids)
        if tuple(pin.document_id for pin in pins) != ids:
            raise ResearchSourceIneligibleError("focus documents unavailable")
        filters = RetrievalFilters.model_validate(
            {**query.filters.model_dump(), "focus_versions": pins}
        )
        return query.model_copy(update={"filters": filters})

    def _search_lexical(
        self,
        reader: LexicalSearch,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        additional_queries: tuple[str, ...] = (),
    ) -> tuple[LexicalSearchHit, ...]:
        with trace_operation(
            self._tracer,
            "postgresql.lexical_search",
            attributes={"configuration.version": query.lexical_config_version},
        ) as span:
            hits = search_lexical_queries(reader, context, query, additional_queries)
            if span is not None:
                span.set_attribute("candidate.count", len(hits))
            return hits

    def _retrieve_lexical(
        self,
        *,
        context: WorkspaceContext,
        request: ResearchRequest,
        query: LexicalSearchQuery,
        retrieval_run_id: UUID,
        started_at: datetime,
        progress: Callable[[UUID, ResearchProgressStage], None] | None,
        on_recorded: Callable[[UUID], None] | None,
        conversation_turn: ConversationTurnAdmission | None,
    ) -> ResearchRetrievalResult:
        """Retain the credential-free lexical regression path."""

        with self._unit_of_work_factory() as unit_of_work:
            unit_of_work.research.add_request(context, request.for_storage(), conversation_turn)
            if progress is not None:
                progress(request.id, "SEARCHING_SOURCES")
            snapshot = self._read_scopes(unit_of_work, context, query)
            hits = snapshot.lexical
            if query.filters.focus_versions:
                hits = FocusPolicy(
                    query.filters.focus_versions, self._context_selector.focus_target
                ).fit(
                    hits,
                    min(query.candidate_limit, M1_CONTEXT_CHUNK_LIMIT),
                    M1_CONTEXT_CHARACTER_LIMIT,
                )
            _check_focus_versions(unit_of_work.lexical_search, context, query)
            if progress is not None:
                progress(request.id, "SELECTING_PASSAGES")
            completed_at = self._aware_utc_now()
            run = RetrievalRun(
                id=retrieval_run_id,
                workspace_id=context.workspace_id,
                research_request_id=request.id,
                query_text=request.search_question,
                normalized_query=query.normalized_query,
                filters=query.filters,
                mode=RetrievalMode.LEXICAL,
                scope_ranks=snapshot.ranks,
                lexical_config_version=query.lexical_config_version,
                selector_config_version=LEXICAL_ORDER_SELECTOR_CONFIG_VERSION,
                lexical_candidate_limit=query.candidate_limit,
                started_at=started_at,
                completed_at=completed_at,
            )
            candidates = tuple(
                RetrievalCandidate(
                    id=self._identifier_factory(),
                    workspace_id=context.workspace_id,
                    retrieval_run_id=run.id,
                    chunk_id=hit.chunk_id,
                    origin=RetrievalOrigin.LEXICAL,
                    rank=rank,
                    raw_score=hit.raw_score,
                    created_at=completed_at,
                )
                for rank, hit in enumerate(hits, start=1)
            )
            unit_of_work.retrieval.add_result(context, _stored_run(request, run), candidates)
            sources = tuple(
                _canonical_source(candidate.id, hit)
                for candidate, hit in zip(candidates, hits, strict=True)
            )

        # The lexical path has no provider call; its single transaction is now committed.
        if on_recorded is not None:
            on_recorded(request.id)
        return ResearchRetrievalResult(
            request=request,
            retrieval_run=run,
            candidates=candidates,
            sources=sources,
        )

    def _automatic_decomposition_route(
        self,
        question: str,
        query: LexicalSearchQuery,
        selection_profile: M1SelectionProfile | RrfSelectionProfile | RrfRerankingProfile,
    ) -> Literal["standard", "quarter_followup", "planner"]:
        if (
            self._context_selector.expand_page_context
            and isinstance(selection_profile, RrfSelectionProfile)
            and (
                query.filters.has_single_company_scope
                or self._context_selector.company_priority is not None
            )
            and revenue_forecast_actual_request(question, comparison_quarters(question)) is not None
        ):
            return "quarter_followup"
        if self._query_planner is not None and has_explicit_multiple_search_goals(question):
            return "planner"
        return "standard"

    def _retrieve_dual_lane(
        self,
        *,
        context: WorkspaceContext,
        request: ResearchRequest,
        query: LexicalSearchQuery,
        retrieval_run_id: UUID,
        started_at: datetime,
        progress: Callable[[UUID, ResearchProgressStage], None] | None,
        on_recorded: Callable[[UUID], None] | None,
        conversation_turn: ConversationTurnAdmission | None,
        decomposition_mode: QueryDecompositionMode,
        rerank_with_luna: bool,
        pointwise_cutoff: int | None,
        span: OperationSpan | None,
    ) -> ResearchRetrievalResult:
        """Run external query providers first, then commit canonical selection atomically."""
        dependencies = self._m1_query_retrieval
        if dependencies is None:
            raise RuntimeError("M1 query retrieval dependencies are required")

        document_version_ids = self._add_dual_lane_request(
            context, request, query, conversation_turn
        )
        if on_recorded is not None:
            on_recorded(request.id)
        additional_queries = self._plan_additional_queries(
            context,
            request,
            query,
            dependencies.selection_profile,
            decomposition_mode,
            span,
        )
        dense_query = self._embed_query(
            context, request, query, document_version_ids, dependencies, progress
        )
        lanes = self._query_scopes(
            context, request, query, additional_queries, dense_query, dependencies
        )

        provider_reranking: _ProviderReranking | None = None
        if isinstance(dependencies.selection_profile, RrfRerankingProfile):
            provider_reranking = self._prepare_provider_reranking(
                context, request, lanes, dependencies, progress
            )
        luna: _LunaPreparation | None = None
        if rerank_with_luna:
            luna = self._prepare_luna_selection(
                context, request, lanes, dependencies.selection_profile, pointwise_cutoff, progress
            )

        with self._unit_of_work_factory() as unit_of_work:
            current = self._read_lane_snapshot(unit_of_work, context, lanes)
            if provider_reranking is not None:
                selection = self._revalidate_provider_reranking(
                    request,
                    current,
                    provider_reranking,
                    dependencies.selection_profile,
                    FocusPolicy(query.filters.focus_versions, self._context_selector.focus_target),
                )
            else:
                if progress is not None and not rerank_with_luna:
                    progress(request.id, "SELECTING_PASSAGES")
                selection = self._select_canonical_context(
                    context,
                    request,
                    lanes,
                    dependencies.selection_profile,
                    unit_of_work.lexical_search,
                    current,
                    luna,
                    pointwise_cutoff,
                    span,
                )
            _check_focus_versions(unit_of_work.lexical_search, context, query)
            additions = self._company_search if lanes.companies else 0
            run = RetrievalRun(
                id=retrieval_run_id,
                workspace_id=context.workspace_id,
                research_request_id=request.id,
                query_text=request.search_question,
                normalized_query=query.normalized_query,
                filters=query.filters,
                mode=RetrievalMode.DUAL_LANE,
                scope_ranks=current.ranks,
                lexical_config_version=query.lexical_config_version,
                embedding_config_version=dense_query.embedding_config_version,
                dense_index_config_version=dense_query.dense_index_config_version,
                selector_config_version=self._selector_version(selection.selector_version, lanes),
                lexical_candidate_limit=query.candidate_limit + additions,
                dense_candidate_limit=dense_query.candidate_limit + additions,
                context_chunk_limit=selection.chunk_limit,
                context_character_limit=dependencies.selection_profile.context_character_limit,
                started_at=started_at,
                completed_at=self._aware_utc_now(),
            )
            candidates, candidate_by_lane = self._build_dual_lane_candidates(
                context=context,
                run=run,
                lexical_hits=current.lexical,
                dense_hits=current.dense,
                neighbor_hits=selection.structured_hits,
                selected_candidates=selection.candidates,
                fused_ranks=selection.fused_ranks,
                reranker_scores=selection.reranker_scores,
            )
            unit_of_work.retrieval.add_result(context, _stored_run(request, run), candidates)
            sources = tuple(
                _canonical_source(candidate_by_lane[(selected.origin, selected.rank)].id, selected)
                for selected in selection.candidates
            )

        return ResearchRetrievalResult(
            request=request,
            retrieval_run=run,
            candidates=candidates,
            sources=sources,
        )

    def _selector_version(self, version: str, lanes: _LaneQuery) -> str:
        """Record the optional steps that shaped the lanes of this run."""

        if self._report_scope:
            version = report_selector_version(version)
        return company_search_selector_version(version) if lanes.companies else version

    def _add_dual_lane_request(
        self,
        context: WorkspaceContext,
        request: ResearchRequest,
        query: LexicalSearchQuery,
        conversation_turn: ConversationTurnAdmission | None,
    ) -> tuple[UUID, ...] | None:
        """Persist the request and its turn before any provider call; pin document versions."""

        with self._unit_of_work_factory() as unit_of_work:
            unit_of_work.research.add_request(context, request.for_storage(), conversation_turn)
            if not query.filters.document_ids:
                return None
            versions = unit_of_work.dense_qualifier.current_document_version_ids(
                context, query.filters.document_ids
            )
            if any(pin.document_version_id not in versions for pin in query.filters.focus_versions):
                raise ResearchSourceIneligibleError("focus documents unavailable")
            return versions

    def _plan_additional_queries(
        self,
        context: WorkspaceContext,
        request: ResearchRequest,
        query: LexicalSearchQuery,
        selection_profile: M1SelectionProfile | RrfSelectionProfile | RrfRerankingProfile,
        decomposition_mode: QueryDecompositionMode,
        span: OperationSpan | None,
    ) -> tuple[str, ...]:
        """Route the question and return planner-generated keyword searches, if any."""

        route = "standard"
        if decomposition_mode is QueryDecompositionMode.AUTO:
            route = self._automatic_decomposition_route(
                request.search_question, query, selection_profile
            )
        elif decomposition_mode is QueryDecompositionMode.ALWAYS:
            route = "planner"
        additional_queries = (
            self._query_planner.plan(context, request.id, request.search_question)
            if route == "planner" and self._query_planner is not None
            else ()
        )
        if span is not None and decomposition_mode is not QueryDecompositionMode.OFF:
            span.set_attribute("query.decomposition.mode", decomposition_mode.value)
            span.set_attribute("query.decomposition.route", route)
            span.set_attribute("query.decomposition.count", len(additional_queries))
        return additional_queries

    def _embed_query(
        self,
        context: WorkspaceContext,
        request: ResearchRequest,
        query: LexicalSearchQuery,
        document_version_ids: tuple[UUID, ...] | None,
        dependencies: M1QueryRetrievalDependencies,
        progress: Callable[[UUID, ResearchProgressStage], None] | None,
    ) -> DenseRetrievalQuery:
        """Embed once for both scopes outside any transaction."""

        if progress is not None:
            progress(request.id, "EMBEDDING_QUESTION")
        query_embedding = AccountedQueryEmbedding(
            provider=dependencies.embedding_provider,
            executor=dependencies.provider_operation_executor,
            accounting=dependencies.embedding_accounting,
        )
        try:
            embedding_result = self._call_with_retry(
                lambda: query_embedding.embed(
                    context,
                    text=request.search_question,
                    configuration_version=dependencies.dense_profile.embedding_config_version,
                    correlation_id=request.id,
                    research_request_id=request.id,
                ),
                dependencies,
            )
        except (ProviderBudgetExceededError, ProviderUsageExceededReservationError) as error:
            raise ResearchProviderUnavailableError(request.id, retriable=False) from error
        except SearchProviderError as error:
            raise _provider_unavailable(request.id, error) from error
        dense_query = DenseRetrievalQuery(
            query_vector=embedding_result.vectors[0].values,
            filters=query.filters,
            embedding_config_version=dependencies.dense_profile.embedding_config_version,
            dense_index_config_version=dependencies.dense_profile.dense_index_config_version,
            candidate_limit=dependencies.dense_profile.candidate_limit,
            document_version_ids=document_version_ids,
        )
        if progress is not None:
            progress(request.id, "SEARCHING_SOURCES")
        return dense_query

    def _query_scopes(
        self,
        context: WorkspaceContext,
        request: ResearchRequest,
        query: LexicalSearchQuery,
        additional: tuple[str, ...],
        dense: DenseRetrievalQuery,
        dependencies: M1QueryRetrievalDependencies,
    ) -> _LaneQuery:
        archive = self._dense_lookup(context, request, query, dense, dependencies)
        focus = None
        scoped = focus_query(query)
        if scoped is not None:
            versions = tuple(pin.document_version_id for pin in scoped.filters.focus_versions)
            narrowed = dense.model_copy(
                update={"filters": scoped.filters, "document_version_ids": versions}
            )
            focus = self._dense_lookup(context, request, scoped, narrowed, dependencies)
        companies = self._company_lanes(context, request, query, dense, dependencies)
        return _LaneQuery(query, additional, archive, focus, companies)

    def _company_lanes(
        self,
        context: WorkspaceContext,
        request: ResearchRequest,
        query: LexicalSearchQuery,
        dense: DenseRetrievalQuery,
        dependencies: M1QueryRetrievalDependencies,
    ) -> tuple[_CompanyLane, ...]:
        """Search each company named in the question with the vector of the same question."""

        reader = self._company_search_reader
        if not self._company_search or reader is None or not allows_company_search(query.filters):
            return ()
        companies = reader.companies_to_search(context, request.search_question)
        if not companies:
            return ()
        scoped = company_queries(query, companies, self._company_search)
        with self._unit_of_work_factory() as unit_of_work:
            versions = [
                unit_of_work.lexical_search.eligible_versions(context, each, _COMPANY_VERSION_LIMIT)
                for each in scoped
            ]
        return tuple(
            _CompanyLane(
                each,
                self._dense_lookup(
                    context,
                    request,
                    each,
                    dense.model_copy(
                        update={
                            "filters": each.filters,
                            "document_version_ids": allowed,
                            "candidate_limit": self._company_search,
                        }
                    ),
                    dependencies,
                ),
            )
            for each, allowed in zip(scoped, versions, strict=True)
            if allowed
        )

    def _dense_lookup(
        self,
        context: WorkspaceContext,
        request: ResearchRequest,
        query: LexicalSearchQuery,
        dense_query: DenseRetrievalQuery,
        dependencies: M1QueryRetrievalDependencies,
    ) -> DenseQualificationRequest:
        try:
            with trace_operation(
                self._tracer,
                "pinecone.query",
                attributes={"configuration.version": dense_query.dense_index_config_version},
            ) as dense_span:
                provider_hits = self._call_with_retry(
                    lambda: tuple(dependencies.dense_retriever.retrieve(context, dense_query)),
                    dependencies,
                )
                if dense_span is not None:
                    dense_span.set_attribute("candidate.count", len(provider_hits))
        except SearchProviderError as error:
            raise _provider_unavailable(request.id, error) from error
        return DenseQualificationRequest(
            provider_hits=provider_hits,
            filters=query.filters,
            lexical_config_version=query.lexical_config_version,
            embedding_config_version=dense_query.embedding_config_version,
            dense_index_config_version=dense_query.dense_index_config_version,
        )

    def _read_lane_snapshot(
        self,
        unit_of_work: ResearchRetrievalUnitOfWork,
        context: WorkspaceContext,
        lanes: _LaneQuery,
    ) -> _LaneSnapshot:
        """Read both canonical lanes through the caller's scoped transaction."""

        return self._read_scopes(unit_of_work, context, lanes.query, lanes)

    def _read_scopes(
        self,
        uow: ResearchRetrievalUnitOfWork,
        context: WorkspaceContext,
        query: LexicalSearchQuery,
        lanes: _LaneQuery | None = None,
    ) -> _LaneSnapshot:
        """Read both scopes afresh, including when revalidating a detached rerank."""
        additional = lanes.additional_queries if lanes else ()
        lexical = self._search_lexical(uow.lexical_search, context, query, additional)
        dense = (
            tuple(uow.dense_qualifier.qualify(context, lanes.qualification_request))
            if lanes
            else ()
        )
        pins = query.filters.focus_versions
        if not pins:
            companies = lanes.companies if lanes else ()
            return _LaneSnapshot(
                merge_company_hits(
                    lexical,
                    [
                        self._search_lexical(uow.lexical_search, context, each.query, additional)
                        for each in companies
                    ],
                    self._company_search,
                ),
                merge_company_hits(
                    dense,
                    [tuple(uow.dense_qualifier.qualify(context, each.dense)) for each in companies],
                    self._company_search,
                ),
            )
        scoped = focus_query(query)
        focused_lexical, focused_dense = lexical, dense
        if scoped is not None:
            focused_lexical = self._search_lexical(uow.lexical_search, context, scoped, additional)
            if lanes is not None:
                if lanes.focus_request is None:
                    raise RuntimeError("missing focused dense lookup")
                focused_dense = tuple(uow.dense_qualifier.qualify(context, lanes.focus_request))
        ranks = ScopeRanks(
            archive_lexical=tuple(hit.chunk_id for hit in lexical),
            focus_lexical=tuple(hit.chunk_id for hit in focused_lexical),
            archive_dense=tuple(hit.chunk_id for hit in dense),
            focus_dense=tuple(hit.chunk_id for hit in focused_dense),
        )
        dense_limit = (
            self._m1_query_retrieval.dense_profile.candidate_limit
            if self._m1_query_retrieval
            else 0
        )
        return _LaneSnapshot(
            merge_hits(lexical, focused_lexical, pins, query.candidate_limit),
            merge_hits(dense, focused_dense, pins, dense_limit),
            ranks,
        )

    def _prepare_provider_reranking(
        self,
        context: WorkspaceContext,
        request: ResearchRequest,
        lanes: _LaneQuery,
        dependencies: M1QueryRetrievalDependencies,
        progress: Callable[[UUID, ResearchProgressStage], None] | None,
    ) -> _ProviderReranking:
        """Fuse a detached canonical snapshot and rerank it outside any transaction."""

        profile = dependencies.selection_profile
        if not isinstance(profile, RrfRerankingProfile):
            raise RuntimeError("provider reranking requires an RRF reranking profile")
        with self._unit_of_work_factory() as unit_of_work:
            snapshot = self._read_lane_snapshot(unit_of_work, context, lanes)
        if progress is not None:
            progress(request.id, "SELECTING_PASSAGES")
        try:
            with trace_operation(self._tracer, "search.rrf") as fusion_span:
                prepared = prepare_rrf_reranking(
                    normalized_query=lanes.query.normalized_query,
                    lexical_hits=snapshot.lexical,
                    dense_hits=snapshot.dense,
                    profile=profile,
                )
                if fusion_span is not None:
                    fusion_span.set_attribute("candidate.count", len(prepared.fused_candidates))
        except SearchProviderContractError as error:
            raise ResearchProviderUnavailableError(request.id, retriable=False) from error
        if dependencies.reranking is None:
            raise RuntimeError("accounted reranking service is required")
        # The detached snapshot and provider operation never retain this read transaction.
        return _ProviderReranking(
            dependencies.reranking.select(context, request.id, prepared), snapshot
        )

    def _prepare_luna_selection(
        self,
        context: WorkspaceContext,
        request: ResearchRequest,
        lanes: _LaneQuery,
        selection_profile: M1SelectionProfile | RrfSelectionProfile | RrfRerankingProfile,
        pointwise_cutoff: int | None,
        progress: Callable[[UUID, ResearchProgressStage], None] | None,
    ) -> _LunaPreparation:
        """Rank a baseline-plus-fusion pool with Luna outside any transaction."""

        luna_reranker = self._luna_reranker
        if not isinstance(selection_profile, RrfSelectionProfile) or luna_reranker is None:
            raise RuntimeError("Luna reranking requires an RRF selection profile and reranker")
        if progress is not None:
            progress(request.id, "SELECTING_PASSAGES")
        with self._unit_of_work_factory() as unit_of_work:
            snapshot = self._read_lane_snapshot(unit_of_work, context, lanes)
            baseline = self._context_selector.select(
                context,
                lanes.query,
                lanes.qualification_request,
                request.search_question,
                selection_profile,
                unit_of_work.lexical_search,
                snapshot.lexical,
                snapshot.dense,
            )
        pointwise = pointwise_cutoff is not None
        pool = {item.chunk_id: item for item in baseline.candidates}
        fused = self._context_selector.fuse(
            lexical_hits=snapshot.lexical, dense_hits=snapshot.dense
        )
        policy = FocusPolicy(
            lanes.query.filters.focus_versions, self._context_selector.focus_target
        )
        for candidate in fused if pointwise or policy.pins else fused[:20]:
            hit = candidate.hit
            origin = candidate.contributions[0]
            if hit.chunk_id not in pool and (
                pointwise or policy.pins or len(pool) < LUNA_RERANK_POOL_LIMIT
            ):
                pool[hit.chunk_id] = SelectedRetrievalCandidate(
                    **hit.model_dump(), origin=origin.origin, rank=origin.rank, selection_rank=1
                )
        if policy.pins and not pointwise:
            # Baseline entries precede additions, protecting them during scope allocation.
            pool = {
                hit.chunk_id: hit
                for hit in policy.fit(tuple(pool.values()), LUNA_RERANK_POOL_LIMIT)
            }
        # Keep the experiment's original RRF input order. Structured additions have no rank there.
        # They follow the ranks of two ordinary lanes, so a cut after a company search keeps them.
        after_lanes = 2 * M1_LANE_CANDIDATE_LIMIT + 0.5
        ranked_pool = tuple(
            sorted(
                pool.values(),
                key=lambda item: baseline.fused_ranks.get(item.chunk_id, after_lanes),
            )
        )
        if pointwise_cutoff is not None:
            labels = None
            if self._passage_labels:
                with self._unit_of_work_factory() as unit_of_work:
                    labels = unit_of_work.lexical_search.passage_labels(
                        context, lanes.query, tuple(item.chunk_id for item in ranked_pool)
                    )
            selection = luna_reranker.pointwise(
                context,
                request.id,
                request.search_question,
                ranked_pool,
                minimum_score=pointwise_cutoff,
                focus=policy if policy.pins else None,
                chunk_limit=baseline.chunk_limit,
                character_limit=selection_profile.context_character_limit,
                company_search=bool(lanes.companies),
                labels=labels,
            )
        else:
            selection = luna_reranker.select(
                context,
                request.id,
                request.search_question,
                ranked_pool,
                protected_chunk_ids=frozenset(item.chunk_id for item in baseline.candidates),
                focus=policy if policy.pins else None,
                chunk_limit=baseline.chunk_limit,
                character_limit=selection_profile.context_character_limit,
            )
        if selection is None and progress is not None:
            progress(request.id, "LUNA_FALLBACK")
        return _LunaPreparation(selection, baseline, snapshot)

    @staticmethod
    def _revalidate_provider_reranking(
        request: ResearchRequest,
        current: _LaneSnapshot,
        provider_reranking: _ProviderReranking,
        selection_profile: M1SelectionProfile | RrfSelectionProfile | RrfRerankingProfile,
        policy: FocusPolicy,
    ) -> _DualLaneSelection:
        """Accept a provider ranking only if both canonical lanes are unchanged."""

        # Reject any changed lane membership, order, provenance, text, or score.
        # Do not rerank again, substitute new sources, or reuse stale evidence.
        if current != provider_reranking.snapshot:
            changed_sources_error = SearchProviderContractError(
                "canonical retrieval changed during reranking"
            )
            raise ResearchProviderUnavailableError(
                request.id, retriable=False
            ) from changed_sources_error
        reranked = provider_reranking.result
        ranked = tuple(item.candidate for item in reranked.candidates)
        if policy.pins and reranked.response is not None:
            # The validated provider response scores the complete deduplicated fusion.
            by_id = {item.hit.chunk_id: item for item in reranked.prepared.fused_candidates}
            ranked = tuple(
                by_id[score.retrieval_candidate_id] for score in reranked.response.results
            )
            kept = {
                hit.chunk_id
                for hit in policy.fit(
                    tuple(item.hit for item in ranked),
                    selection_profile.context_chunk_limit,
                    selection_profile.context_character_limit,
                )
            }
            ranked = tuple(item for item in ranked if item.hit.chunk_id in kept)
        return _DualLaneSelection(
            candidates=tuple(
                SelectedRetrievalCandidate(
                    **item.hit.model_dump(),
                    origin=item.contributions[0].origin,
                    rank=item.contributions[0].rank,
                    selection_rank=rank,
                )
                for rank, item in enumerate(ranked, 1)
            ),
            fused_ranks={
                item.hit.chunk_id: item.fused_rank for item in reranked.prepared.fused_candidates
            },
            selector_version=selection_profile.selector_config_version,
            chunk_limit=selection_profile.context_chunk_limit,
            reranker_scores=(
                {item.retrieval_candidate_id: item.score for item in reranked.response.results}
                if reranked.response is not None
                else {}
            ),
            structured_hits=(),
        )

    def _select_canonical_context(
        self,
        context: WorkspaceContext,
        request: ResearchRequest,
        lanes: _LaneQuery,
        selection_profile: M1SelectionProfile | RrfSelectionProfile | RrfRerankingProfile,
        reader: LexicalSearch,
        current: _LaneSnapshot,
        luna: _LunaPreparation | None,
        pointwise_cutoff: int | None,
        span: OperationSpan | None,
    ) -> _DualLaneSelection:
        """Select context in the commit transaction and apply a still-valid Luna ranking."""

        if isinstance(selection_profile, RrfRerankingProfile):
            raise RuntimeError("reranking selection was not prepared")
        selection = self._context_selector.select(
            context,
            lanes.query,
            lanes.qualification_request,
            request.search_question,
            selection_profile,
            reader,
            current.lexical,
            current.dense,
            span=span,
        )
        selected_candidates, fused_ranks, selector_version, chunk_limit = selection
        if luna is not None and luna.selection is not None:
            if selection != luna.baseline or current != luna.snapshot:
                raise ResearchProviderUnavailableError(request.id, retriable=False)
            selected_candidates = luna.selection
            selector_version = (
                LUNA_POINTWISE_SELECTORS[pointwise_cutoff]
                if pointwise_cutoff is not None
                else LUNA_RERANK_SELECTOR_VERSION
            )
            if pointwise_cutoff is not None and self._passage_labels:
                selector_version = labeled_selector_version(selector_version)
        table_parts: frozenset[UUID] = frozenset()
        if self._context_selector.table_headings:
            ranked = selected_candidates
            selected_candidates = self._context_selector.add_table_headings(
                context,
                lanes.query,
                lanes.qualification_request,
                reader,
                selected_candidates,
                chunk_limit=chunk_limit,
                character_limit=selection_profile.context_character_limit,
            )
            table_parts = added_headings(ranked, selected_candidates)
            selector_version = table_heading_selector_version(selector_version)
        if self._context_selector.cited_images is not None:
            selected_candidates = self._context_selector.add_image_evidence(
                context,
                lanes.query,
                lanes.qualification_request,
                request.search_question,
                reader,
                selected_candidates,
                chunk_limit=chunk_limit,
                character_limit=selection_profile.context_character_limit,
                keep=table_parts,
            )
            selector_version = image_evidence_selector_version(selector_version)
        selected_candidates, structured_hits = self._number_structured(selected_candidates)
        return _DualLaneSelection(
            candidates=selected_candidates,
            fused_ranks=fused_ranks,
            selector_version=selector_version,
            chunk_limit=chunk_limit,
            reranker_scores={},
            structured_hits=structured_hits,
        )

    @staticmethod
    def _number_structured(
        selected: tuple[SelectedRetrievalCandidate, ...],
    ) -> tuple[tuple[SelectedRetrievalCandidate, ...], tuple[LexicalSearchHit, ...]]:
        numbered: list[SelectedRetrievalCandidate] = []
        hits: list[LexicalSearchHit] = []
        for item in selected:
            if item.origin is RetrievalOrigin.STRUCTURED:
                hits.append(
                    LexicalSearchHit.model_validate(
                        item.model_dump(exclude={"origin", "rank", "selection_rank"})
                    )
                )
                item = item.model_copy(update={"rank": len(hits)})
            numbered.append(item)
        return tuple(numbered), tuple(hits)

    def _build_dual_lane_candidates(
        self,
        *,
        context: WorkspaceContext,
        run: RetrievalRun,
        lexical_hits: tuple[LexicalSearchHit, ...],
        dense_hits: tuple[QualifiedDenseHit, ...],
        selected_candidates: tuple[SelectedRetrievalCandidate, ...],
        fused_ranks: dict[UUID, int],
        neighbor_hits: tuple[LexicalSearchHit, ...] = (),
        reranker_scores: dict[UUID, float] | None = None,
    ) -> tuple[
        tuple[RetrievalCandidate, ...],
        dict[tuple[RetrievalOrigin, int], RetrievalCandidate],
    ]:
        """Create all persisted lane candidates and attach final ranks only to selections."""

        selection_rank_by_lane = {
            (candidate.origin, candidate.rank): candidate.selection_rank
            for candidate in selected_candidates
        }
        candidates: list[RetrievalCandidate] = []
        candidate_by_lane: dict[tuple[RetrievalOrigin, int], RetrievalCandidate] = {}
        lanes: tuple[tuple[RetrievalOrigin, tuple[CanonicalRetrievalHit, ...]], ...] = (
            (RetrievalOrigin.LEXICAL, lexical_hits),
            (RetrievalOrigin.DENSE, dense_hits),
            (RetrievalOrigin.STRUCTURED, neighbor_hits),
        )
        for origin, hits in lanes:
            for rank, hit in enumerate(hits, start=1):
                candidate = RetrievalCandidate(
                    id=self._identifier_factory(),
                    workspace_id=context.workspace_id,
                    retrieval_run_id=run.id,
                    chunk_id=hit.chunk_id,
                    origin=origin,
                    rank=rank,
                    raw_score=hit.raw_score,
                    selection_rank=selection_rank_by_lane.get((origin, rank)),
                    fused_rank=(
                        None
                        if origin is RetrievalOrigin.STRUCTURED
                        else fused_ranks.get(hit.chunk_id)
                    ),
                    reranker_score=(reranker_scores or {}).get(hit.chunk_id),
                    created_at=run.completed_at,
                )
                candidates.append(candidate)
                candidate_by_lane[(origin, rank)] = candidate
        return tuple(candidates), candidate_by_lane

    @staticmethod
    def _call_with_retry[ResultT](
        operation: Callable[[], ResultT],
        dependencies: M1QueryRetrievalDependencies,
    ) -> ResultT:
        """Retry only classified transient provider failures under the frozen M1 policy."""

        for attempt in range(M1_PROVIDER_MAX_ATTEMPTS):
            try:
                return operation()
            except SearchProviderTransientError:
                if attempt + 1 == M1_PROVIDER_MAX_ATTEMPTS:
                    raise
                dependencies.sleeper(dependencies.retry_delay_seconds)
        raise RuntimeError("query provider retry loop terminated without a result")

    def _aware_utc_now(self) -> datetime:
        """Require an aware clock and normalize its instant before any write."""

        current_time = self._clock()
        if current_time.tzinfo is None or current_time.utcoffset() is None:
            raise RuntimeError("research clock must return a timezone-aware datetime")
        return current_time.astimezone(UTC)
