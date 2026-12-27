"""Thin Celery adapter for disposable page view jobs. It never retries."""

from celery import Celery  # type: ignore[import-untyped]
from celery.exceptions import SoftTimeLimitExceeded  # type: ignore[import-untyped]
from pydantic import ValidationError

from investment_research.infrastructure.queue.celery import RENDER_PAGE_VIEW_TASK_NAME
from investment_research.modules.evidence.page_view import (
    PageViewJobExecutor,
    PageViewJobUnavailableError,
    PageViewJobV1,
    PageViewStoreError,
)

PAGE_VIEW_SOFT_TIME_LIMIT_SECONDS = 50
PAGE_VIEW_TIME_LIMIT_SECONDS = 60


class InvalidPageViewPayloadError(ValueError):
    """Reject untrusted broker input without echoing its values."""


def register_page_view_task(application: Celery, executor: PageViewJobExecutor) -> None:
    """Drop a failed job. The slot expires and a later request starts a new attempt."""

    @application.task(  # type: ignore[untyped-decorator]
        shared=False,
        name=RENDER_PAGE_VIEW_TASK_NAME,
        ignore_result=True,
        # Acknowledge first. A lost view is requested again, not redelivered.
        acks_late=False,
        max_retries=0,
        soft_time_limit=PAGE_VIEW_SOFT_TIME_LIMIT_SECONDS,
        time_limit=PAGE_VIEW_TIME_LIMIT_SECONDS,
        throws=(
            InvalidPageViewPayloadError,
            PageViewJobUnavailableError,
            PageViewStoreError,
            SoftTimeLimitExceeded,
        ),
        typing=True,
    )
    def render_page_view_task(*, payload: object) -> None:
        try:
            job = PageViewJobV1.model_validate(payload)
        except ValidationError:
            raise InvalidPageViewPayloadError("page view payload is invalid") from None
        executor.execute_page_view(job)
