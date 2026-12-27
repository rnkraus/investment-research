"""Authorization and failure behavior of requested and rendered page views."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from typing import Any, BinaryIO, cast
from uuid import UUID

import pytest
from pydantic import ValidationError

from investment_research.modules.documents.application import (
    OpenOriginalService,
    OriginalUnavailableError,
)
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.evidence.application import EvidenceSpanUnavailableError
from investment_research.modules.evidence.contracts import CanonicalEvidenceSpanSource
from investment_research.modules.evidence.page_view import (
    ClaimOutcome,
    PageViewDispatchError,
    PageViewJobUnavailableError,
    PageViewJobV1,
    PageViewKey,
    PageViewState,
    PageViewStoreError,
    RenderPageViewService,
    RequestPageViewService,
)
from investment_research.modules.processing.page_view import (
    MAX_PASSAGE_CHARACTERS,
    PNG_SIGNATURE,
    PageRegion,
    PageView,
)
from investment_research.modules.processing.ports import ParserTransportError
from tests.unit.test_evidence_resolution import (
    EVIDENCE_TEXT,
    FOREIGN_WORKSPACE_ID,
    OTHER_VERSION_ID,
    SPAN_ID,
    VERSION_ID,
    WORKSPACE_ID,
    RecordingEvidenceReadUnitOfWork,
    make_context,
    make_service,
    make_source,
    make_span,
)


def make_view(page_number: int = 2) -> PageView:
    """Build a located page view. Only the PNG header is real."""

    size = (100).to_bytes(4, "big") + (200).to_bytes(4, "big")
    return PageView(
        page_number=page_number,
        width=100,
        height=200,
        passage="LOCATED",
        regions=(PageRegion(left=0.1, top=0.2, right=0.5, bottom=0.25),),
        image_png=PNG_SIGNATURE + b"\x00\x00\x00\rIHDR" + size + b"\xfb\xef\xff",
    )


@dataclass
class MemoryStore:
    """Hold slots in memory and optionally fail like an unavailable Redis."""

    slots: dict[str, tuple[ClaimOutcome, PageView | None]] = field(default_factory=dict)
    full: bool = False
    broken: bool = False

    def claim(self, key: PageViewKey) -> tuple[ClaimOutcome, PageView | None]:
        if self.broken:
            raise PageViewStoreError("synthetic")
        if str(key) in self.slots:
            return self.slots[str(key)]
        if self.full:
            return ClaimOutcome.FULL, None
        self.slots[str(key)] = (ClaimOutcome.PENDING, None)
        return ClaimOutcome.CLAIMED, None

    def begin(self, key: PageViewKey) -> bool:
        return self.slots.get(str(key), (None, None))[0] is ClaimOutcome.PENDING

    def publish(self, key: PageViewKey, view: PageView) -> None:
        self.slots[str(key)] = (ClaimOutcome.READY, view)

    def fail(self, key: PageViewKey) -> None:
        self.slots[str(key)] = (ClaimOutcome.FAILED, None)

    def release(self, key: PageViewKey) -> None:
        self.slots.pop(str(key), None)


@dataclass
class RecordingDispatcher:
    """Record jobs or refuse them."""

    jobs: list[PageViewJobV1] = field(default_factory=list)
    broken: bool = False

    def dispatch(self, job: PageViewJobV1) -> None:
        if self.broken:
            raise PageViewDispatchError("synthetic")
        self.jobs.append(job)


def make_request(
    source: CanonicalEvidenceSpanSource | None,
) -> tuple[RequestPageViewService, MemoryStore, RecordingDispatcher]:
    store, dispatcher = MemoryStore(), RecordingDispatcher()
    return RequestPageViewService(make_service(source)[0], store, dispatcher), store, dispatcher


def changed_span(**changes: object) -> CanonicalEvidenceSpanSource:
    """Change one span without revalidating the synthetic snapshot."""

    return make_source().model_copy(update={"span": make_span().model_copy(update=changes)})


def ineligible_sources() -> list[Any]:
    source = make_source()
    return [
        pytest.param(None, id="unknown"),
        pytest.param(
            source.model_copy(update={"document_current_version_id": OTHER_VERSION_ID}), id="stale"
        ),
        pytest.param(
            source.model_copy(update={"document_lifecycle_state": "DELETED"}), id="deleted"
        ),
        pytest.param(changed_span(workspace_id=FOREIGN_WORKSPACE_ID), id="foreign"),
    ]


LONG_TEXT = "x" * (MAX_PASSAGE_CHARACTERS + 1)
UNSUPPORTED = [
    pytest.param(
        changed_span(
            source_locator_kind=SourceLocatorKind.TEXT_PASSAGE,
            page_number=None,
            source_start_character=0,
            source_end_character=len(EVIDENCE_TEXT),
        ),
        id="text",
    ),
    pytest.param(
        changed_span(
            exact_text=LONG_TEXT,
            end_character=len(LONG_TEXT),
            text_sha256=sha256(LONG_TEXT.encode()).hexdigest(),
        ),
        id="too-long",
    ),
]


def test_first_request_queues_ids_once_and_later_requests_serve_the_view() -> None:
    service, store, dispatcher = make_request(make_source())

    assert service.request(make_context(), SPAN_ID).state is PageViewState.PENDING
    assert service.request(make_context(), SPAN_ID).state is PageViewState.PENDING
    assert [job.model_dump(mode="json") for job in dispatcher.jobs] == [
        {
            "schema_version": "page-view-job.v1",
            "workspace_id": str(WORKSPACE_ID),
            "evidence_span_id": str(SPAN_ID),
            "idempotency_key": f"page-view-job.v1:{WORKSPACE_ID}:{SPAN_ID}",
        }
    ]

    store.publish(PageViewKey.of(make_span()), make_view())
    result = service.request(make_context(), SPAN_ID)
    assert (result.state, result.view) == (PageViewState.READY, make_view())


@pytest.mark.parametrize("source", ineligible_sources())
def test_a_stored_view_is_denied_once_its_source_is_ineligible(
    source: CanonicalEvidenceSpanSource | None,
) -> None:
    service, store, dispatcher = make_request(source)
    store.publish(PageViewKey.of(make_span()), make_view())

    with pytest.raises(EvidenceSpanUnavailableError):
        service.request(make_context(), SPAN_ID)
    assert not dispatcher.jobs


@pytest.mark.parametrize("source", UNSUPPORTED)
def test_unsupported_passages_keep_the_original(source: CanonicalEvidenceSpanSource) -> None:
    service, store, dispatcher = make_request(source)

    assert service.request(make_context(), SPAN_ID).state is PageViewState.UNAVAILABLE
    assert not store.slots and not dispatcher.jobs


def test_disabled_views_still_authorize_the_citation() -> None:
    enabled = RequestPageViewService(make_service(make_source())[0])
    assert enabled.request(make_context(), SPAN_ID).state is PageViewState.UNAVAILABLE

    with pytest.raises(EvidenceSpanUnavailableError):
        RequestPageViewService(make_service(None)[0]).request(make_context(), SPAN_ID)


def test_full_broken_failed_and_mismatched_views_are_unavailable() -> None:
    for change in ("full", "broken"):
        service, store, dispatcher = make_request(make_source())
        setattr(store, change, True)
        assert service.request(make_context(), SPAN_ID).state is PageViewState.UNAVAILABLE
        assert not dispatcher.jobs

    service, store, _ = make_request(make_source())
    key = PageViewKey.of(make_span())
    store.fail(key)
    assert service.request(make_context(), SPAN_ID).state is PageViewState.UNAVAILABLE
    store.publish(key, make_view(page_number=3))
    result = service.request(make_context(), SPAN_ID)
    assert (result.state, result.view) == (PageViewState.UNAVAILABLE, None)


def test_refused_job_frees_its_slot() -> None:
    service, store, dispatcher = make_request(make_source())
    dispatcher.broken = True

    assert service.request(make_context(), SPAN_ID).state is PageViewState.UNAVAILABLE
    assert not store.slots


def test_private_answer_queues_the_canonical_span_only_through_its_reference() -> None:
    source = make_source().model_copy(update={"linked_to_streamed_answer": False})
    spans, _ = make_service(source)
    dispatcher = RecordingDispatcher()
    service = RequestPageViewService(spans, MemoryStore(), dispatcher)
    reference = spans.issue_incognito_reference(make_context(), SPAN_ID)

    assert service.request(make_context(), reference).state is PageViewState.PENDING
    assert [job.evidence_span_id for job in dispatcher.jobs] == [SPAN_ID]
    with pytest.raises(EvidenceSpanUnavailableError):
        service.request(make_context(), SPAN_ID)


@dataclass
class RecordingRenderer:
    """Return one view after an optional side effect."""

    before: Callable[[], None] = lambda: None
    calls: list[tuple[bytes, str, int, int]] = field(default_factory=list)

    def view_page(
        self, content: BinaryIO, *, passage: str, page_number: int, max_pages: int
    ) -> PageView:
        self.calls.append((content.read(), passage, page_number, max_pages))
        self.before()
        return make_view(page_number)


@dataclass
class RecordingOriginals:
    """Open synthetic bytes and record which version was read."""

    media_type: str = "application/pdf"
    missing: bool = False
    versions: list[UUID] = field(default_factory=list)

    @contextmanager
    def open_for_processing(self, _context: object, version_id: UUID) -> Iterator[SimpleNamespace]:
        self.versions.append(version_id)
        if self.missing:
            raise OriginalUnavailableError("synthetic")
        yield SimpleNamespace(content=BytesIO(b"%PDF-synthetic"), media_type=self.media_type)


@dataclass
class Rendering:
    """One worker service with observable collaborators."""

    source: CanonicalEvidenceSpanSource | None
    store: MemoryStore = field(default_factory=MemoryStore)
    renderer: RecordingRenderer = field(default_factory=RecordingRenderer)
    originals: RecordingOriginals = field(default_factory=RecordingOriginals)

    def __post_init__(self) -> None:
        self.unit_of_work = RecordingEvidenceReadUnitOfWork(self.source)
        self.key = PageViewKey.of(make_span())

    def execute(self, workspace_id: UUID = WORKSPACE_ID) -> None:
        RenderPageViewService(
            identity_context_provider=SimpleNamespace(resolve=make_context),
            unit_of_work_factory=self.unit_of_work.open,
            originals=cast(OpenOriginalService, self.originals),
            renderer=self.renderer,
            store=self.store,
            max_pages=500,
        ).execute(PageViewJobV1.create(workspace_id=workspace_id, evidence_span_id=SPAN_ID))


def test_worker_renders_the_canonical_passage_of_a_reserved_slot() -> None:
    rendering = Rendering(make_source())
    rendering.store.claim(rendering.key)

    rendering.execute()

    assert rendering.originals.versions == [VERSION_ID]
    assert rendering.renderer.calls == [(b"%PDF-synthetic", EVIDENCE_TEXT, 2, 500)]
    assert rendering.store.claim(rendering.key) == (ClaimOutcome.READY, make_view())
    # A duplicate delivery finds a finished slot and renders nothing.
    rendering.execute()
    assert len(rendering.renderer.calls) == 1


def test_worker_skips_a_job_nobody_waits_for() -> None:
    rendering = Rendering(make_source())
    rendering.execute()
    assert not rendering.originals.versions and not rendering.store.slots


@pytest.mark.parametrize("source", [*ineligible_sources(), *UNSUPPORTED])
def test_worker_rejects_ineligible_sources_before_reading_the_original(
    source: CanonicalEvidenceSpanSource | None,
) -> None:
    rendering = Rendering(source)
    rendering.store.claim(rendering.key)

    with pytest.raises(PageViewJobUnavailableError):
        rendering.execute()
    assert not rendering.originals.versions


def test_worker_rejects_a_foreign_workspace_before_any_lookup() -> None:
    rendering = Rendering(make_source())
    with pytest.raises(PageViewJobUnavailableError):
        rendering.execute(FOREIGN_WORKSPACE_ID)
    assert not rendering.unit_of_work.reader.calls


@pytest.mark.parametrize("source", ineligible_sources())
def test_worker_discards_a_view_whose_source_changed_while_rendering(
    source: CanonicalEvidenceSpanSource | None,
) -> None:
    rendering = Rendering(make_source())
    rendering.store.claim(rendering.key)
    rendering.renderer.before = lambda: setattr(rendering.unit_of_work.reader, "result", source)

    with pytest.raises(PageViewJobUnavailableError):
        rendering.execute()
    assert len(rendering.renderer.calls) == 1
    assert not rendering.store.slots


@pytest.mark.parametrize("failure", ["parser", "original", "media-type"])
def test_worker_records_expected_failures(failure: str) -> None:
    rendering = Rendering(make_source())
    rendering.store.claim(rendering.key)

    def fail() -> None:
        raise ParserTransportError("synthetic")

    if failure == "parser":
        rendering.renderer.before = fail
    elif failure == "original":
        rendering.originals.missing = True
    else:
        rendering.originals.media_type = "text/plain"

    rendering.execute()
    assert rendering.store.claim(rendering.key) == (ClaimOutcome.FAILED, None)


def test_job_rejects_a_forged_identity_without_echoing_it() -> None:
    payload = PageViewJobV1.create(workspace_id=WORKSPACE_ID, evidence_span_id=SPAN_ID).model_dump(
        mode="json"
    )
    with pytest.raises(ValidationError) as error:
        PageViewJobV1.model_validate({**payload, "evidence_span_id": str(VERSION_ID)})
    assert str(VERSION_ID) not in str(error.value)
