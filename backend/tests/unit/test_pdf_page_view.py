"""Page images and marked passages with a fake PDFium in real child processes."""

import sys
import zlib
from collections import Counter
from collections.abc import Mapping
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace, TracebackType
from typing import Any, Self

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from investment_research.infrastructure.parsing import client as client_module
from investment_research.infrastructure.parsing import isolation
from investment_research.infrastructure.parsing.client import HttpDocumentParser
from investment_research.infrastructure.parsing.http_protocol import (
    PARSER_PAGE_VIEW_CONTENT_TYPE,
    PARSER_PAGE_VIEW_PATH,
    PARSER_REQUEST_METADATA_HEADER,
)
from investment_research.infrastructure.parsing.pdfium_page import encode_png
from investment_research.infrastructure.parsing.pdfium_text import (
    PageText,
    Region,
    fully_placed,
    passage_ranges,
)
from investment_research.modules.processing.contracts import (
    M1_PARSER_CONFIG_VERSION,
    ParserFailureV2,
)
from investment_research.modules.processing.page_view import (
    MAX_PASSAGE_BYTES,
    PageRegion,
    PageView,
    PageViewRequest,
)
from investment_research.modules.processing.ports import (
    DocumentParserError,
    ParserLimitExceededError,
    ParserProtocolError,
    ParserTransportError,
)
from investment_research.parser_app import create_parser_app
from investment_research.settings import ParserSettings
from tests.unit.test_pdfium_parser import install

# Pages are separated by form feeds. "@" is a character outside the visible page.
LIBRARY = """
import os, signal, time

class PdfiumError(RuntimeError):
    pass

class Text:
    def __init__(self, value): self.value = value
    def count_chars(self): return len(self.value)
    def get_text_range(self): return self.value
    def close(self): pass

class Bitmap:
    width, height, stride = 4, 2, 16
    buffer = bytes(range(12)) + b"pad!" + bytes(range(12, 24)) + b"pad!"
    def close(self): pass

class Page:
    def __init__(self, value): self.value = value
    def get_rotation(self): return 0
    def get_size(self): return (0, 0) if self.value == "flat" else (200, 100)
    def get_textpage(self): return Text(self.value)
    def close(self): pass
    def render(self, *, scale, may_draw_forms, force_bitmap_format, rev_byteorder):
        assert (scale, force_bitmap_format, rev_byteorder) == (1599.5 / 200, 2, True)
        assert not may_draw_forms
        if self.value == "crash": os.kill(os.getpid(), signal.SIGABRT)
        if self.value == "slow": time.sleep(60)
        return Bitmap()

class PdfDocument:
    def __init__(self, data):
        if data == b"damaged": raise PdfiumError("private detail")
        self.pages = data.decode().split("\\f")
        self.encrypted = data == b"encrypted"
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def __len__(self): return len(self.pages)
    def __getitem__(self, i): return Page(self.pages[i])
"""
# Every character is 5 points wide. Lines are 20 points apart from the page top.
RAW = """
import ctypes

FPDFBitmap_BGR = 2

class FS_RECTF(ctypes.Structure):
    _fields_ = [(n, ctypes.c_float) for n in ("left", "top", "right", "bottom")]

def FPDF_GetSecurityHandlerRevision(pdf): return 3 if pdf.encrypted else -1
def FPDFText_GetUnicode(text, i): return ord(text.value[i])
def FPDFText_GetFontSize(text, i): return 10.0
def FPDFText_GetCharAngle(text, i): return 0
def FPDFText_IsGenerated(text, i): return 0
def FPDFText_IsHyphen(text, i): return 0

def FPDFText_GetLooseCharBox(text, i, box):
    if text.value[i] == "@": return 0
    before = text.value[:i]
    row, column = before.count("\\n"), i - before.rfind("\\n") - 1
    box._obj.left, box._obj.right = column * 5, column * 5 + 5
    box._obj.top, box._obj.bottom = 100 - row * 20, 90 - row * 20
    return 1

def FPDF_PageToDevice(page, x0, y0, w, h, rotate, x, y, dx, dy):
    dx._obj.value, dy._obj.value = round(x / 200 * w), round((1 - y / 100) * h)
    return 1
"""


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install(tmp_path, "5.16.1")
    (tmp_path / "pypdfium2" / "__init__.py").write_text(LIBRARY)
    (tmp_path / "pypdfium2" / "raw.py").write_text(RAW)
    # Spawned children receive this search path from the parent.
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in ("pypdfium2", "pypdfium2.raw"):
        monkeypatch.delitem(sys.modules, name, raising=False)


def request(passage: bytes, original: bytes, page: int = 1) -> PageViewRequest:
    return PageViewRequest(
        page_number=page,
        max_pdf_pages=3,
        passage_bytes=len(passage),
        original_bytes=len(original),
    )


