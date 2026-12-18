"""SEC task adapter. Register only with a canonical filing executor."""

from collections.abc import Callable

from celery import Celery  # type: ignore[import-untyped]
from pydantic import ValidationError

from investment_research.infrastructure.queue.celery import SEC_FILING_TASK_NAME
from investment_research.modules.delivery.contracts import SecFilingJobV1
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.sec.execution import HARD_LIMIT_SECONDS, SOFT_LIMIT_SECONDS


class SecFilingExecutionError(RuntimeError):
    """Report a failed execution without serializing provider or document data."""


class InvalidSecFilingJobError(ValueError):
    """Reject malformed or foreign broker input without revealing its contents."""


def register_sec_filing_task(
    application: Celery,
    resolve_context: Callable[[], WorkspaceContext],
    execute: Callable[[WorkspaceContext, SecFilingJobV1], None],
) -> None:
    """The executor must claim the current generation before accessing EDGAR."""

    @application.task(  # type: ignore[untyped-decorator]
        name=SEC_FILING_TASK_NAME,
        shared=False,
        ignore_result=True,
        max_retries=0,
        soft_time_limit=SOFT_LIMIT_SECONDS,
        time_limit=HARD_LIMIT_SECONDS,
        throws=(InvalidSecFilingJobError,),
        typing=True,
    )
    def import_filing(*, payload: object) -> None:
        try:
            job = SecFilingJobV1.model_validate(payload)
        except ValidationError:
            raise InvalidSecFilingJobError("Invalid SEC filing job") from None
        context = resolve_context()
        if job.workspace_id != context.workspace_id:
            raise InvalidSecFilingJobError("Invalid SEC filing job")
        try:
            execute(context, job)
        except Exception:
            # Only the durable recovery scan may schedule another attempt.
            raise SecFilingExecutionError("SEC filing execution interrupted") from None
