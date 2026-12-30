"""Celery worker entry point for canonical document-processing and purge jobs."""

from celery import Celery  # type: ignore[import-untyped]
from celery.signals import worker_process_shutdown  # type: ignore[import-untyped]

from investment_research.bootstrap import SecWorkerOptions, WorkerContainer, build_worker_container
from investment_research.infrastructure.queue.celery import create_celery_app
from investment_research.infrastructure.queue.deletion_tasks import register_document_purge_tasks
from investment_research.infrastructure.queue.image_text_tasks import register_image_text_task
from investment_research.infrastructure.queue.page_view_tasks import register_page_view_task
from investment_research.infrastructure.queue.repair_tasks import register_outbox_repair_task
from investment_research.infrastructure.queue.sec_tasks import register_sec_filing_task
from investment_research.infrastructure.queue.tasks import register_processing_tasks
from investment_research.modules.delivery.application import DrainStopReason
from investment_research.modules.delivery.contracts import SecFilingJobV1
from investment_research.modules.documents.deletion_contracts import (
    DocumentDeletionReceipt,
    DocumentPurgeJobV1,
)
from investment_research.modules.documents.domain import DocumentCategory
from investment_research.modules.evidence.page_view import PageViewJobV1
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.contracts import ProcessingJobV1
from investment_research.modules.processing.domain import ProcessingRun
from investment_research.modules.processing.image_text_runs import ImageTextJobV1
from investment_research.settings import WorkerSettings, load_worker_settings


class WorkerProcessingJobExecutor:
    """Own process-local resources and lazily execute validated processing jobs."""

    def __init__(self, settings: WorkerSettings, sec: SecWorkerOptions | None = None) -> None:
        self._sec = sec
        self._settings = settings
        self._container: WorkerContainer | None = None

    def execute(self, job: ProcessingJobV1) -> ProcessingRun:
        """Build this process's resources on first use and execute one job."""

        return self._get_container().execute_processing_job_service.execute(job)

    def execute_purge(self, job: DocumentPurgeJobV1) -> DocumentDeletionReceipt:
        """Share this child's resources without constructing clients before Celery forks."""

        return self._get_container().execute_document_purge_job_service.execute(job)

    def resolve_context(self) -> WorkspaceContext:
        return self._get_container().identity_context_provider.resolve()

    def execute_sec_filing(self, context: WorkspaceContext, job: SecFilingJobV1) -> None:
        executor = self._get_container().sec_executor
        if executor is None:
            raise RuntimeError("SEC filing execution disabled")
        executor.execute(context, job)

    def execute_page_view(self, job: PageViewJobV1) -> None:
        service = self._get_container().render_page_view_service
        if service is None:
            raise RuntimeError("PDF page views are disabled")
        service.execute(job)

    def execute_image_text(self, job: ImageTextJobV1) -> None:
        service = self._get_container().read_image_text_service
        if service is None:
            raise RuntimeError("PDF image text is disabled")
        service.execute(job)

    def execute_repair(self) -> None:
        """Run one explicitly delivered repair tick with this child's trusted identity."""

        container = self._get_container()
        result = container.execute_outbox_repair_service.execute_repair()
        if (
            self._sec is not None
            and container.sec_delivery is not None
            and result.delivery.stop_reason in (DrainStopReason.EMPTY, DrainStopReason.TARGET_LIMIT)
            and not result.delivery.rejected_receipts
        ):
            container.sec_delivery.renew()
        if container.read_image_text_service is not None:
            container.read_image_text_service.continue_runs()
        # Last, because a rejected cleanup must not hold back any other work.
        if container.remove_unused_vectors_service is not None:
            container.remove_unused_vectors_service.remove()

    def close(self) -> None:
        """Release this process's database and provider resources once."""

        if self._container is None:
            return
        self._container.close()
        self._container = None

    def _get_container(self) -> WorkerContainer:
        """Return the process-owned container, creating it after worker startup."""

        if self._container is None:
            self._container = (
                build_worker_container(self._settings)
                if self._sec is None
                else build_worker_container(self._settings, sec=self._sec)
            )
        return self._container


def create_worker_application(
    settings: WorkerSettings,
    *,
    sec: SecWorkerOptions | None = None,
) -> tuple[Celery, WorkerProcessingJobExecutor]:
    """Build a broker application and register processing and deletion adapters."""

    if settings.sec is not None:
        if sec is not None or settings.processing_profile != "m1":
            raise ValueError("Invalid SEC worker configuration")
        if settings.sec.mode == "pdf" or settings.sec.permits_html(settings):
            if settings.sec_category is None:
                raise ValueError("An explicit SEC archive category is required for imports")
            sec = SecWorkerOptions(
                settings.sec.client,
                DocumentCategory(settings.sec_category),
                settings.max_parser_request_bytes,
            )
    if settings.processing_profile == "m1":
        settings.require_m1_processing_configuration()
    application = create_celery_app(settings)
    executor = WorkerProcessingJobExecutor(settings, sec)
    if sec is not None:
        register_sec_filing_task(application, executor.resolve_context, executor.execute_sec_filing)
    register_processing_tasks(application, executor)
    register_document_purge_tasks(application, executor)
    register_outbox_repair_task(application, executor)
    if settings.pdf_page_view:
        register_page_view_task(application, executor)
    if settings.pdf_image_text:
        register_image_text_task(application, executor)
    return application, executor


worker_settings = load_worker_settings()
app, processing_job_executor = create_worker_application(worker_settings)


@worker_process_shutdown.connect(weak=False)  # type: ignore[untyped-decorator]
def close_worker_resources(**_: object) -> None:
    """Dispose resources owned by the worker child that is shutting down."""

    processing_job_executor.close()
