"""Authorize, queue and render one marked PDF page for an existing citation.

A page view is a disposable reading aid. It is never evidence and never canonical state.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import BinaryIO, Literal, Protocol, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from investment_research.modules.documents.application import (
    OpenOriginalService,
    OriginalIntegrityError,
    OriginalUnavailableError,
)
from investment_research.modules.documents.domain import DocumentLifecycleState, SourceLocatorKind
from investment_research.modules.evidence.application import ResolveEvidenceSpanService
from investment_research.modules.evidence.domain import EvidenceSpan
from investment_research.modules.evidence.ports import EvidenceReadUnitOfWorkFactory
from investment_research.modules.identity.application import IdentityContextProvider
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.image_evidence import MarkedPageImage
from investment_research.modules.processing.page_view import (
    MAX_PASSAGE_CHARACTERS,
    PAGE_VIEW_PROFILE,
    PageView,
)
from investment_research.modules.processing.ports import DocumentParserError

_JOB_SCHEMA: Literal["page-view-job.v1"] = "page-view-job.v1"


class PageViewStoreError(RuntimeError):
    """The transient store is unavailable. Callers keep showing the original PDF."""


class PageViewDispatchError(RuntimeError):
    """The queue did not accept a page view job."""


class PageViewJobUnavailableError(ValueError):
    """Hide whether a job names an unknown, foreign, stale or deleted citation."""


class PageViewState(StrEnum):
    """What a reader can expect for one citation."""

    READY = "READY"
    PENDING = "PENDING"
    # Disabled, unsupported, failed or no free slot. The original PDF stays in place.
    UNAVAILABLE = "UNAVAILABLE"


class ClaimOutcome(StrEnum):
    """Result of asking the store for one view."""

    CLAIMED = "CLAIMED"
    PENDING = "PENDING"
    READY = "READY"
    FAILED = "FAILED"
    FULL = "FULL"


class PageViewKey(BaseModel):
    """Bind a stored view to one scope, version, citation and renderer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    workspace_id: UUID
    document_version_id: UUID
    evidence_span_id: UUID

    @classmethod
    def of(cls, span: EvidenceSpan) -> Self:
        """Take every part from canonical state, never from a job or request."""

        return cls(
            workspace_id=span.workspace_id,
            document_version_id=span.document_version_id,
            evidence_span_id=span.id,
        )

    def __str__(self) -> str:
        parts = (self.workspace_id, self.document_version_id, self.evidence_span_id)
        return ":".join((PAGE_VIEW_PROFILE, *map(str, parts)))


