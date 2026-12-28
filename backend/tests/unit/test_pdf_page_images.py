"""Unread images and page renderings with a fake PDFium in real child processes."""

import json
import sys
from collections import Counter
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from investment_research.infrastructure.parsing import client as client_module
from investment_research.infrastructure.parsing import isolation
from investment_research.infrastructure.parsing.http_protocol import (
    PARSER_IMAGE_SURVEY_PATH,
    PARSER_PAGE_IMAGE_PATH,
    PARSER_PAGE_VIEW_CONTENT_TYPE,
    PARSER_REQUEST_METADATA_HEADER,
)
from investment_research.infrastructure.parsing.pdfium_images import (
    Matrix,
    Picture,
    unread_regions,
    word_centers,
)
from investment_research.infrastructure.parsing.pdfium_text import PageText, Region
from investment_research.modules.processing.page_images import (
    MAX_UNREAD_REGIONS,
    ImageSurvey,
    ImageSurveyRequest,
    PageImage,
    PageImageRequest,
    UnreadPage,
)
from investment_research.modules.processing.page_view import PNG_SIGNATURE, PageRegion
from investment_research.modules.processing.ports import (
    DocumentParserError,
    ParserLimitExceededError,
    ParserProtocolError,
    ParserTransportError,
)
from investment_research.parser_app import create_parser_app
from investment_research.settings import ParserSettings
from tests.unit.test_pdf_page_view import LIBRARY, RAW, ServiceConnection, worker_client
from tests.unit.test_pdfium_parser import install

# Each page is one JSON line with its text and objects. The page is 200 by 100 points.
OBJECTS = """
class Bitmap:
    width, height, stride = 4, 2, 12
    buffer = bytes(range(24))
    def close(self): pass

class Page:
    def __init__(self, value):
        import json
        page = json.loads(value)
        self.value, self.objects = page.get("text", ""), page.get("objects", [])
    def get_rotation(self): return 0
    def get_size(self): return (200, 100)
    def get_textpage(self): return Text(self.value)
    def close(self): pass
    def render(self, *, scale, may_draw_forms, force_bitmap_format, rev_byteorder):
        assert scale in (1999.5 / 200, 1499.5 / 200)
        if self.value == "crash": os.kill(os.getpid(), signal.SIGABRT)
        if self.value == "slow": time.sleep(60)
        return Bitmap()

class PdfDocument(PdfDocument):
    def __getitem__(self, i): return Page(self.pages[i])
"""
RAW_OBJECTS = """
FPDF_PAGEOBJ_IMAGE, FPDF_PAGEOBJ_FORM = 3, 5

class FS_MATRIX(ctypes.Structure):
    _fields_ = [(n, ctypes.c_float) for n in "abcdef"]

def FPDFPage_CountObjects(page): return len(page.objects)
def FPDFPage_GetObject(page, i): return page.objects[i]
def FPDFFormObj_CountObjects(form): return len(form["objects"])
def FPDFFormObj_GetObject(form, i): return form["objects"][i]
def FPDFPageObj_GetType(item): return 5 if "objects" in item else 3 if "box" in item else 2

def FPDFPageObj_GetMatrix(item, matrix):
    for name, value in zip("abcdef", item["matrix"]): setattr(matrix._obj, name, value)
    return 1

def FPDFPageObj_GetBounds(item, *edges):
    for edge, value in zip(edges, item["box"]): edge._obj.value = value
    return 1

def FPDFImageObj_GetImagePixelSize(item, width, height):
    width._obj.value, height._obj.value = item.get("pixels", (400, 300))
    return 1

def FPDFImageObj_GetImageDataRaw(item, buffer, size):
    data = item.get("data", "").encode()
    if buffer is not None: buffer[:len(data)] = data
    return len(data)
"""


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install(tmp_path, "5.16.1")
    (tmp_path / "pypdfium2" / "__init__.py").write_text(LIBRARY + OBJECTS)
    (tmp_path / "pypdfium2" / "raw.py").write_text(RAW + RAW_OBJECTS)
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in ("pypdfium2", "pypdfium2.raw"):
        monkeypatch.delitem(sys.modules, name, raising=False)


def image(*box: float, **fields: Any) -> dict[str, Any]:
    """Place an image with its left, bottom, right and top edge in points."""
    return {"box": box or (0, 0, 100, 50)} | fields


def document(*pages: dict[str, Any]) -> bytes:
    return "\f".join(json.dumps(page) for page in pages).encode()


