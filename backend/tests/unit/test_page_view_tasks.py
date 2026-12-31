"""Queue boundary of disposable page view jobs."""

from typing import cast
from unittest.mock import Mock, create_autospec

import pytest
from celery import Celery  # type: ignore[import-untyped]
from celery.exceptions import CeleryError  # type: ignore[import-untyped]
from kombu.exceptions import KombuError  # type: ignore[import-untyped]
from redis.exceptions import RedisError

from investment_research.infrastructure.queue.celery import (
    PROCESSING_QUEUE_NAME,
    RENDER_PAGE_VIEW_TASK_NAME,
    CeleryPageViewDispatcher,
)
from investment_research.infrastructure.queue.page_view_tasks import (
    InvalidPageViewPayloadError,
    register_page_view_task,
)
from investment_research.modules.evidence.page_view import PageViewDispatchError, PageViewJobV1
from tests.unit.test_evidence_resolution import SPAN_ID, WORKSPACE_ID

JOB = PageViewJobV1.create(workspace_id=WORKSPACE_ID, evidence_span_id=SPAN_ID)


def test_task_validates_the_payload_and_never_retries() -> None:
    application = Celery("synthetic", set_as_current=False)
    executor = Mock()
    register_page_view_task(application, executor)
    task = application.tasks[RENDER_PAGE_VIEW_TASK_NAME]

    task.run(payload=JOB.model_dump(mode="json"))
    executor.execute_page_view.assert_called_once_with(JOB)
    assert (task.max_retries, task.acks_late, task.ignore_result) == (0, False, True)

    with pytest.raises(InvalidPageViewPayloadError) as error:
        task.run(payload={**JOB.model_dump(mode="json"), "passage": "private text"})
    assert "private text" not in str(error.value)
    assert executor.execute_page_view.call_count == 1


def test_dispatcher_publishes_an_expiring_id_only_job() -> None:
    application = cast(Celery, create_autospec(Celery, instance=True))
    CeleryPageViewDispatcher(application).dispatch(JOB)
    application.send_task.assert_called_once_with(
        RENDER_PAGE_VIEW_TASK_NAME,
        kwargs={"payload": JOB.model_dump(mode="json")},
        task_id=JOB.idempotency_key,
        queue=PROCESSING_QUEUE_NAME,
        serializer="json",
        ignore_result=True,
        expires=120,
    )


@pytest.mark.parametrize("error", [CeleryError, KombuError, RedisError, OSError])
def test_dispatcher_hides_broker_details(error: type[Exception]) -> None:
    application = cast(Celery, create_autospec(Celery, instance=True))
    application.send_task.side_effect = error("synthetic-secret")
    with pytest.raises(PageViewDispatchError) as raised:
        CeleryPageViewDispatcher(application).dispatch(JOB)
    assert "synthetic-secret" not in str(raised.value)
