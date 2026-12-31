"""Steps, retries and queue boundary of reading PDF images. Services and store are fakes."""

import importlib
import sys
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from io import BytesIO
from types import ModuleType
from typing import cast
from unittest.mock import Mock, create_autospec
from uuid import UUID, uuid4

import pytest
from celery import Celery  # type: ignore[import-untyped]
from celery.exceptions import CeleryError  # type: ignore[import-untyped]
from kombu.exceptions import KombuError  # type: ignore[import-untyped]
from pydantic import ValidationError
from redis.exceptions import RedisError

from investment_research import request_image_text, settings
from investment_research.infrastructure.queue.celery import (
    BROKER_VISIBILITY_TIMEOUT_SECONDS,
    PROCESSING_QUEUE_NAME,
    READ_IMAGE_TEXT_TASK_NAME,
    CeleryImageTextDispatcher,
)
from investment_research.infrastructure.queue.image_text_tasks import (
    IMAGE_TEXT_SOFT_TIME_LIMIT_SECONDS,
    IMAGE_TEXT_TIME_LIMIT_SECONDS,
    InvalidImageTextPayloadError,
    register_image_text_task,
)
from investment_research.modules.documents.application import (
    OriginalIntegrityError,
    OriginalUnavailableError,
)
from investment_research.modules.documents.ports import ObjectStorageError
from investment_research.modules.identity.application import FixedLocalIdentityContextProvider
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.contracts import ParserMediaType
from investment_research.modules.processing.image_reading import DocumentImageReader, PageReading
from investment_research.modules.processing.image_text import ImagePageText
from investment_research.modules.processing.image_text_runs import (
    LEASE,
    MAX_DUE_RUNS,
    MESSAGE_WAIT,
    NEW_DOCUMENT_WINDOW,
    OPEN_STATES,
    ImageTextJobUnavailableError,
    ImageTextJobV1,
    ImageTextPageState,
    ImageTextRun,
    ImageTextRunState,
    ImageTextStep,
    ReadImageTextService,
)
from investment_research.modules.processing.page_images import ImageSurvey, UnreadPage
from investment_research.modules.processing.ports import (
    DocumentParserError,
    ParserTransportError,
    ProcessingDispatchError,
    ProcessingOriginal,
)
from tests.unit.test_image_reading import Tools

NOW = datetime(2026, 12, 28, tzinfo=UTC)
CONTEXT = FixedLocalIdentityContextProvider().resolve()
DOWN = ParserTransportError("down")
PENDING, READING, COMPLETED, FAILED = ImageTextRunState


def make_run() -> ImageTextRun:
    return ImageTextRun.request(
        workspace_id=CONTEXT.workspace_id, document_version_id=uuid4(), now=NOW
    )


def claimed(run: ImageTextRun, now: datetime = NOW) -> ImageTextRun:
    result = run.claim(uuid4(), now)
    assert result is not None
    return result


def test_a_version_has_one_run_per_reader() -> None:
    run = make_run()
    again = ImageTextRun.request(
        workspace_id=run.workspace_id, document_version_id=run.document_version_id, now=NOW
    )
    assert run == again
    assert make_run().id != run.id


def test_only_one_worker_holds_a_run_until_its_lease_ends() -> None:
    first = claimed(make_run())
    assert (first.tries, first.due_at) == (1, NOW + LEASE)
    assert first.claim(uuid4(), NOW + LEASE - timedelta(seconds=1)) is None
    second = claimed(first, NOW + LEASE)
    assert second.lease_id != first.lease_id
    assert second.tries == 2


def test_a_page_is_left_out_after_three_tries_and_two_such_pages_stop_the_run() -> None:
    run = claimed(make_run()).after_result(NOW, pages_left=True)
    seen = []
    while run.state is READING:
        run = claimed(run).after_no_answer(NOW, pages_left=True)
        seen.append((run.state, run.tries, run.due_at and run.due_at - NOW))
    short, long = timedelta(seconds=30), timedelta(minutes=2)
    assert seen == [
        (READING, 1, short),
        (READING, 2, long),
        # The next page may start at once.
        (READING, 3, MESSAGE_WAIT),
        (READING, 4, short),
        (READING, 5, long),
        (FAILED, 6, None),
    ]
    assert run.completed_at == NOW


