"""Budget and validate optional Luna reranking of canonical passages."""

import json
from collections.abc import Callable, Mapping
from concurrent.futures import FIRST_EXCEPTION, CancelledError, Future, ThreadPoolExecutor, wait
from contextvars import copy_context
from dataclasses import dataclass
from itertools import batched
from uuid import UUID

from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import (
    ExecuteProviderOperationService,
    ProviderBudgetExceededError,
    ProviderCostPolicy,
    ProviderOperationAttempt,
    ProviderRequestQuotaUnavailableError,
    ProviderUsageExceededReservationError,
)
from investment_research.modules.operations.domain import (
    ProviderOperationErrorCode,
    ProviderOperationKind,
    ProviderUsage,
)
from investment_research.modules.research.focus_selection import FocusPolicy
from investment_research.modules.search.contracts import PassageLabel, SelectedRetrievalCandidate

LUNA_RERANK_CONFIG_VERSION = "openai-gpt-6-luna-listwise-v3"
LUNA_RERANK_POOL_LIMIT = 24
LUNA_RERANK_MAX_OUTPUT_TOKENS = 512
LUNA_RERANK_MAX_INPUT_BYTES = 52_000


class LunaRerankingUnavailableError(RuntimeError):
    """A fixed failure when an optional ranking cannot be used."""


_FALLBACK_ERRORS = (
    LunaRerankingUnavailableError,
    ProviderBudgetExceededError,
    ProviderRequestQuotaUnavailableError,
    ProviderUsageExceededReservationError,
)


@dataclass(frozen=True, slots=True)
class ListwiseRanking:
    ids: tuple[int, ...]
    usage: ProviderUsage


def _fit_reranking_input(
    question: str,
    candidates: tuple[SelectedRetrievalCandidate, ...],
    protected_chunk_ids: frozenset[UUID],
) -> tuple[tuple[SelectedRetrievalCandidate, ...], str, int] | None:
    """Keep the original context and trim only the lowest ranked additions."""
    retained = list(candidates)
    removable = (
        candidate
        for candidate in reversed(candidates)
        if candidate.chunk_id not in protected_chunk_ids
    )
    while len(retained) > 1:
        payload = json.dumps(
            {
                "question": question,
                "passages": [
                    {"id": index, "text": candidate.text}
                    for index, candidate in enumerate(retained, 1)
                ],
            },
            ensure_ascii=False,
        )
        size = len(payload.encode("utf-8"))
        if size <= LUNA_RERANK_MAX_INPUT_BYTES:
            return tuple(retained), payload, size
        weakest = next(removable, None)
        if weakest is None:
            break
        retained.remove(weakest)
    return None


POINTWISE_CONFIG = "openai-gpt-6-luna-pointwise-v1"
LABELED_POINTWISE_CONFIG = "openai-gpt-6-luna-pointwise-labels-v1"
LABEL_CHARACTERS = 300
MAX_GROUPS = 4
GROUP_SIZE = 20
# A company search yields more candidates. Its lowest ranks may go without a grade.
COMPANY_SEARCH_GROUPS = 6
# All groups of one question can run at the same time.
POINTWISE_CONCURRENCY = 6


@dataclass(frozen=True, slots=True)
class PointwiseGrades:
    scores: tuple[int, ...]
    usage: ProviderUsage


def _pointwise_scores(
    groups: list[tuple[str, int]],
    score: Callable[[str, int], PointwiseGrades],
    pool: ThreadPoolExecutor | None,
) -> list[int]:
    """Keep replay observers serial. In the API, finish accounting before returning."""
    if pool is None:
        return [v for payload, count in groups for v in score(payload, count).scores]

    scores: list[int] = []
    for batch in batched(groups, POINTWISE_CONCURRENCY, strict=False):
        futures: list[Future[PointwiseGrades]] = []
        try:
            for payload, count in batch:
                # Each task needs a separate context for the parent request trace.
                futures.append(pool.submit(copy_context().run, score, payload, count))
            wait(futures, return_when=FIRST_EXCEPTION)
        finally:
            # Pending work has no reservation. Started calls must settle even on fallback.
            wait([task for task in futures if not task.cancel()])
        # A recoverable failure must not mask a concurrent accounting error.
        failed = False
        for task in futures:
            try:
                scores.extend(task.result().scores)
            except (CancelledError, *_FALLBACK_ERRORS):
                failed = True
        if failed:
            return []
    return scores