def runner(timeout: int = 20) -> isolation.IsolatedParseRunner:
    return isolation.IsolatedParseRunner(timeout_seconds=timeout, max_concurrent_children=1)


def survey(*pages: dict[str, Any]) -> dict[int, tuple[PageRegion, ...]]:
    body = document(*pages)
    result = runner().survey(body, ImageSurveyRequest(max_pdf_pages=20, original_bytes=len(body)))
    assert result.page_count == len(pages)
    return {page.page_number: page.regions for page in result.pages}


def region(left: float, top: float, right: float, bottom: float) -> PageRegion:
    return PageRegion(left=left, top=top, right=right, bottom=bottom)


def test_survey_returns_only_pages_with_unread_images(library: None) -> None:
    result = survey(
        {"text": "Revenue 500"},
        {"text": "Title", "objects": [image(20, 0, 120, 50)]},
        # Four words are a caption. Five are readable text over a background.
        {"text": "a b c d", "objects": [image(0, 0, 200, 100)]},
        {"text": "a b c d e", "objects": [image(0, 0, 200, 100)]},
        # Lines, tiny icons and tiny images are ignored.
        {"objects": [{}, image(0, 0, 10, 10), image(0, 0, 200, 100, pixels=(400, 49))]},
    )
    assert result == {2: (region(0.1, 0.5, 0.6, 1),), 3: (region(0, 0, 1, 1),)}


def test_survey_follows_nested_forms(library: None) -> None:
    inner = {"matrix": (0, 1, -1, 0, 50, 0), "objects": [image(0, 0, 20, 10)]}
    outer = {"matrix": (2, 0, 0, 2, 100, 20), "objects": [{}, inner]}
    # Rotated to x 40..50 and y 0..20, then doubled and moved to x 180..200 and y 20..60.
    assert survey({"objects": [outer]}) == {}
    large = outer | {"objects": [inner | {"objects": [image(0, 0, 40, 40)]}]}
    # x 10..50 and y 0..40 become x 120..200 and y 20..100.
    assert survey({"objects": [large]}) == {1: (region(0.6, 0, 1, 0.8),)}


def test_repeated_images_are_logos_and_unknown_data_is_not(library: None) -> None:
    logo = {"objects": [image(data="logo")]}
    chart = {"objects": [image(data="logo"), image(100, 50, 200, 100, data="chart")]}
    unknown = {"objects": [image()]}
    result = survey(logo, logo, chart, unknown, unknown, unknown)
    assert result == {
        3: (region(0.5, 0, 1, 0.5),),
        **dict.fromkeys((4, 5, 6), (region(0, 0.5, 0.5, 1),)),
    }
    assert set(survey(logo, logo)) == {1, 2}


def test_page_with_too_much_text_is_read_natively(library: None) -> None:
    pages: list[dict[str, Any]] = [
        {"text": "x" * 100_001, "objects": [image()]},
        {"objects": [image()]},
    ]
    assert set(survey(*pages)) == {2}


def test_strips_of_one_chart_count_together_and_regions_are_limited() -> None:
    strip = Picture(Region(0, 0, 1, 0.02), None, 0)
    assert unread_regions([[strip, strip], [strip] * 3]) == [[], [strip.box] * 3]
    large = Picture(Region(0, 0, 1, 0.5), None, 0)
    [found] = unread_regions([[strip] * MAX_UNREAD_REGIONS + [large]])
    assert (len(found), found[0]) == (MAX_UNREAD_REGIONS, large.box)


def test_words_use_visible_characters_only() -> None:
    boxes = {i: Region(i / 10, 0, (i + 1) / 10, 0.1) for i in (0, 1, 3)}
    page = PageText("ab cd", (0, 1, 2, 3, None), boxes, 0, 0, Counter())
    assert word_centers(page) == [pytest.approx((0.1, 0.05)), pytest.approx((0.35, 0.05))]


def test_matrix_applies_the_inner_one_first() -> None:
    outer, inner = Matrix(2, 0, 0, 2, 10, 0), Matrix(0, 1, -1, 0, 5, 0)
    assert outer.after(inner).point(1, 3) == outer.point(*inner.point(1, 3)) == (14, 2)


def render(body: bytes, page: int = 1, timeout: int = 20) -> PageImage:
    return runner(timeout).render(
        body,
        PageImageRequest(
            page_number=page, longest_side=1_500, max_pdf_pages=3, original_bytes=len(body)
        ),
    )


