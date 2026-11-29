"""Read recorded research ranks and score only eligible canonical passages."""

from uuid import UUID

from sqlalchemy import select

from investment_research.bootstrap import ApiContainer
from investment_research.infrastructure.search.postgresql import PostgresLexicalSearch
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.persistence import ChunkRow
from investment_research.modules.search.contracts import LexicalSearchQuery
from investment_research.modules.search.domain import RetrievalOrigin
from investment_research.modules.search.persistence import (
    RetrievalRunRow,
    SqlAlchemyRetrievalRepository,
)
from scripts.portfolio_live_runtime import LiveEvaluationError
from scripts.portfolio_snapshots import (
    CandidateRanks,
    CandidateStage,
    RecordedCandidate,
    RecordedPassage,
    RecordedSource,
    passage_matches_target,
)
from scripts.score_portfolio_retrieval import Case

_LANES: dict[RetrievalOrigin, CandidateStage] = {
    RetrievalOrigin.LEXICAL: "lexical",
    RetrievalOrigin.DENSE: "dense",
    RetrievalOrigin.STRUCTURED: "structured",
}


def read_ranked_candidates(
    container: ApiContainer,
    context: WorkspaceContext,
    request_id: UUID,
    sources: tuple[RecordedSource, ...],
) -> tuple[RecordedCandidate, ...] | None:
    """Read the bounded result of this request without another search or provider call."""
    with container.session_factory() as session:
        run_row = session.scalars(
            select(RetrievalRunRow).where(
                RetrievalRunRow.workspace_id == context.workspace_id,
                RetrievalRunRow.research_request_id == request_id,
            )
        ).one_or_none()
        if run_row is None:
            return None
        run = run_row.to_domain()
        candidates = SqlAlchemyRetrievalRepository(session).list_candidates(context, run.id)
        query = LexicalSearchQuery(
            normalized_query=run.normalized_query,
            filters=run.filters,
            lexical_config_version=run.lexical_config_version,
            candidate_limit=run.lexical_candidate_limit,
        )
        ids = {candidate.chunk_id for candidate in candidates}
        canonical = session.execute(
            PostgresLexicalSearch._eligible_chunks(context, query).where(ChunkRow.id.in_(ids))
        ).tuples()
        by_version = {source.document_version_id: source for source in sources}
        passages = {}
        for chunk_id, document_id, version_id, _, _, page, body in canonical:
            source = by_version.get(version_id)
            if source is None or source.document_id != document_id:
                raise LiveEvaluationError("candidate is outside the frozen current corpus")
            passages[chunk_id] = RecordedPassage(
                chunk_id=chunk_id, source=source.alias, page=page, text=body
            )
    if passages.keys() != ids:
        raise LiveEvaluationError("candidate eligibility changed before evaluation scoring")

    by_chunk: dict[UUID, dict[CandidateStage, int]] = {}
    for candidate in candidates:
        ranks = by_chunk.setdefault(candidate.chunk_id, {})
        ranks[_LANES[candidate.origin]] = candidate.rank
        if candidate.fused_rank is not None:
            ranks["rrf"] = candidate.fused_rank
        if candidate.selection_rank is not None:
            ranks["before_preflight"] = candidate.selection_rank
    return tuple(
        RecordedCandidate(passage=passages[chunk_id], ranks=ranks)
        for chunk_id, ranks in by_chunk.items()
    )


def score_ranked_candidates(
    case: Case, candidates: tuple[RecordedCandidate, ...]
) -> CandidateRanks:
    ranks: CandidateRanks = {}
    for target in case.context_targets:
        matches: dict[CandidateStage, set[int]] = {}
        for candidate in candidates:
            if passage_matches_target(candidate.passage, target):
                for stage, rank in candidate.ranks.items():
                    matches.setdefault(stage, set()).add(rank)
        ranks[target.id] = {stage: tuple(sorted(values)) for stage, values in matches.items()}
    return ranks


def candidate_evidence_ranks(
    container: ApiContainer,
    context: WorkspaceContext,
    request_id: UUID,
    case: Case,
    sources: tuple[RecordedSource, ...],
) -> CandidateRanks | None:
    candidates = read_ranked_candidates(container, context, request_id, sources)
    return None if candidates is None else score_ranked_candidates(case, candidates)