def test_an_answer_resets_the_tries() -> None:
    run = claimed(make_run()).after_result(NOW, pages_left=True)
    for _ in range(2):
        run = claimed(run).after_no_answer(NOW, pages_left=True)
    assert claimed(run).after_result(NOW, pages_left=True).tries == 0


def test_last_page_ends_the_run_even_if_it_was_left_out() -> None:
    run = claimed(make_run()).after_result(NOW, pages_left=True)
    for _ in range(3):
        run = claimed(run).after_no_answer(NOW, pages_left=False)
    assert run.state is COMPLETED


@pytest.mark.parametrize(("surveyed", "tries"), [(False, 3), (True, 6)])
def test_workers_that_die_cannot_repeat_a_run_forever(surveyed: bool, tries: int) -> None:
    run = make_run()
    if surveyed:
        run = claimed(run).after_result(NOW, pages_left=True)
    now = NOW
    for _ in range(tries):
        run = claimed(run, now)
        now += LEASE
    stopped = claimed(run, now)
    assert (stopped.state, stopped.lease_id, stopped.completed_at) == (FAILED, None, now)
    assert stopped.claim(uuid4(), now) is None


@pytest.mark.parametrize("surveyed", [True, False])
def test_a_finished_run_can_be_reopened(surveyed: bool) -> None:
    run = claimed(make_run()).fail(NOW).reopen(NOW, surveyed=surveyed)
    assert (run.state, run.tries, run.due_at) == (READING if surveyed else PENDING, 0, NOW)


@pytest.mark.parametrize(
    "change",
    [{"due_at": None}, {"completed_at": NOW}, {"state": COMPLETED}, {"tries": 7}, {"text": "x"}],
)
def test_inconsistent_runs_are_rejected(change: Mapping[str, object]) -> None:
    with pytest.raises(ValidationError):
        ImageTextRun.model_validate({**make_run().model_dump(), **change})


@dataclass
class MemoryStore:
    """Keep one run like the database adapter, but without documents to check."""

    run: ImageTextRun
    pages: dict[int, tuple[ImageTextPageState, UnreadPage, ImagePageText | None]] = field(
        default_factory=dict
    )
    deleted: bool = False
    storage_down: bool = False
    requested: list[datetime | None] = field(default_factory=list)

    def request_missing(
        self, context: WorkspaceContext, *, captured_since: datetime | None, now: datetime
    ) -> int:
        self.requested.append(captured_since)
        return 0

    def take_due(self, context: WorkspaceContext, *, limit: int, now: datetime) -> tuple[UUID, ...]:
        assert limit == MAX_DUE_RUNS
        return (self.run.id,)

    def claim(
        self, context: WorkspaceContext, run_id: UUID, *, lease_id: UUID, now: datetime
    ) -> ImageTextStep | None:
        run = self.run.claim(lease_id, now)
        if run is None:
            return None
        self.run = run
        waiting = [page for state, page, _ in self.pages.values() if state == "PENDING"]
        return ImageTextStep(run, waiting[0] if run.state is READING else None)

    def save_survey(
        self,
        context: WorkspaceContext,
        step: ImageTextStep,
        survey: ImageSurvey | None,
        *,
        now: datetime,
    ) -> bool:
        if survey is None:
            return self._save(step.run.fail(now))
        self.pages = {
            page.page_number: (ImageTextPageState.PENDING, page, None) for page in survey.pages
        }
        return self._save(step.run.after_result(now, pages_left=bool(survey.pages)))

    def save_page(
        self,
        context: WorkspaceContext,
        step: ImageTextStep,
        reading: PageReading | None,
        *,
        now: datetime,
    ) -> bool:
        if self.storage_down:
            raise ObjectStorageError("down")
        state = ImageTextPageState.READ if reading else ImageTextPageState.FAILED
        self._finish(step, state, reading and reading.text)
        return self._save(step.run.after_result(now, pages_left=self._left()))

    def save_no_answer(
        self, context: WorkspaceContext, step: ImageTextStep, *, now: datetime
    ) -> bool:
        if step.page is not None and step.run.gives_up_step:
            self._finish(step, ImageTextPageState.FAILED, None)
        more = self._save(step.run.after_no_answer(now, pages_left=self._left()))
        return more and step.run.gives_up_step

    def _finish(
        self, step: ImageTextStep, state: ImageTextPageState, text: ImagePageText | None
    ) -> None:
        assert step.page is not None
        self.pages[step.page.page_number] = state, step.page, text

    def _left(self) -> bool:
        return any(state == "PENDING" for state, _, _ in self.pages.values())

    def _save(self, run: ImageTextRun) -> bool:
        if self.deleted:
            return False
        self.run = run
        return run.state in OPEN_STATES

    @property
    def states(self) -> dict[int, str]:
        return {number: str(state) for number, (state, _, _) in self.pages.items()}