def test_page_is_rendered_in_the_requested_size(library: None) -> None:
    result = render(document({}, {"text": "Revenue"}), page=2)
    assert (result.page_number, result.longest_side) == (2, 1_500)
    assert (result.width, result.height) == (4, 2)
    assert result.image_png.startswith(PNG_SIGNATURE)


@pytest.mark.parametrize(
    ("body", "page", "error"),
    [
        (b"damaged", 1, DocumentParserError),
        (b"encrypted", 1, DocumentParserError),
        (document({}), 2, DocumentParserError),
        (document({}, {}, {}, {}), 1, ParserLimitExceededError),
        (document({"text": "crash"}), 1, ParserTransportError),
    ],
)
def test_failures_are_typed_and_private(
    library: None, body: bytes, page: int, error: type[Exception]
) -> None:
    with pytest.raises(error) as caught:
        render(body, page)
    assert type(caught.value) is error
    assert "private" not in str(caught.value)


def test_a_hanging_page_ends_at_the_deadline(library: None) -> None:
    with pytest.raises(isolation.ParserExecutionTimeoutError):
        render(document({"text": "slow"}), timeout=2)


def test_contracts_reject_inconsistent_results() -> None:
    page = UnreadPage(page_number=2, regions=(region(0, 0, 1, 1),))
    assert ImageSurvey(page_count=2, pages=(page,)).pages == (page,)
    size = b"\x00\x00\x00\rIHDR" + (4).to_bytes(4, "big") + (2).to_bytes(4, "big")
    valid: dict[str, Any] = {"page_number": 1, "longest_side": 1_500, "width": 4, "height": 2}
    assert PageImage(**valid, image_png=PNG_SIGNATURE + size).width == 4
    checks: list[Callable[[], object]] = [
        lambda: ImageSurvey(page_count=1, pages=(page,)),
        lambda: ImageSurvey(page_count=2, pages=(page, page)),
        lambda: PageImage(**valid, image_png=b"<svg>"),
        lambda: PageImage(**valid | {"width": 5}, image_png=PNG_SIGNATURE + size),
        lambda: PageImage(**valid | {"longest_side": 800}, image_png=PNG_SIGNATURE + size),
    ]
    for check in checks:
        with pytest.raises(ValidationError):
            check()


def test_worker_receives_the_survey_and_the_image(
    library: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(client_module, "HTTPConnection", ServiceConnection)
    client, body = worker_client(), document({"objects": [image()]})
    [page] = client.survey_images(BytesIO(body), max_pages=3).pages
    assert page.page_number == 1
    result = client.render_page(BytesIO(body), page_number=1, longest_side=2_000, max_pages=3)
    assert result.longest_side == 2_000
    with pytest.raises(DocumentParserError):
        client.survey_images(BytesIO(b"damaged"), max_pages=3)
    with pytest.raises(ParserProtocolError, match="protocol limits"):
        client.survey_images(BytesIO(b""), max_pages=3)


def test_worker_rejects_another_page(library: None, monkeypatch: pytest.MonkeyPatch) -> None:
    other = render(document({}, {}), page=2)
    monkeypatch.setattr(isolation.IsolatedParseRunner, "render", lambda *_: other)
    monkeypatch.setattr(client_module, "HTTPConnection", ServiceConnection)
    with pytest.raises(ParserProtocolError, match="requested page"):
        worker_client().render_page(
            BytesIO(document({}, {})), page_number=1, longest_side=1_500, max_pages=3
        )


@pytest.mark.parametrize("path", [PARSER_IMAGE_SURVEY_PATH, PARSER_PAGE_IMAGE_PATH])
def test_service_rejects_a_request_for_another_operation(library: None, path: str) -> None:
    wrong: dict[str, ImageSurveyRequest | PageImageRequest] = {
        PARSER_PAGE_IMAGE_PATH: ImageSurveyRequest(max_pdf_pages=1, original_bytes=1),
        PARSER_IMAGE_SURVEY_PATH: PageImageRequest(
            page_number=1, longest_side=2_000, max_pdf_pages=1, original_bytes=1
        ),
    }
    response = TestClient(create_parser_app(ParserSettings())).post(
        path,
        content=b"a",
        headers={
            "Content-Type": PARSER_PAGE_VIEW_CONTENT_TYPE,
            PARSER_REQUEST_METADATA_HEADER: wrong[path].model_dump_json(),
        },
    )
    assert response.status_code == 400