def _label(
    candidate: SelectedRetrievalCandidate, labels: Mapping[UUID, PassageLabel] | None
) -> dict[str, str]:
    label = labels.get(candidate.chunk_id) if labels else None
    if label is None:
        return {}
    named = {"report": label.report[:LABEL_CHARACTERS]}
    return named | ({"earlier_heading": label.heading} if label.heading else {})


def _groups(
    question: str,
    candidates: tuple[SelectedRetrievalCandidate, ...],
    *,
    limit: int = MAX_GROUPS,
    drop_rest: bool = False,
    labels: Mapping[UUID, PassageLabel] | None = None,
) -> list[tuple[str, int]]:
    """Plan all calls before spending. Omit the lowest candidates only if the caller allows it."""
    groups: list[tuple[str, int]] = []
    start = 0
    while start < len(candidates):
        if len(groups) == limit:
            return groups if drop_rest else []
        for end in range(min(start + GROUP_SIZE, len(candidates)), start, -1):
            payload = json.dumps(
                {
                    "question": question,
                    "passages": [
                        {"id": i, "page": c.page_number, **_label(c, labels), "text": c.text}
                        for i, c in enumerate(candidates[start:end])
                    ],
                },
                ensure_ascii=False,
            )
            if len(payload.encode()) <= LUNA_RERANK_MAX_INPUT_BYTES:
                groups.append((payload, end - start))
                start = end
                break
        else:
            return []
    return groups


