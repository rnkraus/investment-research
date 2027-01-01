"""No provider calls. Synchronize workers explicitly instead of assuming timings."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import replace
from threading import Barrier, Event
from unittest.mock import Mock

import pytest

from investment_research.modules.operations.application import (
    ProviderBudgetExceededError,
    ProviderOperationUnavailableError,
)
from investment_research.modules.research import luna_reranking
from investment_research.modules.research.luna_reranking import (
    POINTWISE_CONCURRENCY,
    LunaRerankingUnavailableError,
    PointwiseGrades,
)
from tests.unit.test_dual_lane_research_retrieval import (
    REQUEST_ID,
    make_context,
    make_provider_operation_executor,
)
from tests.unit.test_passage_labels import candidate, grades, reranker


@pytest.mark.parametrize("labeled", [True, False])
def test_parallel_results_follow_input_order_and_keep_trace_context(labeled: bool) -> None:
    trace = ContextVar[str]("test_trace")
    together = Barrier(6, timeout=5)
    last_ready = Event()
    executor = make_provider_operation_executor()

    def grade(payload: str, count: int) -> PointwiseGrades:
        assert trace.get() == "request"
        trace.set("child")
        # IDs restart at zero in every group. The synthetic pages are unique.
        first = json.loads(payload)["passages"][0]["page"] - 1
        together.wait()
        if first == 100:
            last_ready.set()
        else:
            assert last_ready.wait(5)
        # A tie between groups must still favor the earlier passage.
        score = {0: 2, 20: 1, 40: 3, 60: 2, 80: 0, 100: 2}[first]
        return PointwiseGrades((score,) + (0,) * (count - 1), grades(payload, count).usage)

    provider = Mock(side_effect=grade)
    other = Mock()
    service = (
        reranker(other, provider, executor) if labeled else reranker(provider, other, executor)
    )
    with ThreadPoolExecutor(max_workers=POINTWISE_CONCURRENCY) as pool, trace.set("request"):
        result = replace(service, pointwise_pool=pool).pointwise(
            make_context(),
            REQUEST_ID,
            "What was revenue?",
            tuple(candidate(i) for i in range(1, 102)),
            minimum_score=2,
            chunk_limit=8,
            character_limit=24_000,
            company_search=True,
            labels={} if labeled else None,
        )
        assert trace.get() == "request"
    assert result is not None
    assert [item.rank for item in result] == [41, 1, 61, 101]
    assert [item.selection_rank for item in result] == [1, 2, 3, 4]
    other.assert_not_called()
    assert executor.execute.call_count == provider.call_count == 6
    for call in executor.execute.call_args_list:
        attempt = call.args[1]
        assert attempt.research_request_id == attempt.correlation_id == REQUEST_ID
        assert attempt.configuration_version.endswith("-parallel6")
        assert ("labels" in attempt.configuration_version) is labeled


@pytest.mark.parametrize("failure", ["invalid", "budget", "unavailable", "unexpected", "mixed"])
@pytest.mark.parametrize("concurrency", [3, POINTWISE_CONCURRENCY])
def test_failed_wave_never_uses_partial_grades_or_starts_next_wave(
    concurrency: int, failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # With three, a second wave remains. The setting of the application needs only one.
    monkeypatch.setattr(luna_reranking, "POINTWISE_CONCURRENCY", concurrency)
    together = Barrier(concurrency, timeout=5)
    failed = Event()
    finished = [Event() for _ in range(concurrency - 1)]

    def grade(payload: str, count: int) -> PointwiseGrades:
        first = json.loads(payload)["passages"][0]["page"] - 1
        assert first < 20 * concurrency
        together.wait()
        if first == 20 * (concurrency - 1):
            failed.set()
            if failure == "budget":
                raise ProviderBudgetExceededError
            if failure == "unavailable":
                raise LunaRerankingUnavailableError
            if failure == "unexpected":
                raise ValueError("unexpected failure")
            return grades(payload, count - 1)
        assert failed.wait(5)
        finished[first // 20].set()
        if failure == "mixed":
            if first == 0:
                raise ProviderBudgetExceededError
            raise ProviderOperationUnavailableError
        return grades(payload, count)

    executor = make_provider_operation_executor()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        service = replace(reranker(Mock(side_effect=grade), Mock(), executor), pointwise_pool=pool)
        args = (make_context(), REQUEST_ID, "Revenue?", tuple(candidate(i) for i in range(1, 121)))
        if failure == "mixed":
            with pytest.raises(ProviderOperationUnavailableError):
                service.pointwise(*args, chunk_limit=8, character_limit=24_000, company_search=True)
        elif failure == "unexpected":
            with pytest.raises(ValueError, match="unexpected failure"):
                service.pointwise(*args, chunk_limit=8, character_limit=24_000, company_search=True)
        else:
            assert (
                service.pointwise(*args, chunk_limit=8, character_limit=24_000, company_search=True)
                is None
            )
        assert all(event.is_set() for event in finished)
        assert executor.execute.call_count == concurrency