@dataclass
class Originals:
    error: Exception | None = None
    media_type: ParserMediaType = "application/pdf"

    @contextmanager
    def open_for_processing(
        self, context: WorkspaceContext, document_version_id: UUID
    ) -> Generator[ProcessingOriginal]:
        if self.error is not None:
            raise self.error
        yield ProcessingOriginal(content=BytesIO(b"%PDF"), media_type=self.media_type)


@dataclass
class Queue:
    """Collect messages. A test decides when they arrive."""

    jobs: list[ImageTextJobV1] = field(default_factory=list)
    down: bool = False

    def dispatch(self, job: ImageTextJobV1) -> None:
        if self.down:
            raise ProcessingDispatchError("queue is down")
        self.jobs.append(job)


def make_service(
    tools: Tools, *, originals: Originals | None = None
) -> tuple[ReadImageTextService, MemoryStore, Queue]:
    store, queue = MemoryStore(make_run()), Queue()
    service = ReadImageTextService(
        identity_context_provider=FixedLocalIdentityContextProvider(),
        store=store,
        originals=originals or Originals(),
        reader=DocumentImageReader(tools, tools, 250),
        dispatcher=queue,
        clock=lambda: NOW,
    )
    return service, store, queue


def deliver_all(service: ReadImageTextService, queue: Queue) -> int:
    """Deliver the messages one after another, as the worker does."""
    count = 0
    while queue.jobs:
        service.execute(queue.jobs.pop(0))
        count += 1
    return count


def test_each_message_reads_one_page_until_the_document_is_done() -> None:
    tools = Tools(1, 2, 3, failing={2: DocumentParserError()})
    service, store, queue = make_service(tools)
    service.continue_runs()
    assert store.requested == [NOW - NEW_DOCUMENT_WINDOW]
    # The first message only looks for pages with images.
    assert deliver_all(service, queue) == 4
    assert store.run.state is COMPLETED
    assert store.states == {1: "READ", 2: "FAILED", 3: "READ"}
    text = store.pages[3][2]
    assert text is not None and text.text == "Sites 12 and [?]"


def test_document_without_images_is_done_after_the_first_message() -> None:
    service, store, queue = make_service(Tools())
    service.continue_runs()
    assert deliver_all(service, queue) == 1
    assert (store.run.state, store.pages) == (COMPLETED, {})


def test_page_is_read_again_if_its_image_cannot_be_kept() -> None:
    service, store, queue = make_service(Tools(1))
    store.storage_down = True
    service.continue_runs()
    assert deliver_all(service, queue) == 2
    assert (store.states, store.run.tries, store.run.lease_id) == ({1: "PENDING"}, 1, None)


@pytest.mark.parametrize("error", [DOWN, ObjectStorageError("down")])
def test_an_outage_waits_for_the_next_tick(error: Exception) -> None:
    tools = Tools(1)
    originals = Originals(error)
    service, store, queue = make_service(tools, originals=originals)
    service.continue_runs()
    # No message is sent while a service is down.
    assert deliver_all(service, queue) == 1
    assert (store.run.state, store.run.tries, store.run.lease_id) == (PENDING, 1, None)
    originals.error = None
    service.continue_runs()
    assert deliver_all(service, queue) == 2
    assert store.states == {1: "READ"}


@pytest.mark.parametrize(
    "originals",
    [
        Originals(OriginalUnavailableError("gone")),
        Originals(OriginalIntegrityError("changed")),
        Originals(media_type="text/plain"),
    ],
)
def test_unreadable_document_fails_without_another_try(originals: Originals) -> None:
    service, store, queue = make_service(Tools(1), originals=originals)
    service.continue_runs()
    assert deliver_all(service, queue) == 1
    assert store.run.state is FAILED


