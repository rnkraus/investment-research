"""Read the text in PDF images page by page, separately from the import.

The stored run owns the intent. A queue message only names it, so a lost or repeated message
changes nothing. Each message reads one page. Other jobs therefore wait for one page at most,
and an interrupted run goes on where it stopped.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Final, Literal, Protocol, Self
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from pydantic import AwareDatetime, Field, model_validator

from investment_research.modules.documents.application import (
    OriginalIntegrityError,
    OriginalUnavailableError,
)
from investment_research.modules.documents.ports import ObjectStorageError
from investment_research.modules.identity.application import IdentityContextProvider
from investment_research.modules.identity.domain import WorkspaceContext

from .image_reading import DocumentImageReader, PageReading
from .image_text import IMAGE_TEXT_PROFILE, ImageTextContract, ImageTextProfile
from .page_images import PAGE_IMAGE_PROFILE, ImageSurvey, PageImageProfile, UnreadPage
from .ports import (
    DocumentParserError,
    ParserTransportError,
    ProcessingDispatchError,
    ProcessingOriginalProvider,
)

# One page takes up to nine seconds. Pages beyond this limit stay visible as skipped.
MAX_IMAGE_PAGES: Final = 60
TRIES_PER_STEP: Final = 3
# Two pages in a row without an answer mean that a service is down, not that both are damaged.
MAX_TRIES_IN_A_ROW: Final = 2 * TRIES_PER_STEP
RETRY_DELAYS: Final = (timedelta(seconds=30), timedelta(minutes=2))
# Longer than the time limit of the task that holds the lease.
LEASE: Final = timedelta(seconds=330)
# How long a sent message may wait in the queue before it counts as lost.
MESSAGE_WAIT: Final = timedelta(minutes=5)
# Documents that were in the archive before need an explicit request.
NEW_DOCUMENT_WINDOW: Final = timedelta(days=1)
MAX_DUE_RUNS: Final = 5


class ImageTextRunState(StrEnum):
    # The pages with images are not known yet.
    PENDING = "PENDING"
    READING = "READING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class ImageTextPageState(StrEnum):
    PENDING = "PENDING"
    READ = "READ"
    FAILED = "FAILED"
    # The document has more pages with images than allowed.
    SKIPPED = "SKIPPED"


OPEN_STATES: Final = (ImageTextRunState.PENDING, ImageTextRunState.READING)


def image_text_run_id(workspace_id: UUID, document_version_id: UUID) -> UUID:
    """Give each version one run per reader and renderer. A change of either starts a new one."""
    name = f"{workspace_id}:{document_version_id}:{IMAGE_TEXT_PROFILE}:{PAGE_IMAGE_PROFILE}"
    return uuid5(NAMESPACE_URL, f"investment-research:image-text:{name}")


class ImageTextRun(ImageTextContract):
    """The progress of one PDF. It never changes the state of the import."""

    id: UUID
    workspace_id: UUID
    document_version_id: UUID
    reader: ImageTextProfile = IMAGE_TEXT_PROFILE
    renderer: PageImageProfile = PAGE_IMAGE_PROFILE
    state: ImageTextRunState = ImageTextRunState.PENDING
    # Tries since the last step that ended with a result.
    tries: int = Field(default=0, ge=0, le=MAX_TRIES_IN_A_ROW)
    # When an open run needs a message again. For a leased run this is the end of the lease.
    due_at: AwareDatetime | None
    lease_id: UUID | None = None
    created_at: AwareDatetime
    completed_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def require_consistent_state(self) -> Self:
        is_open = self.state in OPEN_STATES
        if is_open == (self.due_at is None) or is_open != (self.completed_at is None):
            raise ValueError("only an open run has a due time and no completion time")
        if self.lease_id is not None and not is_open:
            raise ValueError("only an open run can hold a lease")
        return self

    @classmethod
    def request(cls, *, workspace_id: UUID, document_version_id: UUID, now: datetime) -> Self:
        return cls(
            id=image_text_run_id(workspace_id, document_version_id),
            workspace_id=workspace_id,
            document_version_id=document_version_id,
            due_at=now,
            created_at=now,
        )

    def claim(self, lease_id: UUID, now: datetime) -> Self | None:
        """Start one step. Return nothing if the run is finished or another worker holds it."""
        if self.state not in OPEN_STATES:
            return None
        if self.lease_id is not None and self.due_at is not None and self.due_at > now:
            return None
        # Only a worker that died without an answer leaves this many tries behind.
        if self.tries >= self._allowed_tries:
            return self._close(ImageTextRunState.FAILED, now)
        return self._change(tries=self.tries + 1, lease_id=lease_id, due_at=now + LEASE)

    def after_result(self, now: datetime, *, pages_left: bool) -> Self:
        """Go on after a step with a definite result. An unreadable page is one as well."""
        if not pages_left:
            return self._close(ImageTextRunState.COMPLETED, now)
        return self._go_on(now + MESSAGE_WAIT, tries=0)

    @property
    def gives_up_step(self) -> bool:
        return self.tries % TRIES_PER_STEP == 0

    def after_no_answer(self, now: datetime, *, pages_left: bool) -> Self:
        """Try the same step later, leave out one page, or stop because a service is down."""
        if not self.gives_up_step:
            return self._change(
                lease_id=None, due_at=now + RETRY_DELAYS[self.tries % TRIES_PER_STEP - 1]
            )
        if self.tries >= self._allowed_tries:
            return self._close(ImageTextRunState.FAILED, now)
        if not pages_left:
            return self._close(ImageTextRunState.COMPLETED, now)
        return self._go_on(now + MESSAGE_WAIT, tries=self.tries)

    def fail(self, now: datetime) -> Self:
        return self._close(ImageTextRunState.FAILED, now)

    def reopen(self, now: datetime, *, surveyed: bool) -> Self:
        """Try a finished run again after the owner asked for it."""
        return self._change(
            state=ImageTextRunState.READING if surveyed else ImageTextRunState.PENDING,
            tries=0,
            due_at=now,
            completed_at=None,
        )

    @property
    def _allowed_tries(self) -> int:
        """Without the list of pages there is no other page that could prove the service works."""
        return TRIES_PER_STEP if self.state is ImageTextRunState.PENDING else MAX_TRIES_IN_A_ROW

    def _go_on(self, due_at: datetime, *, tries: int) -> Self:
        return self._change(
            state=ImageTextRunState.READING, tries=tries, lease_id=None, due_at=due_at
        )

    def _close(self, state: ImageTextRunState, now: datetime) -> Self:
        return self._change(state=state, lease_id=None, due_at=None, completed_at=now)

    def _change(self, **values: object) -> Self:
        return type(self).model_validate({**self.model_dump(), **values})


class ImageTextJobV1(ImageTextContract):
    """Name one run. Carry no text, page, storage key or authorization."""

    schema_version: Literal["image-text-job.v1"] = "image-text-job.v1"
    workspace_id: UUID
    run_id: UUID

    @property
    def idempotency_key(self) -> str:
        return f"{self.schema_version}:{self.workspace_id}:{self.run_id}"


@dataclass(frozen=True, slots=True)
class ImageTextStep:
    """The next piece of work of a claimed run. Without a page it is the search for images."""

    run: ImageTextRun
    page: UnreadPage | None


class ImageTextStore(Protocol):
    """Keep runs and pages. Every call checks workspace, current version and deletion again.

    The save methods return whether another step is waiting. They store nothing if the lease
    was lost or the document is gone.
    """

    def request_missing(
        self, context: WorkspaceContext, *, captured_since: datetime | None, now: datetime
    ) -> int:
        """Create a bounded number of runs for searchable PDFs that have none."""

    def take_due(self, context: WorkspaceContext, *, limit: int, now: datetime) -> tuple[UUID, ...]:
        """Return open runs that need a message, and wait before returning them again."""

    def claim(
        self, context: WorkspaceContext, run_id: UUID, *, lease_id: UUID, now: datetime
    ) -> ImageTextStep | None:
        """Lease the next step, if there is one."""

    def save_survey(
        self,
        context: WorkspaceContext,
        step: ImageTextStep,
        survey: ImageSurvey | None,
        *,
        now: datetime,
    ) -> bool:
        """Store the pages to read. Without a survey the document is unreadable."""

    def save_page(
        self,
        context: WorkspaceContext,
        step: ImageTextStep,
        reading: PageReading | None,
        *,
        now: datetime,
    ) -> bool:
        """Store the reading of one page. Without a reading the page is unreadable.

        Raise ObjectStorageError and store nothing if the page image cannot be kept.
        """

    def save_no_answer(
        self, context: WorkspaceContext, step: ImageTextStep, *, now: datetime
    ) -> bool:
        """Record that a service did not answer."""


class ImageTextDispatcher(Protocol):
    def dispatch(self, job: ImageTextJobV1) -> None:
        """Publish one message or raise ProcessingDispatchError."""


class ImageTextJobUnavailableError(ValueError):
    """Hide whether a message names an unknown or a foreign run."""


@dataclass(frozen=True, slots=True)
class ReadImageTextService:
    """Run one step per message, and send the messages of runs that wait."""

    identity_context_provider: IdentityContextProvider
    store: ImageTextStore
    originals: ProcessingOriginalProvider
    reader: DocumentImageReader
    dispatcher: ImageTextDispatcher
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    lease_id_factory: Callable[[], UUID] = uuid4

    def execute(self, job: ImageTextJobV1) -> None:
        """Do the next step of one run. The message is only a hint."""
        context = self.identity_context_provider.resolve()
        if job.workspace_id != context.workspace_id:
            raise ImageTextJobUnavailableError("image text run is unavailable")
        step = self.store.claim(
            context, job.run_id, lease_id=self.lease_id_factory(), now=self.clock()
        )
        if step is not None and self._run(context, step):
            self._send(context, job.run_id)

    def continue_runs(self) -> None:
        """Request new documents and send messages for new, delayed and interrupted runs."""
        context = self.identity_context_provider.resolve()
        now = self.clock()
        self.store.request_missing(context, captured_since=now - NEW_DOCUMENT_WINDOW, now=now)
        for run_id in self.store.take_due(context, limit=MAX_DUE_RUNS, now=now):
            self._send(context, run_id)

    def _run(self, context: WorkspaceContext, step: ImageTextStep) -> bool:
        survey: ImageSurvey | None = None
        reading: PageReading | None = None
        try:
            original = self._original(context, step.run.document_version_id)
            if step.page is None:
                survey = self.reader.survey(original)
            else:
                reading = self.reader.read_page(original, step.page)
        except ParserTransportError, ObjectStorageError:
            return self.store.save_no_answer(context, step, now=self.clock())
        except DocumentParserError, OriginalIntegrityError, OriginalUnavailableError:
            # The result stays empty, which marks the page or the document as unreadable.
            pass
        if step.page is None:
            return self.store.save_survey(context, step, survey, now=self.clock())
        try:
            return self.store.save_page(context, step, reading, now=self.clock())
        except ObjectStorageError:
            return self.store.save_no_answer(context, step, now=self.clock())

    def _original(self, context: WorkspaceContext, document_version_id: UUID) -> bytes:
        with self.originals.open_for_processing(context, document_version_id) as original:
            if original.media_type != "application/pdf":
                raise OriginalUnavailableError("original is not a PDF")
            return original.content.read()

    def _send(self, context: WorkspaceContext, run_id: UUID) -> None:
        try:
            self.dispatcher.dispatch(
                ImageTextJobV1(workspace_id=context.workspace_id, run_id=run_id)
            )
        except ProcessingDispatchError:
            # The stored run becomes due again.
            return
