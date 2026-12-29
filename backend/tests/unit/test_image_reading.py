"""OCR service with a fake RapidOCR in real child processes, and the reading of one PDF."""

import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, BinaryIO

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from investment_research.infrastructure.parsing import client as client_module
from investment_research.infrastructure.parsing.http_protocol import (
    OCR_HTTP_PATH,
    PARSER_HEALTH_PATH,
    PARSER_PAGE_VIEW_CONTENT_TYPE,
    PARSER_REQUEST_METADATA_HEADER,
)
from investment_research.infrastructure.parsing.ocr_client import HttpImageReader
from investment_research.modules.processing.image_reading import DocumentImageReader
from investment_research.modules.processing.image_text import (
    MAX_LINE_CHARACTERS,
    MAX_LINE_SIGNS,
    MAX_OCR_LINES,
    MAX_PAGE_CHARACTERS,
    OcrLine,
    OcrPage,
    OcrRequest,
)
from investment_research.modules.processing.page_images import (
    ImageSurvey,
    PageImage,
    PageImageSide,
    UnreadPage,
)
from investment_research.modules.processing.page_view import PNG_SIGNATURE, PageRegion
from investment_research.modules.processing.ports import (
    DocumentParserError,
    ParserLimitExceededError,
    ParserProtocolError,
    ParserTransportError,
)
from investment_research.ocr_app import create_ocr_app
from investment_research.settings import OcrSettings, load_ocr_settings
from tests.unit.test_pdf_page_view import ServiceConnection

WIDTH, HEIGHT = 400, 200
# The fake image holds its result as JSON behind the PNG header.
RAPIDOCR = """
import json, os, signal, time
from types import SimpleNamespace

class RapidOCR:
    def __init__(self, params):
        assert params["EngineConfig.onnxruntime.intra_op_num_threads"] == 1

    def __call__(self, image):
        found = json.loads(image[24:])
        if found == "crash": os.kill(os.getpid(), signal.SIGABRT)
        if found == "slow": time.sleep(60)
        if found == "error": raise RuntimeError("private detail")
        if not found: return SimpleNamespace(boxes=None, txts=None)
        return SimpleNamespace(boxes=[box for box, _ in found], txts=[text for _, text in found])
"""
CV2 = """
IMREAD_GRAYSCALE = THRESH_BINARY_INV = THRESH_OTSU = 0

class Gray:
    def __init__(self, shape): self.shape = shape
    def __getitem__(self, area): return Gray(tuple(part.stop - part.start for part in area))
    def mean(self): return 0

def imdecode(data, mode):
    if data.endswith(b'"damaged"'): return None
    return Gray((int.from_bytes(data[20:24], "big"), int.from_bytes(data[16:20], "big")))

def threshold(crop, *_): return None, crop

def connectedComponentsWithStats(ink):
    height, width = ink.shape
    # The first entry is the background. A wide line has many signs.
    return 0, None, [(0, 0, 0, 0, 0)] + [(1, 2, 3, 4, 9)] * (999 if width > 300 else 1), None
"""


def install(folder: Path, monkeypatch: pytest.MonkeyPatch, version: str = "3.10.1") -> None:
    (folder / "rapidocr.py").write_text(RAPIDOCR)
    (folder / "cv2.py").write_text(CV2)
    (folder / "numpy.py").write_text("def frombuffer(data, dtype): return data\n")
    info = folder / f"rapidocr-{version}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: rapidocr\nVersion: {version}\n")
    # Spawned children receive this search path from the parent.
    monkeypatch.syspath_prepend(str(folder))


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install(tmp_path, monkeypatch)


def png(content: object, width: int = WIDTH, height: int = HEIGHT) -> bytes:
    size = width.to_bytes(4, "big") + height.to_bytes(4, "big")
    return PNG_SIGNATURE + b"\x00\x00\x00\rIHDR" + size + json.dumps(content).encode()


def box(left: float, top: float, right: float, bottom: float) -> list[list[float]]:
    """Return the four corners as the tool does."""
    return [[left, top], [right, top], [right, bottom], [left, bottom]]


def page_image(content: object, side: PageImageSide = 1_500) -> PageImage:
    return PageImage(
        page_number=1, longest_side=side, width=WIDTH, height=HEIGHT, image_png=png(content)
    )


class OcrConnection(ServiceConnection):
    """Send the real client requests to the real OCR application."""

    timeout = 20

    def __init__(self, *_: object, **__: object) -> None:
        self.app = TestClient(create_ocr_app(OcrSettings(child_timeout_seconds=self.timeout)))


@pytest.fixture
def service(library: None, monkeypatch: pytest.MonkeyPatch) -> HttpImageReader:
    monkeypatch.setattr(client_module, "HTTPConnection", OcrConnection)
    return HttpImageReader(endpoint_url="http://ocr:8200", timeout_seconds=30)