def test_nothing_follows_when_the_document_was_deleted_meanwhile() -> None:
    service, store, queue = make_service(Tools(1, 2))
    service.continue_runs()
    service.execute(queue.jobs.pop())
    store.deleted = True
    assert deliver_all(service, queue) == 1
    assert store.run.state is READING


def test_repeated_message_does_nothing_while_the_page_is_read() -> None:
    tools = Tools(1)
    service, store, queue = make_service(tools)
    store.run = claimed(store.run)
    service.execute(ImageTextJobV1(workspace_id=CONTEXT.workspace_id, run_id=store.run.id))
    assert (tools.rendered, store.pages, queue.jobs) == ([], {}, [])


def test_message_for_another_workspace_is_rejected() -> None:
    service, store, _ = make_service(Tools(1))
    with pytest.raises(ImageTextJobUnavailableError):
        service.execute(ImageTextJobV1(workspace_id=uuid4(), run_id=store.run.id))
    assert store.run.tries == 0


def test_a_lost_message_changes_nothing() -> None:
    service, store, queue = make_service(Tools(1))
    queue.down = True
    service.continue_runs()
    service.execute(ImageTextJobV1(workspace_id=CONTEXT.workspace_id, run_id=store.run.id))
    assert store.states == {1: "PENDING"}
    assert store.run.due_at == NOW + MESSAGE_WAIT


JOB = ImageTextJobV1(workspace_id=CONTEXT.workspace_id, run_id=uuid4())


def test_task_validates_the_payload_and_never_retries() -> None:
    application = Celery("synthetic", set_as_current=False)
    executor = Mock()
    register_image_text_task(application, executor)
    task = application.tasks[READ_IMAGE_TEXT_TASK_NAME]
    task.run(payload=JOB.model_dump(mode="json"))
    executor.execute_image_text.assert_called_once_with(JOB)
    assert (task.max_retries, task.acks_late, task.ignore_result) == (0, False, True)
    with pytest.raises(InvalidImageTextPayloadError) as error:
        task.run(payload={**JOB.model_dump(mode="json"), "text": "private text"})
    assert "private text" not in str(error.value)
    assert executor.execute_image_text.call_count == 1


def test_a_lease_outlives_its_task_and_the_task_its_soft_limit() -> None:
    assert (
        IMAGE_TEXT_SOFT_TIME_LIMIT_SECONDS
        < IMAGE_TEXT_TIME_LIMIT_SECONDS
        < LEASE.total_seconds()
        < BROKER_VISIBILITY_TIMEOUT_SECONDS
    )


def test_dispatcher_publishes_only_the_identity() -> None:
    application = cast(Celery, create_autospec(Celery, instance=True))
    CeleryImageTextDispatcher(application).dispatch(JOB)
    application.send_task.assert_called_once_with(
        READ_IMAGE_TEXT_TASK_NAME,
        kwargs={
            "payload": {
                "schema_version": "image-text-job.v1",
                "workspace_id": str(JOB.workspace_id),
                "run_id": str(JOB.run_id),
            }
        },
        task_id=JOB.idempotency_key,
        queue=PROCESSING_QUEUE_NAME,
        serializer="json",
        ignore_result=True,
    )


@pytest.mark.parametrize("error", [CeleryError, KombuError, RedisError, OSError])
def test_dispatcher_hides_broker_details(error: type[Exception]) -> None:
    application = cast(Celery, create_autospec(Celery, instance=True))
    application.send_task.side_effect = error("synthetic-secret")
    with pytest.raises(ProcessingDispatchError) as raised:
        CeleryImageTextDispatcher(application).dispatch(JOB)
    assert "synthetic-secret" not in str(raised.value)


WORKER_VALUES = {
    "environment": "test",
    "processing_profile": "m0-regression",
    "redis_url": "redis://:synthetic@127.0.0.1:6379/0",
}