@dataclass(frozen=True, slots=True)
class AccountedLunaReranker:
    provider: Callable[[str, int, int], ListwiseRanking]
    executor: ExecuteProviderOperationService
    model: str
    cost_policy: ProviderCostPolicy
    grade_provider: Callable[[str, int], PointwiseGrades] | None = None
    labeled_grade_provider: Callable[[str, int], PointwiseGrades] | None = None
    pointwise_pool: ThreadPoolExecutor | None = None

    def select(
        self,
        context: WorkspaceContext,
        request_id: UUID,
        question: str,
        candidates: tuple[SelectedRetrievalCandidate, ...],
        *,
        protected_chunk_ids: frozenset[UUID],
        chunk_limit: int,
        character_limit: int,
        focus: FocusPolicy | None = None,
    ) -> tuple[SelectedRetrievalCandidate, ...] | None:
        """Return a bounded selection, or retain the app's original context on failure."""
        if not 1 < len(candidates) <= LUNA_RERANK_POOL_LIMIT:
            return None
        fitted = _fit_reranking_input(question, candidates, protected_chunk_ids)
        if fitted is None:
            return None
        candidates, payload, size = fitted
        count = len(candidates)
        selection_size = min(count, chunk_limit)

        def rank() -> ListwiseRanking:
            result = self.provider(payload, count, selection_size)
            if (
                len(result.ids) != selection_size
                or len(set(result.ids)) != selection_size
                or any(not 1 <= rank <= count for rank in result.ids)
            ):
                raise LunaRerankingUnavailableError("invalid passage IDs")
            if (
                focus is None
                and sum(len(candidates[rank - 1].text) for rank in result.ids) > character_limit
            ):
                raise LunaRerankingUnavailableError("selection exceeds the context limit")
            return result

        try:
            result = self.executor.execute(
                context,
                ProviderOperationAttempt(
                    correlation_id=request_id,
                    research_request_id=request_id,
                    processing_run_id=None,
                    operation=ProviderOperationKind.RERANKING,
                    provider="openai",
                    model=self.model,
                    configuration_version=LUNA_RERANK_CONFIG_VERSION,
                    maximum_usage=ProviderUsage(
                        input_units=size + 4_096, output_units=LUNA_RERANK_MAX_OUTPUT_TOKENS
                    ),
                    cost_policy=self.cost_policy,
                ),
                rank,
                lambda ranking: ranking.usage,
                lambda _: ProviderOperationErrorCode.UNAVAILABLE,
            )
        except _FALLBACK_ERRORS:
            return None
        if focus is not None:
            accepted = tuple(candidates[rank - 1] for rank in result.ids)
            return focus.select(accepted, chunk_limit, character_limit) or None
        return tuple(
            candidates[rank - 1].model_copy(update={"selection_rank": position})
            for position, rank in enumerate(result.ids, 1)
        )

    def pointwise(
        self,
        context: WorkspaceContext,
        request_id: UUID,
        question: str,
        candidates: tuple[SelectedRetrievalCandidate, ...],
        *,
        chunk_limit: int,
        character_limit: int,
        focus: FocusPolicy | None = None,
        minimum_score: int = 0,
        company_search: bool = False,
        labels: Mapping[UUID, PassageLabel] | None = None,
    ) -> tuple[SelectedRetrievalCandidate, ...] | None:
        """Return None on fallback and an empty tuple when no graded passage qualifies.

        Direct historical evaluations use the unfiltered default. Research requests
        always pass their resolved cutoff explicitly.
        """
        if type(minimum_score) is not int or not 0 <= minimum_score <= 3:
            raise ValueError("invalid pointwise minimum score")
        provider = self.grade_provider if labels is None else self.labeled_grade_provider
        if provider is None or len(candidates) < 2:
            return None
        groups = _groups(
            question,
            candidates,
            limit=COMPANY_SEARCH_GROUPS if company_search else MAX_GROUPS,
            drop_rest=company_search,
            labels=labels,
        )
        version = POINTWISE_CONFIG if labels is None else LABELED_POINTWISE_CONFIG
        if self.pointwise_pool is not None:
            version += f"-parallel{POINTWISE_CONCURRENCY}"

        def score(payload: str, count: int) -> PointwiseGrades:
            def grade() -> PointwiseGrades:
                result = provider(payload, count)
                if len(result.scores) != count or any(
                    type(v) is not int or not 0 <= v <= 3 for v in result.scores
                ):
                    raise LunaRerankingUnavailableError("invalid pointwise grades")
                return result

            return self.executor.execute(
                context,
                ProviderOperationAttempt(
                    correlation_id=request_id,
                    research_request_id=request_id,
                    processing_run_id=None,
                    operation=ProviderOperationKind.RERANKING,
                    provider="openai",
                    model=self.model,
                    configuration_version=version,
                    maximum_usage=ProviderUsage(
                        input_units=len(payload.encode()) + 4096, output_units=512
                    ),
                    cost_policy=self.cost_policy,
                ),
                grade,
                lambda item: item.usage,
                lambda _: ProviderOperationErrorCode.UNAVAILABLE,
            )

        try:
            scores = _pointwise_scores(groups, score, self.pointwise_pool)
        except _FALLBACK_ERRORS:
            return None
        if not scores:
            return None
        eligible = (i for i, score in enumerate(scores) if score >= minimum_score)
        order = sorted(eligible, key=lambda i: -scores[i])
        if focus is not None:
            return focus.select(tuple(candidates[i] for i in order), chunk_limit, character_limit)
        selected: list[SelectedRetrievalCandidate] = []
        for index in order:
            candidate = candidates[index]
            if len(candidate.text) > character_limit:
                continue
            character_limit -= len(candidate.text)
            selected.append(candidate.model_copy(update={"selection_rank": len(selected) + 1}))
            if len(selected) == chunk_limit:
                break
        return tuple(selected)
