"""Verify the cleanup of unused vectors without a database or a provider."""

from datetime import UTC, datetime
from unittest.mock import Mock, call
from uuid import uuid4

import pytest

from investment_research.modules.documents.deletion_ports import DENSE_VECTOR_PURGE_BATCH_LIMIT
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.application import M1_PROCESSING_PROFILE
from investment_research.modules.search.application import dense_vector_id
from investment_research.modules.search.ports import (
    SearchProviderConfigurationError,
    SearchProviderTransientError,
)
from investment_research.modules.search.vector_cleanup import (
    CLEANUP_DELAY,
    CLEANUP_RUN_LIMIT,
    CLEANUP_SECONDS,
    RemoveUnusedVectorsService,
    UnusedRunVectors,
)

NOW = datetime(2026, 12, 30, tzinfo=UTC)
CONTEXT = WorkspaceContext(user_id=uuid4(), workspace_id=uuid4())
LATE = SearchProviderTransientError("not yet visible")


def unused(count: int) -> UnusedRunVectors:
    return UnusedRunVectors(
        uuid4(),
        tuple(
            dense_vector_id(CONTEXT, chunk_id=uuid4(), embedding_config_version="e1")
            for _ in range(count)
        ),
    )


class Cleanup:
    def __init__(self, *runs: UnusedRunVectors) -> None:
        self.store, self.vectors, self.time = Mock(), Mock(), Mock(return_value=0.0)
        self.store.list_unused.return_value = runs
        self.service = RemoveUnusedVectorsService(
            identity_context_provider=Mock(resolve=Mock(return_value=CONTEXT)),
            store=self.store,
            vectors=self.vectors,
            clock=lambda: NOW,
            monotonic_clock=self.time,
        )

    @property
    def recorded(self) -> list[object]:
        return [each.args[1] for each in self.store.record_removed.call_args_list]


def test_vectors_are_deleted_in_batches_before_the_receipt() -> None:
    run = unused(DENSE_VECTOR_PURGE_BATCH_LIMIT + 1)
    cleanup = Cleanup(run)
    cleanup.vectors.delete_vectors.side_effect = lambda *_: (
        cleanup.store.record_removed.assert_not_called()
    )
    cleanup.service.remove()
    cleanup.store.list_unused.assert_called_once_with(
        CONTEXT, finished_before=NOW - CLEANUP_DELAY, limit=CLEANUP_RUN_LIMIT
    )
    assert cleanup.vectors.delete_vectors.call_args_list == [
        call(CONTEXT, run.vector_ids[:DENSE_VECTOR_PURGE_BATCH_LIMIT]),
        call(CONTEXT, run.vector_ids[DENSE_VECTOR_PURGE_BATCH_LIMIT:]),
    ]
    cleanup.store.record_removed.assert_called_once_with(CONTEXT, run.processing_run_id, NOW)


def test_a_delayed_batch_keeps_only_its_run_open() -> None:
    late, ready = unused(DENSE_VECTOR_PURGE_BATCH_LIMIT + 1), unused(1)
    cleanup = Cleanup(late, ready)
    cleanup.vectors.delete_vectors.side_effect = [LATE, None, None]
    cleanup.service.remove()
    assert cleanup.vectors.delete_vectors.call_count == 3
    assert cleanup.recorded == [ready.processing_run_id]


def test_an_outage_ends_the_pass_in_time() -> None:
    cleanup = Cleanup(unused(3 * DENSE_VECTOR_PURGE_BATCH_LIMIT), unused(1))

    def outage(*_: object) -> None:
        cleanup.time.return_value += CLEANUP_SECONDS
        raise LATE

    cleanup.vectors.delete_vectors.side_effect = outage
    cleanup.service.remove()
    cleanup.vectors.delete_vectors.assert_called_once()
    assert not cleanup.recorded


def test_a_long_run_is_finished_while_the_provider_answers() -> None:
    long, waiting = unused(3 * DENSE_VECTOR_PURGE_BATCH_LIMIT), unused(1)
    cleanup = Cleanup(long, waiting)

    def slow(*_: object) -> None:
        cleanup.time.return_value += CLEANUP_SECONDS

    cleanup.vectors.delete_vectors.side_effect = slow
    cleanup.service.remove()
    assert cleanup.vectors.delete_vectors.call_count == 3
    assert cleanup.recorded == [long.processing_run_id]


def test_a_rejected_request_is_visible_and_leaves_no_receipt() -> None:
    cleanup = Cleanup(unused(1))
    cleanup.vectors.delete_vectors.side_effect = SearchProviderConfigurationError("rejected")
    with pytest.raises(SearchProviderConfigurationError):
        cleanup.service.remove()
    assert not cleanup.recorded


def test_the_delay_outlasts_a_processing_lease() -> None:
    assert 2 * M1_PROCESSING_PROFILE.lease_duration < CLEANUP_DELAY