def view(original: str, passage: str, page: int = 1, timeout: int = 20) -> PageView:
    runner = isolation.IsolatedParseRunner(timeout_seconds=timeout, max_concurrent_children=1)
    body = passage.encode(), original.encode()
    return runner.view(b"".join(body), request(*body, page))


@pytest.mark.parametrize(
    ("text", "passage", "expected"),
    [
        # Another parser may join words or place breaks elsewhere.
        ("Loan repay-\nment 500", "Loanrepay- ment", [(0, 16)]),
        ("Loan repay\ufffement", "repay-\nment", [(5, 15)]),
        ("Net\x00income", "Net income", [(0, 10)]),
        ("500 1 noted", "5001", [(0, 5)]),
        # A match never cuts a longer value or drops its sign.
        ("1,500 (500) -500 $500 500% 5000", "500", []),
        ("(500) and 500", "500", [(10, 13)]),
        ("2027 500 2028 500", "500", [(5, 8), (14, 17)]),
        ("a a a", "a a", [(0, 3), (2, 5)]),
        # Different characters are never treated as equal.
        ("Loss \u2212500", "Loss -500", []),
        ("Revenue 500", "Revenue 501", []),
    ],
)
def test_passage_rule(text: str, passage: str, expected: list[tuple[int, int]]) -> None:
    assert passage_ranges(text, passage) == expected


def test_empty_passage_is_rejected() -> None:
    with pytest.raises(ValueError, match="empty"):
        passage_ranges("text", " \x00\n")


def test_a_partly_visible_passage_is_not_placed() -> None:
    box = Region(0, 0, 0.1, 0.1)
    page = PageText("a b", (0, 1, 2), {0: box}, 0, 0, Counter())
    assert fully_placed(page, 0, 2)
    assert not fully_placed(page, 0, 3)


def test_page_image_marks_each_line_of_one_match(library: None) -> None:
    result = view("other\fRevenue was\n500 million\nother", "was 500", page=2)
    assert (result.page_number, result.passage) == (2, "LOCATED")
    assert result.regions == (
        PageRegion(left=0.2, top=0, right=0.275, bottom=0.1),
        PageRegion(left=0, top=0.2, right=0.075, bottom=0.3),
    )


@pytest.mark.parametrize(
    ("text", "passage", "outcome"),
    [
        ("500 or 500", "500", "AMBIGUOUS"),
        ("Revenue 500", "Revenue 600", "NOT_FOUND"),
        ("Revenue 50@", "Revenue 50@", "NOT_FOUND"),
        (" ", "Revenue", "NOT_FOUND"),
    ],
)
def test_uncertain_passage_keeps_the_page_without_a_mark(
    library: None, text: str, passage: str, outcome: str
) -> None:
    result = view(text, passage)
    assert (result.passage, result.regions) == (outcome, ())
    assert (result.width, result.height) == (4, 2)


def test_png_contains_the_rows_without_padding() -> None:
    bitmap = SimpleNamespace(width=1, height=2, stride=4, buffer=b"abc\xffdef\xff")
    image = encode_png(bitmap)
    data = image[image.index(b"IDAT") + 4 : image.index(b"IEND") - 8]
    assert zlib.decompress(data) == b"\x00abc\x00def"
    assert image[16:26] == b"\x00\x00\x00\x01\x00\x00\x00\x02\x08\x02"


@pytest.mark.parametrize(
    ("original", "page", "error"),
    [
        ("damaged", 1, DocumentParserError),
        ("encrypted", 1, DocumentParserError),
        ("flat", 1, DocumentParserError),
        ("one page", 2, DocumentParserError),
        ("a\fb\fc\fd", 1, ParserLimitExceededError),
        ("x" * 100_001, 1, ParserLimitExceededError),
        ("crash", 1, ParserTransportError),
    ],
)
def test_failures_are_typed_and_private(
    library: None, original: str, page: int, error: type[Exception]
) -> None:
    with pytest.raises(error) as caught:
        view(original, "secret passage", page)
    assert type(caught.value) is error
    assert "private" not in str(caught.value)
    assert "secret" not in str(caught.value)


def test_a_hanging_page_ends_at_the_deadline(library: None) -> None:
    with pytest.raises(isolation.ParserExecutionTimeoutError):
        view("slow", "slow", timeout=3)


