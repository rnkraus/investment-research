"""Unit tests for broker-only Celery configuration, readiness, and publication."""

from io import StringIO
from typing import cast
from unittest.mock import Mock, create_autospec
from uuid import UUID

import pytest
from celery import Celery  # type: ignore[import-untyped]
from celery.exceptions import CeleryError  # type: ignore[import-untyped]
from kombu.exceptions import KombuError  # type: ignore[import-untyped]
from redis.exceptions import RedisError

from investment_research.infrastructure.logging import configure_logging
from investment_research.infrastructure.queue.celery import (
    BROKER_READINESS_TIMEOUT_SECONDS,
    BROKER_VISIBILITY_TIMEOUT_SECONDS,
    PROCESS_DOCUMENT_TASK_NAME,
    PROCESSING_QUEUE_NAME,
    PURGE_DOCUMENT_TASK_NAME,
    READ_IMAGE_TEXT_TASK_NAME,
    RENDER_PAGE_VIEW_TASK_NAME,
    REPAIR_OUTBOX_TASK_NAME,
    SEC_FILING_TASK_NAME,
    CeleryBrokerReadinessProbe,
    CeleryProcessingDispatcher,
    create_celery_app,
)
from investment_research.infrastructure.queue.sec_tasks import (
    InvalidSecFilingJobError,
    SecFilingExecutionError,
    register_sec_filing_task,
)
from investment_research.modules.delivery.contracts import SecFilingJobV1
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.contracts import ProcessingJobV1
from investment_research.modules.processing.ports import ProcessingDispatchError
from investment_research.settings import QueueSettings

WORKSPACE_ID = UUID("00000000-0000-4000-8000-000000000002")
PROCESSING_RUN_ID = UUID("10000000-0000-4000-8000-000000000004")
REDIS_URL = "redis://:synthetic-secret@127.0.0.1:6379/0"


def make_job() -> ProcessingJobV1:
    """Build one deterministic application-owned processing job."""

    return ProcessingJobV1.create(
        workspace_id=WORKSPACE_ID,
        processing_run_id=PROCESSING_RUN_ID,
    )


def make_celery_mock() -> Celery:
    """Build a typed Celery mock without opening a broker connection."""

    return cast(Celery, create_autospec(Celery, instance=True))


def test_celery_app_is_json_only_broker_configuration() -> None:
    settings = QueueSettings.model_validate({"redis_url": REDIS_URL})
    application = create_celery_app(settings)

    assert application.conf.broker_url == REDIS_URL
    assert application.conf.result_backend is None
    assert application.conf.accept_content == ("json",)
    assert application.conf.task_serializer == "json"
    assert application.conf.result_serializer == "json"
    assert application.conf.task_ignore_result is True
    assert application.conf.task_store_errors_even_if_ignored is False
    assert application.conf.task_create_missing_queues is False
    assert application.conf.task_acks_late is True
    assert application.conf.task_acks_on_failure_or_timeout is True
    assert application.conf.task_reject_on_worker_lost is True
    assert application.conf.worker_cancel_long_running_tasks_on_connection_loss is True
    assert application.conf.worker_prefetch_multiplier == 1
    assert application.conf.broker_transport_options == {
        "visibility_timeout": BROKER_VISIBILITY_TIMEOUT_SECONDS,
    }
    assert application.conf.result_backend_transport_options == {
        "visibility_timeout": BROKER_VISIBILITY_TIMEOUT_SECONDS,
    }
    assert application.conf.visibility_timeout == BROKER_VISIBILITY_TIMEOUT_SECONDS
    assert application.conf.enable_utc is True
    assert application.conf.timezone == "UTC"
    assert tuple(queue.name for queue in application.conf.task_queues) == (PROCESSING_QUEUE_NAME,)
    assert application.conf.task_routes == {
        PROCESS_DOCUMENT_TASK_NAME: {"queue": PROCESSING_QUEUE_NAME},
        PURGE_DOCUMENT_TASK_NAME: {"queue": PROCESSING_QUEUE_NAME},
        REPAIR_OUTBOX_TASK_NAME: {"queue": PROCESSING_QUEUE_NAME},
        RENDER_PAGE_VIEW_TASK_NAME: {"queue": PROCESSING_QUEUE_NAME},
        READ_IMAGE_TEXT_TASK_NAME: {"queue": PROCESSING_QUEUE_NAME},
        SEC_FILING_TASK_NAME: {"queue": PROCESSING_QUEUE_NAME},
    }


def test_broker_readiness_opens_one_bounded_read_connection() -> None:
    application = make_celery_mock()
    connection = application.connection_for_read.return_value.__enter__.return_value

    assert CeleryBrokerReadinessProbe(application).is_ready()

    application.connection_for_read.assert_called_once_with()
    connection.ensure_connection.assert_called_once_with(
        max_retries=0,
        timeout=BROKER_READINESS_TIMEOUT_SECONDS,
    )