class PageViewJobV1(BaseModel):
    """Identify one citation. Carry no text, page, storage key or authorization."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    schema_version: Literal["page-view-job.v1"] = _JOB_SCHEMA
    workspace_id: UUID
    evidence_span_id: UUID
    idempotency_key: str = Field(min_length=1, max_length=128)

    @classmethod
    def create(cls, *, workspace_id: UUID, evidence_span_id: UUID) -> Self:
        """Create a job with its deterministic identity."""

        return cls(
            workspace_id=workspace_id,
            evidence_span_id=evidence_span_id,
            idempotency_key=f"{_JOB_SCHEMA}:{workspace_id}:{evidence_span_id}",
        )

    @model_validator(mode="after")
    def require_matching_identity(self) -> Self:
        """Reject a forged identity before application code uses it."""

        if self.idempotency_key != f"{_JOB_SCHEMA}:{self.workspace_id}:{self.evidence_span_id}":
            raise ValueError("idempotency_key does not match the page view job identity")
        return self


class PageViewStore(Protocol):
    """Hold a fixed number of short-lived views. Losing any of them is harmless."""

    def claim(self, key: PageViewKey) -> tuple[ClaimOutcome, PageView | None]:
        """Return the stored view, or reserve a slot if none exists."""

    def begin(self, key: PageViewKey) -> bool:
        """Report whether a reader still waits, and keep the slot while rendering."""

    def publish(self, key: PageViewKey, view: PageView) -> None:
        """Store the view if its slot is still reserved and the view is small enough."""

    def fail(self, key: PageViewKey) -> None:
        """Stop readers from waiting and delay the next attempt."""

    def release(self, key: PageViewKey) -> None:
        """Free a reserved slot whose job will not run."""


class PageViewDispatcher(Protocol):
    """Publish one validated job."""

    def dispatch(self, job: PageViewJobV1) -> None:
        """Raise PageViewDispatchError if the queue does not accept the job."""


class PageViewJobExecutor(Protocol):
    """Run one validated job in the trusted worker."""

    def execute_page_view(self, job: PageViewJobV1) -> None:
        """Render the view, or record that it is unavailable."""


class PageRenderer(Protocol):
    """Isolated renderer reachable only from the worker."""

    def view_page(
        self, content: BinaryIO, *, passage: str, page_number: int, max_pages: int
    ) -> PageView:
        """Return a validated page image."""


class CitedImageReader(Protocol):
    """Read the image from which a citation was read. It is a source, not a disposable view."""

    def read(self, context: WorkspaceContext, span: EvidenceSpan) -> MarkedPageImage | None:
        """Return the unchanged image with the cited values, or nothing if it is missing."""


@dataclass(frozen=True, slots=True)
class PageViewResult:
    """Outcome of one authorized request."""

    state: PageViewState
    view: PageView | MarkedPageImage | None = None


def _supported(span: EvidenceSpan) -> bool:
    return (
        span.source_locator_kind is SourceLocatorKind.PDF_PAGE
        and span.page_number is not None
        and len(span.exact_text) <= MAX_PASSAGE_CHARACTERS
    )


@dataclass(frozen=True, slots=True)
class RequestPageViewService:
    """Serve or queue a page view. Every call authorizes the citation again."""

    spans: ResolveEvidenceSpanService
    store: PageViewStore | None = None
    dispatcher: PageViewDispatcher | None = None
    images: CitedImageReader | None = None

    def request(self, context: WorkspaceContext, evidence_span_id: UUID) -> PageViewResult:
        """Raise EvidenceSpanUnavailableError for a stale, deleted or foreign citation."""

        span = self.spans.resolve(context, evidence_span_id).span
        unavailable = PageViewResult(PageViewState.UNAVAILABLE)
        if span.source_locator_kind is SourceLocatorKind.PDF_IMAGE_REGION:
            image = None if self.images is None else self.images.read(context, span)
            if image is None or image.page_number != span.page_number:
                return unavailable
            return PageViewResult(PageViewState.READY, image)
        if self.store is None or self.dispatcher is None or not _supported(span):
            return unavailable
        key = PageViewKey.of(span)
        try:
            outcome, view = self.store.claim(key)
            if outcome is ClaimOutcome.CLAIMED:
                job = PageViewJobV1.create(
                    workspace_id=context.workspace_id, evidence_span_id=span.id
                )
                try:
                    self.dispatcher.dispatch(job)
                except PageViewDispatchError:
                    self.store.release(key)
                    return unavailable
        except PageViewStoreError:
            return unavailable
        if outcome in (ClaimOutcome.CLAIMED, ClaimOutcome.PENDING):
            return PageViewResult(PageViewState.PENDING)
        if view is None or view.page_number != span.page_number:
            return unavailable
        return PageViewResult(PageViewState.READY, view)


@dataclass(frozen=True, slots=True)
class RenderPageViewService:
    """Render one queued view after authorizing it from canonical state."""

    identity_context_provider: IdentityContextProvider
    unit_of_work_factory: EvidenceReadUnitOfWorkFactory
    originals: OpenOriginalService
    renderer: PageRenderer
    store: PageViewStore
    max_pages: int

    def execute(self, job: PageViewJobV1) -> None:
        """Treat the broker message as a hint. Skip work nobody waits for."""

        context = self.identity_context_provider.resolve()
        if job.workspace_id != context.workspace_id:
            raise PageViewJobUnavailableError("page view is unavailable")
        span = self._eligible_span(context, job.evidence_span_id)
        key = PageViewKey.of(span)
        if not self.store.begin(key):
            return
        try:
            view = self._render(context, span)
        except OriginalUnavailableError, OriginalIntegrityError, DocumentParserError:
            self.store.fail(key)
            return
        # The source may have been deleted or replaced while the page was rendered.
        try:
            self._eligible_span(context, span.id)
        except PageViewJobUnavailableError:
            self.store.release(key)
            raise
        self.store.publish(key, view)

    def _render(self, context: WorkspaceContext, span: EvidenceSpan) -> PageView:
        if span.page_number is None:
            raise PageViewJobUnavailableError("page view is unavailable")
        with self.originals.open_for_processing(context, span.document_version_id) as original:
            if original.media_type != "application/pdf":
                raise OriginalUnavailableError("original is not a PDF")
            return self.renderer.view_page(
                original.content,
                passage=span.exact_text,
                page_number=span.page_number,
                max_pages=self.max_pages,
            )

    def _eligible_span(self, context: WorkspaceContext, span_id: UUID) -> EvidenceSpan:
        """Require an active, current PDF citation in the trusted workspace.

        The API has already checked who may see the citation. Private answers have no
        stored answer link, so the worker cannot repeat that part.
        """

        with self.unit_of_work_factory() as unit_of_work:
            source = unit_of_work.evidence_spans.get_span_source(context, span_id)
        if (
            source is None
            or source.span.id != span_id
            or source.span.workspace_id != context.workspace_id
            or source.document_lifecycle_state is not DocumentLifecycleState.ACTIVE
            or source.document_current_version_id != source.span.document_version_id
            or not _supported(source.span)
        ):
            raise PageViewJobUnavailableError("page view is unavailable")
        return source.span
