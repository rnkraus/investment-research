"""Thin Celery adapter that reads one step of a PDF image text run. It never retries."""

from typing import Protocol

from celery import Celery  # type: ignore[import-untyped]
from celery.exceptions import SoftTimeLimitExceeded  # type: ignore[import-untyped]
from pydantic import ValidationError

from investment_research.infrastructure.queue.celery import READ_IMAGE_TEXT_TASK_NAME
from investment_research.modules.processing.image_text_runs import (
    LEASE,
    ImageTextJobUnavailableError,
    ImageTextJobV1,
)

IMAGE_TEXT_SOFT_TIME_LIMIT_SECONDS = 270
# The lease must outlive the task, so that no two workers read the same page.
IMAGE_TEXT_TIME_LIMIT_SECONDS = int(LEASE.total_seconds()) - 30


class ImageTextJobExecutor(Protocol):
    def execute_image_text(self, job: ImageTextJobV1) -> None:
        """Do the next step of one run."""


class InvalidImageTextPayloadError(ValueError):
    """Reject untrusted broker input without echoing its values."""


def register_image_text_task(application: Celery, executor: ImageTextJobExecutor) -> None:
    """Drop a failed job. The stored run becomes due again after its lease."""

    @application.task(  # type: ignore[untyped-decorator]
        shared=False,
        name=READ_IMAGE_TEXT_TASK_NAME,
        ignore_result=True,
        # Acknowledge first. The repair tick continues a lost job.
        acks_late=False,
        max_retries=0,
        soft_time_limit=IMAGE_TEXT_SOFT_TIME_LIMIT_SECONDS,
        time_limit=IMAGE_TEXT_TIME_LIMIT_SECONDS,
        throws=(InvalidImageTextPayloadError, ImageTextJobUnavailableError, SoftTimeLimitExceeded),
        typing=True,
    )
    def read_image_text_task(*, payload: object) -> None:
        try:
            job = ImageTextJobV1.model_validate(payload)
        except ValidationError:
            raise InvalidImageTextPayloadError("image text payload is invalid") from None
        executor.execute_image_text(job)
