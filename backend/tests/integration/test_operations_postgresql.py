"""PostgreSQL integration tests for canonical provider-operation accounting."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, update
from sqlalchemy.exc import IntegrityError

from investment_research.infrastructure.database.session import (
    create_session_factory,
    transactional_session,
)
from investment_research.infrastructure.database.unit_of_work import (
    create_provider_operation_unit_of_work_factory,
)
from investment_research.infrastructure.operations.noop import NoopOperationTracer
from investment_research.modules.operations.application import (
    ExecuteProviderOperationService,
    FinalizeProviderOperationService,
    ProviderBudgetExceededError,
    ProviderBudgetPolicy,
    ProviderCostPolicy,
    ReserveProviderOperationService,
)
from investment_research.modules.operations.domain import (
    ProviderOperation,
    ProviderOperationKind,
    ProviderOperationState,
    ProviderUsage,
)
from investment_research.modules.operations.persistence import (
    ProviderOperationRow,
    SqlAlchemyProviderOperationRepository,
)
from investment_research.modules.research.follow_up_rewriting import (
    AccountedFollowUpRewriter,
    RewriteInput,
    RewriteResult,
)
from tests.integration.factories import (
    FIXTURE_TIME,
    ResearchSource,
    make_research_source,
    persist_research_source,
)


def make_started_operation(
    source: ResearchSource,
    *,
    operation_id: UUID,
    correlation_id: UUID,
    operation: ProviderOperationKind,
    reserved_cost_micro_usd: int,
    offset_seconds: int,
    research_request_id: UUID | None = None,
) -> ProviderOperation:
    """Build one valid content-free operation for a persisted research request."""

    return ProviderOperation(
        id=operation_id,
        workspace_id=source.context.workspace_id,
        correlation_id=correlation_id,
        research_request_id=research_request_id or source.request.id,
        operation=operation,
        provider="openai",
        model=(
            "text-embedding-3-small"
            if operation is ProviderOperationKind.QUERY_EMBEDDING
            else "gpt-5.6-terra"
        ),
        configuration_version=f"m1-{operation.value.lower().replace('_', '-')}-v1",
        state=ProviderOperationState.STARTED,
        reserved_cost_micro_usd=reserved_cost_micro_usd,
        started_at=FIXTURE_TIME + timedelta(seconds=offset_seconds),
        trace_id=uuid4().hex,
    )


def succeed_operation(
    operation: ProviderOperation,
    *,
    actual_cost_micro_usd: int,
    input_units: int,
    output_units: int,
) -> ProviderOperation:
    """Return the valid SUCCEEDED snapshot for one started operation."""

    return ProviderOperation.model_validate(
        {
            **operation.model_dump(),
            "state": ProviderOperationState.SUCCEEDED,
            "actual_cost_micro_usd": actual_cost_micro_usd,
            "input_units": input_units,
            "output_units": output_units,
            "completed_at": operation.started_at + timedelta(milliseconds=25),
            "duration_ms": 25,
        }
    )


def test_provider_operations_are_scoped_finalized_and_summarized(
    integration_database_engine: Engine,
) -> None:
    session_factory = create_session_factory(integration_database_engine)
    source = make_research_source(label="Provider Operation Source")
    foreign_source = make_research_source(label="Foreign Provider Operation Source")
    persist_research_source(integration_database_engine, source)
    persist_research_source(integration_database_engine, foreign_source)
    correlation_id = uuid4()
    embedding = make_started_operation(
        source,
        operation_id=uuid4(),
        correlation_id=correlation_id,
        operation=ProviderOperationKind.QUERY_EMBEDDING,
        reserved_cost_micro_usd=20,
        offset_seconds=4,
    )
    generation = make_started_operation(
        source,
        operation_id=uuid4(),
        correlation_id=correlation_id,
        operation=ProviderOperationKind.ANSWER_GENERATION,
        reserved_cost_micro_usd=30,
        offset_seconds=5,
    )

    with transactional_session(session_factory) as session:
        repository = SqlAlchemyProviderOperationRepository(session)
        repository.add(source.context, embedding)
        repository.add(source.context, generation)

    completed_embedding = succeed_operation(
        embedding,
        actual_cost_micro_usd=12,
        input_units=420,
        output_units=0,
    )
    with transactional_session(session_factory) as session:
        repository = SqlAlchemyProviderOperationRepository(session)
        assert repository.finalize(source.context, completed_embedding)

    with transactional_session(session_factory) as session:
        repository = SqlAlchemyProviderOperationRepository(session)
        assert repository.get_by_id(source.context, embedding.id) == completed_embedding
        assert repository.get_by_id(foreign_source.context, embedding.id) is None
        assert repository.list_by_correlation_id(source.context, correlation_id) == (
            completed_embedding,
            generation,
        )
        assert repository.list_by_correlation_id(foreign_source.context, correlation_id) == ()
        summary = repository.summarize_cost(
            source.context,
            started_at_from=FIXTURE_TIME,
            started_at_before=FIXTURE_TIME + timedelta(days=1),
        )

    assert summary.actual_cost_micro_usd == 12
    assert summary.active_reserved_cost_micro_usd == 30
    assert summary.accounted_cost_micro_usd == 42


def test_archive_embedding_reservation_counts_against_the_same_workspace_budget(
    integration_database_engine: Engine,
) -> None:
    session_factory = create_session_factory(integration_database_engine)
    source = make_research_source(label="Archive embedding budget")
    persist_research_source(integration_database_engine, source)
    research_embedding = make_started_operation(
        source,
        operation_id=uuid4(),
        correlation_id=uuid4(),
        operation=ProviderOperationKind.QUERY_EMBEDDING,
        reserved_cost_micro_usd=15,
        offset_seconds=0,
    )
    archive_embedding = ProviderOperation.model_validate(
        {
            **research_embedding.model_dump(),
            "id": uuid4(),
            "correlation_id": uuid4(),
            "research_request_id": None,
            "operation": ProviderOperationKind.ARCHIVE_QUERY_EMBEDDING,
            "reserved_cost_micro_usd": 20,
        }
    )
    reserve = ReserveProviderOperationService(
        unit_of_work_factory=create_provider_operation_unit_of_work_factory(session_factory),
        budget_policy=ProviderBudgetPolicy(monthly_limit_micro_usd=30),
    )
    assert reserve.reserve(source.context, archive_embedding) == archive_embedding
    with pytest.raises(ProviderBudgetExceededError):
        reserve.reserve(source.context, research_embedding)

    completed = succeed_operation(
        archive_embedding, actual_cost_micro_usd=12, input_units=80, output_units=0
    )
    with transactional_session(session_factory) as session:
        repository = SqlAlchemyProviderOperationRepository(session)
        assert repository.finalize(source.context, completed)
    assert reserve.reserve(source.context, research_embedding) == research_embedding

    with pytest.raises(IntegrityError), transactional_session(session_factory) as session:
        session.execute(
            update(ProviderOperationRow)
            .where(ProviderOperationRow.id == archive_embedding.id)
            .values(research_request_id=source.request.id)
        )

    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    migration = ScriptDirectory.from_config(config).get_revision("0019_archive_query_embedding")
    assert migration is not None
    with (
        pytest.raises(IntegrityError),
        integration_database_engine.begin() as connection,
        Operations.context(MigrationContext.configure(connection)),
    ):
        migration.module.downgrade()

    with transactional_session(session_factory) as session:
        repository = SqlAlchemyProviderOperationRepository(session)
        assert repository.get_by_id(source.context, archive_embedding.id) == completed


def test_database_rejects_provider_operation_linked_to_foreign_request(
    integration_database_engine: Engine,
) -> None:
    session_factory = create_session_factory(integration_database_engine)
    source = make_research_source(label="Provider Relationship Source")
    foreign_source = make_research_source(label="Foreign Provider Relationship Source")
    persist_research_source(integration_database_engine, source)
    persist_research_source(integration_database_engine, foreign_source)
    cross_workspace_operation = make_started_operation(
        foreign_source,
        operation_id=uuid4(),
        correlation_id=uuid4(),
        operation=ProviderOperationKind.QUERY_EMBEDDING,
        reserved_cost_micro_usd=20,
        offset_seconds=4,
        research_request_id=source.request.id,
    )

    with (
        pytest.raises(IntegrityError),
        transactional_session(session_factory) as session,
    ):
        SqlAlchemyProviderOperationRepository(session).add(
            foreign_source.context,
            cross_workspace_operation,
        )


def test_provider_operation_uses_the_caller_transaction_boundary(
    integration_database_engine: Engine,
) -> None:
    session_factory = create_session_factory(integration_database_engine)
    source = make_research_source(label="Provider Rollback Source")
    persist_research_source(integration_database_engine, source)
    operation = make_started_operation(
        source,
        operation_id=uuid4(),
        correlation_id=uuid4(),
        operation=ProviderOperationKind.STATEMENT_SUPPORT,
        reserved_cost_micro_usd=10,
        offset_seconds=4,
    )

    with (
        pytest.raises(RuntimeError, match="force rollback"),
        transactional_session(session_factory) as session,
    ):
        SqlAlchemyProviderOperationRepository(session).add(source.context, operation)
        raise RuntimeError("force rollback")

    with transactional_session(session_factory) as session:
        assert (
            SqlAlchemyProviderOperationRepository(session).get_by_id(
                source.context,
                operation.id,
            )
            is None
        )


def test_concurrent_reservations_cannot_overspend_one_workspace_budget(
    integration_database_engine: Engine,
) -> None:
    """Serialize competing reservations before either can use stale cost totals."""

    session_factory = create_session_factory(integration_database_engine)
    source = make_research_source(label="Concurrent Provider Budget Source")
    persist_research_source(integration_database_engine, source)
    correlation_id = uuid4()
    operations = tuple(
        make_started_operation(
            source,
            operation_id=uuid4(),
            correlation_id=correlation_id,
            operation=ProviderOperationKind.QUERY_EMBEDDING,
            reserved_cost_micro_usd=40,
            offset_seconds=offset,
        )
        for offset in (4, 5)
    )
    service = ReserveProviderOperationService(
        unit_of_work_factory=create_provider_operation_unit_of_work_factory(session_factory),
        budget_policy=ProviderBudgetPolicy(monthly_limit_micro_usd=50),
    )
    ready = Barrier(2)

    def reserve(operation: ProviderOperation) -> bool:
        ready.wait(timeout=5)
        try:
            service.reserve(source.context, operation)
        except ProviderBudgetExceededError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as executor:
        accepted = tuple(executor.map(reserve, operations))

    assert sorted(accepted) == [False, True]
    with transactional_session(session_factory) as session:
        repository = SqlAlchemyProviderOperationRepository(session)
        stored = repository.list_by_correlation_id(source.context, correlation_id)
        summary = repository.summarize_cost(
            source.context,
            started_at_from=FIXTURE_TIME,
            started_at_before=FIXTURE_TIME + timedelta(days=1),
        )

    assert len(stored) == 1
    assert summary.actual_cost_micro_usd == 0
    assert summary.active_reserved_cost_micro_usd == 40


def test_budget_locks_do_not_block_a_different_workspace(
    integration_database_engine: Engine,
) -> None:
    """Keep unrelated workspaces concurrent while one budget transaction is open."""

    session_factory = create_session_factory(integration_database_engine)
    first = make_research_source(label="First Budget Lock Source")
    second = make_research_source(label="Second Budget Lock Source")
    first_locked = Event()
    release_first = Event()
    second_locked = Event()

    def hold_first_lock() -> None:
        with transactional_session(session_factory) as session:
            SqlAlchemyProviderOperationRepository(session).acquire_budget_lock(first.context)
            first_locked.set()
            if not release_first.wait(timeout=5):
                raise TimeoutError("test did not release first workspace lock")

    def acquire_second_lock() -> None:
        if not first_locked.wait(timeout=5):
            raise TimeoutError("first workspace lock was not acquired")
        with transactional_session(session_factory) as session:
            SqlAlchemyProviderOperationRepository(session).acquire_budget_lock(second.context)
            second_locked.set()

    with ThreadPoolExecutor(max_workers=2) as executor:
        first_future = executor.submit(hold_first_lock)
        second_future = executor.submit(acquire_second_lock)
        try:
            assert second_locked.wait(timeout=2)
        finally:
            release_first.set()
        first_future.result(timeout=5)
        second_future.result(timeout=5)


def test_concurrent_rewrites_dispatch_once_per_workspace(
    integration_database_engine: Engine,
) -> None:
    sessions = create_session_factory(integration_database_engine)
    factory = create_provider_operation_unit_of_work_factory(sessions)
    first = make_research_source(label="First Rewrite Workspace")
    second = make_research_source(label="Second Rewrite Workspace")
    for source in (first, second):
        persist_research_source(integration_database_engine, source)
    provider = Mock()
    provider.return_value = RewriteResult(ProviderUsage(input_units=400, output_units=60), None)
    service = AccountedFollowUpRewriter(
        provider,
        ExecuteProviderOperationService(
            ReserveProviderOperationService(
                factory, ProviderBudgetPolicy(monthly_limit_micro_usd=2000)
            ),
            FinalizeProviderOperationService(factory),
            NoopOperationTracer(),
            clock=lambda: FIXTURE_TIME,
        ),
        ProviderCostPolicy(100_000, 500_000),
    )
    key = uuid4()
    candidate = RewriteInput("What was Corvane's revenue?", "How did it change?")
    ready = Barrier(2)

    def submit() -> RewriteResult | None:
        ready.wait(timeout=5)
        return service.propose(first.context, key, candidate)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit) for _ in range(2)]
        results = [future.result(timeout=10) for future in futures]
    assert results.count(provider.return_value) == 1
    assert results.count(None) == 1
    assert service.propose(first.context, key, candidate) is None
    provider.assert_called_once_with(candidate)
    assert service.propose(second.context, key, candidate) == provider.return_value
    assert provider.call_count == 2
    with transactional_session(sessions) as session:
        for source in (first, second):
            summary = SqlAlchemyProviderOperationRepository(session).summarize_cost(
                source.context,
                started_at_from=FIXTURE_TIME,
                started_at_before=FIXTURE_TIME + timedelta(days=1),
            )
            assert summary.actual_cost_micro_usd == 70
            assert summary.active_reserved_cost_micro_usd == 0