@pytest.mark.parametrize(
    "provider_error",
    [
        pytest.param(CeleryError("synthetic-secret"), id="celery"),
        pytest.param(KombuError("synthetic-secret"), id="kombu"),
        pytest.param(RedisError("synthetic-secret"), id="redis"),
        pytest.param(OSError("synthetic-secret"), id="socket"),
    ],
)
def test_broker_readiness_fails_closed_without_logging_details(
    provider_error: Exception,
) -> None:
    stream = StringIO()
    configure_logging(process_name="api", level="INFO", stream=stream)
    application = make_celery_mock()
    connection = application.connection_for_read.return_value.__enter__.return_value
    connection.ensure_connection.side_effect = provider_error

    assert not CeleryBrokerReadinessProbe(application).is_ready()
    assert "health.queue.unavailable" in stream.getvalue()
    assert type(provider_error).__name__ in stream.getvalue()
    assert "synthetic-secret" not in stream.getvalue()


def test_broker_readiness_does_not_hide_programming_errors() -> None:
    application = make_celery_mock()
    connection = application.connection_for_read.return_value.__enter__.return_value
    connection.ensure_connection.side_effect = TypeError("synthetic programming error")

    with pytest.raises(TypeError, match="synthetic programming error"):
        CeleryBrokerReadinessProbe(application).is_ready()


def test_dispatcher_publishes_only_the_validated_json_job() -> None:
    application = make_celery_mock()
    dispatcher = CeleryProcessingDispatcher(application)
    job = make_job()

    dispatcher.dispatch(job)

    application.send_task.assert_called_once_with(
        PROCESS_DOCUMENT_TASK_NAME,
        kwargs={"payload": job.model_dump(mode="json")},
        task_id=job.idempotency_key,
        queue=PROCESSING_QUEUE_NAME,
        serializer="json",
        ignore_result=True,
    )
    published = application.send_task.call_args.kwargs
    assert "content" not in str(published).casefold()
    assert "storage_key" not in str(published)


@pytest.mark.parametrize(
    "provider_error",
    [
        pytest.param(CeleryError("synthetic failure"), id="celery"),
        pytest.param(KombuError("synthetic failure"), id="kombu"),
        pytest.param(RedisError("synthetic failure"), id="redis"),
        pytest.param(OSError("synthetic failure"), id="socket"),
    ],
)
def test_dispatcher_translates_expected_provider_failures(
    provider_error: Exception,
) -> None:
    application = make_celery_mock()
    application.send_task.side_effect = provider_error
    dispatcher = CeleryProcessingDispatcher(application)

    with pytest.raises(
        ProcessingDispatchError,
        match="processing job publication failed",
    ) as error:
        dispatcher.dispatch(make_job())

    assert error.value.__cause__ is provider_error
    assert "synthetic failure" not in str(error.value)


def test_dispatcher_does_not_hide_programming_errors() -> None:
    application = make_celery_mock()
    application.send_task.side_effect = TypeError("synthetic programming error")
    dispatcher = CeleryProcessingDispatcher(application)

    with pytest.raises(TypeError, match="synthetic programming error"):
        dispatcher.dispatch(make_job())


def test_sec_task_validates_scope_and_rejects_source_fields() -> None:
    context = WorkspaceContext(workspace_id=WORKSPACE_ID, user_id=PROCESSING_RUN_ID)
    job = SecFilingJobV1(
        schema_version="sec-filing.v1",
        workspace_id=WORKSPACE_ID,
        filing_id=PROCESSING_RUN_ID,
        generation=1,
    )
    payload = job.model_dump(mode="json")
    assert set(payload) == {"schema_version", "workspace_id", "filing_id", "generation"}
    executor = Mock()
    with create_celery_app(QueueSettings.model_validate({"redis_url": REDIS_URL})) as application:
        register_sec_filing_task(application, lambda: context, executor)
        task = application.tasks[SEC_FILING_TASK_NAME]
        assert task.max_retries == 0
        for changes in (
            {"workspace_id": str(PROCESSING_RUN_ID)},
            {"url": "private-input"},
            {"generation": 0},
            {"generation": True},
            {"schema_version": "wrong"},
        ):
            with pytest.raises(InvalidSecFilingJobError, match=r"^Invalid SEC filing job$"):
                task.run(payload=payload | changes)
        executor.assert_not_called()
        task.run(payload=payload)
        executor.assert_called_once_with(context, job)

        assert task.soft_time_limit == 150
        assert task.time_limit == 170
        executor.side_effect = RuntimeError("private-input")
        with pytest.raises(SecFilingExecutionError, match=r"^SEC filing execution interrupted$"):
            task.run(payload=payload)