def test_worker_receives_lines_with_boxes_and_signs(service: HttpImageReader) -> None:
    result = service.read(
        page_image(
            [
                (box(40, 20, 120, 40), "Revenue"),
                (box(200, 20, 240, 40), "500"),
                # OCR boxes may lie slightly outside the image or have no area.
                (box(-4, 100, 404, 210), "12 % of sales"),
                (box(10, 10, 10, 30), "|"),
                (box(10, 50, 30, 60), " "),
            ]
        )
    )
    assert (result.width, result.height) == (WIDTH, HEIGHT)
    assert [line.text for line in result.lines] == ["Revenue", "500", "12 % of sales"]
    words, number, wide = result.lines
    assert words.box == PageRegion(left=0.1, top=0.1, right=0.3, bottom=0.2)
    assert (words.signs, number.signs) == ((), ((1, 2, 4, 6),))
    assert wide.box == PageRegion(left=0, top=0.5, right=1, bottom=1)
    assert len(wide.signs) == MAX_LINE_SIGNS


def test_image_without_text_is_an_empty_page(service: HttpImageReader) -> None:
    assert service.read(page_image([])).lines == ()


@pytest.mark.parametrize(
    ("content", "error"),
    [
        ("damaged", DocumentParserError),
        ([(box(0, 0, 9, 9), "x" * (MAX_LINE_CHARACTERS + 1))], ParserLimitExceededError),
        ([(box(0, 0, 9, 9), "x")] * (MAX_OCR_LINES + 1), ParserLimitExceededError),
        ("crash", ParserTransportError),
        ("error", ParserTransportError),
    ],
)
def test_failures_are_typed_and_private(
    service: HttpImageReader, content: object, error: type[Exception]
) -> None:
    with pytest.raises(error) as caught:
        service.read(page_image(content))
    assert type(caught.value) is error
    assert "private" not in str(caught.value)