def test_child_limits_native_memory_and_rejects_a_wrong_size(
    library: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    limited: list[int] = []
    sent: list[bytes] = []
    monkeypatch.setattr(isolation, "_limit_native_memory", limited.append)
    pipe = SimpleNamespace(send_bytes=sent.append, close=lambda: None)
    metadata = request(b"text", b"text").model_dump_json()
    isolation._view_in_child(pipe, b"texttext", metadata)  # type: ignore[arg-type]
    isolation._view_in_child(pipe, b"text", metadata)  # type: ignore[arg-type]
    assert limited == [isolation.NATIVE_CHILD_BYTES] * 2
    assert [message[:1] for message in sent] == [b"S", b"F"]


@pytest.mark.parametrize(
    "change",
    [
        {"passage": "AMBIGUOUS"},
        {"regions": ()},
        {"width": 5},
        {"image_png": b"<svg onload=alert(1)>"},
        {"regions": ({"left": 0.5, "top": 0, "right": 0.5, "bottom": 1},)},
        {"regions": ({"left": 0, "top": 0, "right": 1.5, "bottom": 1},)},
        {"unknown": True},
    ],
)
def test_untrusted_view_must_be_consistent(library: None, change: dict[str, object]) -> None:
    valid = view("Revenue 500", "500").model_dump()
    assert PageView.model_validate(valid).passage == "LOCATED"
    with pytest.raises(ValidationError):
        PageView.model_validate(valid | change)


class ServiceConnection:
    """Send the real client requests to the real parser application."""

    def __init__(self, *_: object, **__: object) -> None:
        self.app = TestClient(create_parser_app(ParserSettings(max_request_bytes=2_000)))

    def request(self, method: str, path: str, *, body: bytes, headers: Mapping[str, str]) -> None:
        self.response = self.app.request(method, path, content=body, headers=dict(headers))

    def getresponse(self) -> ServiceResponse:
        return ServiceResponse(self.response)

    def close(self) -> None:
        self.app.close()


class ServiceResponse:
    def __init__(self, response: Any) -> None:
        self.status, self.headers = response.status_code, response.headers
        self.body: bytes = response.content

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, _: TracebackType | None
    ) -> None: ...

    def getheader(self, name: str, default: str | None = None) -> str | None:
        value: str | None = self.headers.get(name, default)
        return value

    def read(self, amount: int) -> bytes:
        return self.body[:amount]


def worker_client() -> HttpDocumentParser:
    return HttpDocumentParser(
        endpoint_url="http://parser:8100",
        parser_version="pypdf-7.4.2",
        parser_config_version=M1_PARSER_CONFIG_VERSION,
        timeout_seconds=30,
        max_request_bytes=2_000,
    )


def test_worker_receives_a_validated_view(library: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_module, "HTTPConnection", ServiceConnection)
    original = BytesIO("Umsatz \u20ac500".encode())
    result = worker_client().view_page(original, passage="\u20ac500", page_number=1, max_pages=3)
    assert (result.passage, len(result.regions)) == ("LOCATED", 1)
    with pytest.raises(DocumentParserError):
        worker_client().view_page(BytesIO(b"damaged"), passage="a", page_number=1, max_pages=3)
    with pytest.raises(ParserProtocolError, match="protocol limits"):
        worker_client().view_page(
            BytesIO(b"a"), passage="a" * (MAX_PASSAGE_BYTES + 1), page_number=1, max_pages=3
        )


def test_worker_rejects_another_page(library: None, monkeypatch: pytest.MonkeyPatch) -> None:
    other = view("a\fb", "b", page=2)
    monkeypatch.setattr(isolation.IsolatedParseRunner, "view", lambda *_: other)
    monkeypatch.setattr(client_module, "HTTPConnection", ServiceConnection)
    with pytest.raises(ParserProtocolError, match="requested page"):
        worker_client().view_page(BytesIO(b"a\fb"), passage="a", page_number=1, max_pages=3)


@pytest.mark.parametrize(
    ("change", "content_type", "body", "status"),
    [
        ({}, "application/pdf", b"aa", 415),
        ({"original_bytes": 2_001}, PARSER_PAGE_VIEW_CONTENT_TYPE, b"aa", 400),
        ({"max_pdf_pages": 999}, PARSER_PAGE_VIEW_CONTENT_TYPE, b"aa", 400),
        ({}, PARSER_PAGE_VIEW_CONTENT_TYPE, b"aaa", 400),
    ],
)
def test_service_rejects_invalid_requests(
    library: None, change: dict[str, int], content_type: str, body: bytes, status: int
) -> None:
    metadata = request(b"a", b"a").model_copy(update=change)
    response = post(metadata, content_type, body)
    assert response == (status, "invalid_request")


def test_service_is_unavailable_without_the_library(monkeypatch: pytest.MonkeyPatch) -> None:
    from investment_research import parser_app

    monkeypatch.setattr(parser_app, "pdfium_installed", lambda: False)
    metadata = request(b"a", b"a")
    assert post(metadata, PARSER_PAGE_VIEW_CONTENT_TYPE, b"aa") == (400, "invalid_request")


def post(metadata: PageViewRequest, content_type: str, body: bytes) -> tuple[int, str]:
    app = create_parser_app(ParserSettings(max_request_bytes=2_000))
    response = TestClient(app).post(
        PARSER_PAGE_VIEW_PATH,
        content=body,
        headers={
            "Content-Type": content_type,
            PARSER_REQUEST_METADATA_HEADER: metadata.model_dump_json(),
        },
    )
    return response.status_code, ParserFailureV2.model_validate_json(response.content).code
