"""Only attribute time from the correct request and never count parallel work twice."""

from datetime import timedelta
from unittest.mock import Mock
from uuid import uuid4

from investment_research.modules.operations.application import ReadResearchUsageService
from investment_research.modules.operations.domain import (
    ProviderOperation,
    ProviderOperationState,
)
from investment_research.modules.operations.domain import (
    ProviderOperationKind as Kind,
)
from investment_research.modules.operations.timing import RequestWindow, processing_time
from tests.unit.test_operations_application import (
    FOREIGN_WORKSPACE_ID,
    REQUEST_ID,
    STARTED_AT,
    RecordingUnitOfWork,
    make_context,
    make_started_operation,
)


def call(kind: Kind, start: int, end: int) -> ProviderOperation:
    return make_started_operation().model_copy(
        update={
            "correlation_id": REQUEST_ID,
            "operation": kind,
            "started_at": STARTED_AT + timedelta(milliseconds=start - 2),
            "completed_at": STARTED_AT + timedelta(milliseconds=end),
            "duration_ms": end - start,
            "state": ProviderOperationState.SUCCEEDED,
            "actual_cost_micro_usd": 1,
            "input_units": 2,
            "output_units": 3,
        }
    )


WINDOW = RequestWindow(
    STARTED_AT, STARTED_AT + timedelta(seconds=2), STARTED_AT + timedelta(seconds=5)
)
CALLS = (
    call(Kind.QUERY_PLANNING, 0, 100),
    call(Kind.QUERY_EMBEDDING, 120, 200),
    call(Kind.RERANKING, 600, 1500),
    call(Kind.RERANKING, 300, 1200),
    call(Kind.RERANKING, 450, 550),
    call(Kind.RERANKING, 1700, 1900),
    call(Kind.ANSWER_GENERATION, 2100, 3900),
    call(Kind.STATEMENT_SUPPORT, 3980, 4980),
)


def test_timing_merges_parallel_groups_but_preserves_gaps_and_retries() -> None:
    timing = processing_time(CALLS, WINDOW)
    assert timing is not None
    assert timing.total_ms == sum(timing.stages_ms.values()) == 5000
    assert timing.stages_ms == {
        "QUERY_PLANNING": 100,
        "QUERY_EMBEDDING": 80,
        "RETRIEVAL": 420,
        "RERANKING": 1400,
        "ANSWER_GENERATION": 1800,
        "STATEMENT_SUPPORT": 1000,
        "OTHER": 200,
    }
    assert timing == processing_time(tuple(reversed(CALLS)), WINDOW)


def test_rewrite_excludes_wait_and_temporary_answer_needs_no_stored_end() -> None:
    rewrite = call(Kind.FOLLOW_UP_REWRITE, -12000, -11920)
    separate = processing_time((rewrite,), None)
    assert separate and separate.total_ms == 80
    assert processing_time((rewrite,), WINDOW) is None
    timing = processing_time((rewrite, *CALLS), WINDOW)
    assert timing and timing.total_ms == 5080
    assert timing.stages_ms["FOLLOW_UP_REWRITE"] == 80
    temporary = RequestWindow(WINDOW.started, WINDOW.retrieved, None)
    assert processing_time(CALLS, temporary) is None
    assert processing_time(CALLS, temporary, temporary_end=WINDOW.answered) == processing_time(
        CALLS, WINDOW
    )


def test_missing_or_incoherent_timing_does_not_invent_zero() -> None:
    assert processing_time(CALLS, None) is None
    assert processing_time((*CALLS, make_started_operation()), WINDOW) is None
    assert processing_time((call(Kind.QUERY_EMBEDDING, 0, 2400),), WINDOW) is None
    assert processing_time((call(Kind.STATEMENT_SUPPORT, 5000, 5100),), WINDOW) is None


def test_history_reads_one_batch_and_counts_only_owned_attempts() -> None:
    unit = RecordingUnitOfWork()
    reader = Mock(return_value={REQUEST_ID: WINDOW})
    service = ReadResearchUsageService(unit.open, windows=reader)
    other = uuid4()
    unit.repository_mock.list_by_correlation_ids.return_value = (
        *CALLS,
        CALLS[0].model_copy(update={"workspace_id": FOREIGN_WORKSPACE_ID, "duration_ms": None}),
        CALLS[1].model_copy(update={"research_request_id": other, "duration_ms": None}),
    )
    reports = service.reports(make_context(), (REQUEST_ID, other))
    reader.assert_called_once()
    assert reports[other].summary is None
    summary = reports[REQUEST_ID].summary
    assert summary and summary.timing == processing_time(CALLS, WINDOW)
    assert summary.estimated_cost_micro_usd == len(CALLS)
    assert summary.cost_by_operation_micro_usd[Kind.RERANKING] == 4