@pytest.fixture
def worker_module(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Import the entry point with synthetic settings instead of the environment."""
    values = settings.WorkerSettings.model_validate(WORKER_VALUES)
    monkeypatch.setattr(settings, "load_worker_settings", lambda: values)
    name = "investment_research.worker"
    monkeypatch.delitem(sys.modules, name, raising=False)
    module = importlib.import_module(name)
    monkeypatch.setitem(sys.modules, name, module)
    return module


def test_worker_knows_the_task_only_when_enabled(worker_module: ModuleType) -> None:
    off = settings.WorkerSettings.model_validate(WORKER_VALUES)
    on = off.model_copy(update={"pdf_image_text": True})
    for values, known in ((off, False), (on, True)):
        application, _ = worker_module.create_worker_application(values)
        assert (READ_IMAGE_TEXT_TASK_NAME in application.tasks) is known


def test_repair_tick_continues_the_runs(worker_module: ModuleType) -> None:
    executor = worker_module.WorkerProcessingJobExecutor(Mock())
    container = executor._container = Mock()
    executor.execute_image_text(JOB)
    container.read_image_text_service.execute.assert_called_once_with(JOB)
    executor.execute_repair()
    container.execute_outbox_repair_service.execute_repair.assert_called_once_with()
    container.read_image_text_service.continue_runs.assert_called_once_with()
    container.remove_unused_vectors_service.remove.assert_called_once_with()

    container.read_image_text_service = None
    container.remove_unused_vectors_service = None
    executor.execute_repair()
    with pytest.raises(RuntimeError, match="disabled"):
        executor.execute_image_text(JOB)


def test_image_text_needs_the_private_ocr_service() -> None:
    valid = settings.WorkerSettings.model_validate(
        {**WORKER_VALUES, "pdf_image_text": True, "ocr_endpoint_url": "http://127.0.0.1:8200"}
    )
    assert valid.pdf_image_text
    assert not settings.WorkerSettings.model_validate(WORKER_VALUES).pdf_image_text
    assert not valid.pdf_image_evidence
    evidence = {"pdf_image_evidence": True}
    assert settings.WorkerSettings.model_validate(
        {**valid.model_dump(), **evidence}
    ).pdf_image_evidence
    with pytest.raises(ValidationError, match="requires pdf_image_text"):
        settings.WorkerSettings.model_validate({**WORKER_VALUES, **evidence})
    for change in (
        {"pdf_image_text": True},
        {"ocr_endpoint_url": "http://ocr:8200"},
        {"ocr_endpoint_url": "https://127.0.0.1:8200"},
        {"ocr_endpoint_url": "http://user:pass@127.0.0.1:8200"},
        {"ocr_endpoint_url": "http://127.0.0.1:8200/path"},
    ):
        with pytest.raises(ValidationError, match="ocr_endpoint_url"):
            settings.WorkerSettings.model_validate({**WORKER_VALUES, **change})
    container = {
        "runtime_location": "container",
        "redis_url": "redis://:synthetic@redis:6379/0",
        "ocr_endpoint_url": "http://ocr:8200",
    }
    assert settings.WorkerSettings.model_validate(container).ocr_endpoint_url
    with pytest.raises(ValidationError, match="Compose ocr service"):
        settings.WorkerSettings.model_validate(
            {**container, "ocr_endpoint_url": "http://parser:8100"}
        )


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ([], '{"missing": 130}'),
        (["--apply"], '{"missing": 130, "requested": 130}'),
        (["--retry-failed"], '{"missing": 130, "reopened": 2}'),
    ],
)
def test_command_requests_documents_only_when_asked(
    arguments: list[str],
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = Mock()
    store.count_missing.return_value = 130
    store.request_missing.side_effect = [100, 30, 0]
    store.retry_failed.return_value = 2
    monkeypatch.setattr(request_image_text, "load_database_settings", Mock())
    monkeypatch.setattr(request_image_text, "create_database_engine", Mock())
    monkeypatch.setattr(request_image_text, "PostgresImageTextStore", lambda _: store)
    assert request_image_text.main(arguments) == 0
    assert capsys.readouterr().out.strip() == expected
    assert store.request_missing.called is ("--apply" in arguments)
    assert store.retry_failed.called is ("--retry-failed" in arguments)


def test_command_hides_database_details(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        request_image_text, "load_database_settings", Mock(side_effect=ValueError("secret"))
    )
    assert request_image_text.main([]) == 1
    assert "secret" not in capsys.readouterr().err
