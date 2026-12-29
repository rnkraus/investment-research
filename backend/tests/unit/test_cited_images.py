"""Show the stored page image of a citation only while it is complete and unchanged."""

from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import UUID

import pytest

from investment_research.infrastructure.database.session import SessionFactory
from investment_research.infrastructure.evidence.cited_images import StoredCitedImageReader
from investment_research.infrastructure.object_storage.local import LocalObjectStorage
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.documents.ports import ObjectStorageError
from investment_research.modules.evidence.application import EvidenceSpanUnavailableError
from investment_research.modules.evidence.contracts import CanonicalEvidenceSpanSource
from investment_research.modules.evidence.domain import EvidenceSpan
from investment_research.modules.evidence.page_view import (
    CitedImageReader,
    PageViewState,
    RequestPageViewService,
)
from investment_research.modules.processing.image_evidence import MarkedPageImage, image_storage_key
from investment_research.modules.processing.image_evidence_persistence import ImageEvidenceRow
from investment_research.modules.processing.page_view import PageRegion
from tests.unit.test_evidence_resolution import (
    BLOCK_ID,
    SPAN_ID,
    WORKSPACE_ID,
    make_context,
    make_service,
    make_source,
    make_span,
)
from tests.unit.test_image_reading import page_image
from tests.unit.test_page_view_service import MemoryStore, RecordingDispatcher, ineligible_sources

RUN_ID = UUID(int=700)
FIRST = "Services margin | March 2026: 75.4%"
SECOND = "Products margin | March 2026: 36.1%"
IMAGE = page_image([])
BOXES = tuple(PageRegion(left=0.5, top=top, right=0.6, bottom=top + 0.05) for top in (0.2, 0.3))


def quote(text: str, start: int) -> EvidenceSpan:
    return make_span().model_copy(
        update={
            "source_locator_kind": SourceLocatorKind.PDF_IMAGE_REGION,
            "exact_text": text,
            "text_sha256": sha256(text.encode()).hexdigest(),
            "start_character": start,
            "end_character": start + len(text),
        }
    )


def image_source(**changes: object) -> CanonicalEvidenceSpanSource:
    return make_source().model_copy(update={"span": quote(FIRST, 0), **changes})


def make_reader(
    path: Path, *, found: bool = True, stored: bytes | None = IMAGE.image_png
) -> StoredCitedImageReader:
    """Use a real object store and one synthetic row."""
    storage = LocalObjectStorage(path)
    if stored is not None:
        key = image_storage_key(WORKSPACE_ID, RUN_ID, 2)
        storage.store_immutable(make_context(), key, BytesIO(stored))
    text = f"{FIRST}\n{SECOND}"
    row = ImageEvidenceRow(
        workspace_id=WORKSPACE_ID,
        structure_block_id=BLOCK_ID,
        image_text_run_id=RUN_ID,
        page_number=2,
        marks=[
            {"start": end - 5, "end": end, "box": box.model_dump(mode="json")}
            for end, box in zip((len(FIRST), len(text)), BOXES, strict=True)
        ],
        unit_header=None,
        image_sha256=sha256(IMAGE.image_png).hexdigest(),
        image_bytes=len(IMAGE.image_png),
        image_width=IMAGE.width,
        image_height=IMAGE.height,
    )
    sessions = MagicMock()
    session = sessions.return_value.__enter__.return_value
    session.get.return_value = row if found else None
    result = session.execute.return_value
    result.tuples.return_value.one_or_none.return_value = (row, text) if found else None
    return StoredCitedImageReader(cast(SessionFactory, sessions), storage)


def test_only_the_values_of_the_cited_row_are_marked(tmp_path: Path) -> None:
    reader = make_reader(tmp_path)
    for text, start, box in ((FIRST, 0, BOXES[0]), (SECOND, len(FIRST) + 1, BOXES[1])):
        image = reader.read(make_context(), quote(text, start))
        assert image is not None
        assert (image.page_number, image.passage, image.regions) == (2, "LOCATED", (box,))
        assert image.image_png == IMAGE.image_png
    # A quote without a complete value has no place on the page.
    assert reader.read(make_context(), quote("Services margin", 0)) is None


@pytest.mark.parametrize(
    "case",
    [
        {"found": False},
        {"stored": None},
        {"stored": IMAGE.image_png + b"x"},
        {"stored": IMAGE.image_png[:-1] + b"x"},
    ],
    ids=["no-row", "no-image", "longer", "changed"],
)
def test_a_missing_or_changed_image_is_neither_shown_nor_used(
    case: dict[str, Any], tmp_path: Path
) -> None:
    reader = make_reader(tmp_path, **case)
    assert reader.read(make_context(), quote(FIRST, 0)) is None
    assert not reader.is_intact(make_context(), BLOCK_ID)


@pytest.mark.parametrize("error", [None, ObjectStorageError("down"), OSError("down")])
def test_a_storage_failure_only_leaves_the_row_out(
    error: Exception | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader = make_reader(tmp_path)
    if error is not None:
        monkeypatch.setattr(LocalObjectStorage, "open", MagicMock(side_effect=error))
    assert reader.is_intact(make_context(), BLOCK_ID) is (error is None)


def test_an_image_citation_shows_its_image_without_a_renderer(tmp_path: Path) -> None:
    store, dispatcher = MemoryStore(), RecordingDispatcher()
    spans, _ = make_service(image_source())
    service = RequestPageViewService(spans, store, dispatcher, make_reader(tmp_path))

    result = service.request(make_context(), SPAN_ID)

    assert result.state is PageViewState.READY
    assert isinstance(result.view, MarkedPageImage)
    # Nothing renders this page again, so the reader sees what the software read.
    assert not store.slots and not dispatcher.jobs


class RecordingReader:
    def __init__(self, page_number: int | None) -> None:
        self.page_number = page_number
        self.calls = 0

    def read(self, *_: object) -> MarkedPageImage | None:
        self.calls += 1
        if self.page_number is None:
            return None
        return MarkedPageImage(
            page_number=self.page_number,
            width=IMAGE.width,
            height=IMAGE.height,
            regions=BOXES,
            image_png=IMAGE.image_png,
        )


@pytest.mark.parametrize("reader", [None, RecordingReader(None), RecordingReader(3)])
def test_a_missing_or_wrong_page_keeps_the_original(reader: CitedImageReader | None) -> None:
    service = RequestPageViewService(make_service(image_source())[0], images=reader)
    result = service.request(make_context(), SPAN_ID)
    assert (result.state, result.view) == (PageViewState.UNAVAILABLE, None)


@pytest.mark.parametrize("source", ineligible_sources())
def test_a_stale_deleted_or_foreign_image_citation_is_denied(
    source: CanonicalEvidenceSpanSource | None,
) -> None:
    if source is not None:
        source = source.model_copy(
            update={
                "span": source.span.model_copy(
                    update={"source_locator_kind": SourceLocatorKind.PDF_IMAGE_REGION}
                )
            }
        )
    reader = RecordingReader(2)
    with pytest.raises(EvidenceSpanUnavailableError):
        RequestPageViewService(make_service(source)[0], images=reader).request(
            make_context(), SPAN_ID
        )
    assert reader.calls == 0