def test_a_hanging_image_ends_at_the_deadline(
    service: HttpImageReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(OcrConnection, "timeout", 2)
    with pytest.raises(ParserTransportError, match="deadline"):
        service.read(page_image("slow"))


def test_response_for_another_image_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    class Response:
        status = 200

        def __init__(self, page: OcrPage) -> None:
            self.body = page.model_dump_json().encode()

        def __enter__(self) -> Response:
            return self

        def __exit__(self, *_: object) -> None: ...

        def getheader(self, name: str, default: str | None = None) -> str | None:
            return "application/json" if name == "Content-Type" else default

        def read(self, _: int) -> bytes:
            return self.body

    class Connection:
        def __init__(self, *_: object, **__: object) -> None: ...

        def request(self, *_: object, body: bytes, headers: Mapping[str, str]) -> None:
            # Only the image leaves the worker.
            assert body.startswith(PNG_SIGNATURE)
            assert set(headers) == {"Accept", "Content-Type", PARSER_REQUEST_METADATA_HEADER}

        def getresponse(self) -> Response:
            return Response(OcrPage(width=WIDTH + 1, height=HEIGHT, lines=()))

        def close(self) -> None: ...

    monkeypatch.setattr(client_module, "HTTPConnection", Connection)
    with pytest.raises(ParserProtocolError, match="requested image"):
        HttpImageReader("http://ocr:8200", 5).read(page_image([]))


@pytest.mark.parametrize(
    ("change", "content_type", "extra", "status"),
    [
        ({}, "image/png", b"", 415),
        ({}, PARSER_PAGE_VIEW_CONTENT_TYPE, b"x", 400),
        ({"width": 2_001}, PARSER_PAGE_VIEW_CONTENT_TYPE, b"", 400),
        ({"profile": "other"}, PARSER_PAGE_VIEW_CONTENT_TYPE, b"", 400),
        # The header of the image must match before a library decodes it.
        ({"width": WIDTH - 1}, PARSER_PAGE_VIEW_CONTENT_TYPE, b"", 422),
    ],
)
def test_service_rejects_invalid_requests(
    library: None, change: dict[str, Any], content_type: str, extra: bytes, status: int
) -> None:
    assert post(png([]), change, content_type, extra) == status


def post(image: bytes, change: dict[str, Any], content_type: str, extra: bytes = b"") -> int:
    metadata = OcrRequest(width=WIDTH, height=HEIGHT, image_bytes=len(image))
    app = TestClient(create_ocr_app(OcrSettings()))
    assert app.get(PARSER_HEALTH_PATH).text == "ok"
    return app.post(
        OCR_HTTP_PATH,
        content=image + extra,
        headers={
            "Content-Type": content_type,
            PARSER_REQUEST_METADATA_HEADER: metadata.model_copy(update=change).model_dump_json(),
        },
    ).status_code


def test_service_is_unavailable_without_the_exact_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert post(png([]), {}, PARSER_PAGE_VIEW_CONTENT_TYPE) == 400
    install(tmp_path, monkeypatch, version="3.9.0")
    assert post(png([]), {}, PARSER_PAGE_VIEW_CONTENT_TYPE) == 400
    assert "rapidocr" not in sys.modules


@pytest.mark.parametrize("url", ["https://ocr", "http://user:pass@ocr", "http://ocr/path"])
def test_client_accepts_only_a_plain_private_origin(url: str) -> None:
    with pytest.raises(ValueError, match="credential-free"):
        HttpImageReader(url, 5)


def test_settings_load_only_non_secret_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INVESTMENT_RESEARCH_RUNTIME_LOCATION", "container")
    monkeypatch.setenv("INVESTMENT_RESEARCH_OCR_HOST", "0.0.0.0")
    monkeypatch.setenv("INVESTMENT_RESEARCH_OCR_PORT", "8201")
    monkeypatch.setenv("INVESTMENT_RESEARCH_OCR_CHILD_TIMEOUT_SECONDS", "50")
    settings = load_ocr_settings()
    assert (settings.ocr_host, settings.ocr_port) == ("0.0.0.0", 8201)
    assert settings.child_timeout_seconds == 50
    monkeypatch.setenv("INVESTMENT_RESEARCH_OPENAI_API_KEY", "synthetic-value")
    with pytest.raises(ValueError, match="INVESTMENT_RESEARCH_OPENAI_API_KEY") as error:
        load_ocr_settings()
    assert "synthetic-value" not in str(error.value)
    with pytest.raises(ValidationError, match="ocr_host"):
        OcrSettings(ocr_host="0.0.0.0")


class Tools:
    """Both isolated services. Each page image names its page in the first line."""

    def __init__(self, *pages: int, failing: Mapping[int, Exception] | None = None) -> None:
        self.pages, self.failing = pages, failing or {}
        self.rendered: list[tuple[int, int]] = []

    def survey_images(self, content: BinaryIO, *, max_pages: int) -> ImageSurvey:
        assert (content.read(), max_pages) == (b"%PDF", 250)
        everything = PageRegion(left=0, top=0, right=1, bottom=1)
        return ImageSurvey(
            page_count=max_pages,
            pages=tuple(UnreadPage(page_number=n, regions=(everything,)) for n in self.pages),
        )

    def render_page(
        self, content: BinaryIO, *, page_number: int, longest_side: PageImageSide, max_pages: int
    ) -> PageImage:
        assert (content.read(), max_pages) == (b"%PDF", 250)
        self.rendered.append((page_number, longest_side))
        if page_number in self.failing:
            raise self.failing[page_number]
        return page_image([], longest_side).model_copy(update={"page_number": page_number})

    def read(self, image: PageImage) -> OcrPage:
        # The smaller size misreads the second number.
        text = "Sites 12 and 34" if image.longest_side == 2_000 else "Sites 12 and 84"
        line = OcrLine(text=text, box=PageRegion(left=0.1, top=0.1, right=0.4, bottom=0.2))
        return OcrPage(width=image.width, height=image.height, lines=(line,))


def test_page_is_read_in_both_sizes() -> None:
    tools = Tools(2, 5)
    reader = DocumentImageReader(tools, tools, 250)
    pages = reader.survey(b"%PDF").pages
    assert [page.page_number for page in pages] == [2, 5]
    text, image = reader.read_page(b"%PDF", pages[1])
    assert text.text == "Sites 12 and [?]"
    # The image that is kept must fit the page view.
    assert (image.page_number, image.longest_side) == (5, 1_500)
    assert tools.rendered == [(5, 2_000), (5, 1_500)]


def test_unreadable_page_needs_no_second_size() -> None:
    tools = Tools(1, failing={1: DocumentParserError()})
    reader = DocumentImageReader(tools, tools, 250)
    with pytest.raises(DocumentParserError):
        reader.read_page(b"%PDF", reader.survey(b"%PDF").pages[0])
    assert tools.rendered == [(1, 2_000)]


@pytest.mark.parametrize("text", ["a\x00b", ""])
def test_text_that_cannot_be_stored_is_rejected(text: str) -> None:
    with pytest.raises(ValidationError):
        OcrLine(text=text, box=PageRegion(left=0, top=0, right=1, bottom=1))


def test_page_with_too_much_text_is_rejected() -> None:
    line = OcrLine(text="x" * MAX_LINE_CHARACTERS, box=PageRegion(left=0, top=0, right=1, bottom=1))
    count = MAX_PAGE_CHARACTERS // MAX_LINE_CHARACTERS
    assert len(OcrPage(width=1, height=1, lines=(line,) * count).lines) == count
    with pytest.raises(ValidationError):
        OcrPage(width=1, height=1, lines=(line,) * (count + 1))
