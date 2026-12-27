"""PDFium adapter with a fake library in real child processes. No native code is loaded."""

import sys
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from investment_research.infrastructure.parsing import isolation
from investment_research.infrastructure.parsing.http_protocol import (
    PARSER_REQUEST_METADATA_HEADER,
    PARSER_V2_HTTP_PATH,
)
from investment_research.infrastructure.parsing.isolation import IsolatedParseRunner
from investment_research.infrastructure.parsing.media import parser_for_profile
from investment_research.infrastructure.parsing.pdfium import PdfiumDocumentParser
from investment_research.infrastructure.parsing.pypdf import PypdfDocumentParser
from investment_research.modules.identity.application import FixedLocalIdentityContextProvider
from investment_research.modules.processing.application import (
    M1_PROCESSING_PROFILE,
    PDFIUM_PROCESSING_PROFILE,
    ProcessingProfile,
    build_lexical_output,
    create_captured_processing_run,
)
from investment_research.modules.processing.contracts import (
    M1_PARSER_CONFIG_VERSION,
    PDFIUM_PARSER_CONFIG_VERSION,
    ParsedPdfDocument,
    ParserLimits,
    ParserMediaType,
    ParserRequestV2,
    ParserResponseV2,
)
from investment_research.modules.processing.ports import (
    DocumentParserError,
    ParserLimitExceededError,
    ParserTransportError,
)
from investment_research.parser_app import create_parser_app
from investment_research.settings import ParserSettings

LIMITS = ParserLimits(max_pages=3, max_extracted_characters=10_000)
# Pages are separated by form feeds. Control words trigger native failures.
LIBRARY = """
import os, signal

class PdfiumError(RuntimeError):
    pass

class Text:
    def __init__(self, value): self.value = value
    def count_chars(self): return len(self.value)
    def get_text_range(self): return self.value
    def close(self): pass

class Page:
    def __init__(self, value): self.value = value
    def get_rotation(self): return 0
    def get_textpage(self): return Text(self.value)
    def close(self): pass

class PdfDocument:
    def __init__(self, data):
        if data == b"abort": os.kill(os.getpid(), signal.SIGABRT)
        if data == b"damaged": raise PdfiumError("private detail")
        self.encrypted = data == b"encrypted"
        self.pages = [] if data == b"empty" else data.decode().split("\\f")
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def __len__(self): return len(self.pages)
    def __getitem__(self, i): return Page(self.pages[i])
"""
RAW = """
import ctypes

class FS_RECTF(ctypes.Structure):
    _fields_ = [(n, ctypes.c_float) for n in ("left", "top", "right", "bottom")]

def FPDF_GetSecurityHandlerRevision(pdf): return 3 if pdf.encrypted else -1
def FPDFText_GetUnicode(text, i): return ord(text.value[i])
def FPDFText_GetFontSize(text, i): return 10.0
def FPDFText_GetLooseCharBox(text, i, box): return 0
def FPDFText_IsGenerated(text, i): return 0
def FPDFText_IsHyphen(text, i): return 0
"""


def install(folder: Path, version: str) -> None:
    package = folder / "pypdfium2"
    package.mkdir()
    (package / "__init__.py").write_text(LIBRARY)
    (package / "raw.py").write_text(RAW)
    info = folder / f"pypdfium2-{version}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: pypdfium2\nVersion: {version}\n")


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install(tmp_path, "5.16.1")
    # Spawned children receive this search path from the parent.
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in ("pypdfium2", "pypdfium2.raw"):
        monkeypatch.delitem(sys.modules, name, raising=False)


def request(
    profile: ProcessingProfile = PDFIUM_PROCESSING_PROFILE,
    media_type: ParserMediaType = "application/pdf",
) -> ParserRequestV2:
    return ParserRequestV2(
        media_type=media_type,
        parser_version=profile.parser_version,
        parser_config_version=profile.parser_config_version,
        max_input_bytes=20_000,
        max_extracted_characters=LIMITS.max_extracted_characters,
        max_pdf_pages=LIMITS.max_pages if media_type == "application/pdf" else None,
    )


def runner() -> IsolatedParseRunner:
    return IsolatedParseRunner(timeout_seconds=20, max_concurrent_children=1)


def test_profiles_are_exact_and_the_default_stays_pypdf(library: None) -> None:
    pypdf = PypdfDocumentParser().parser_version
    pdfium = PdfiumDocumentParser().parser_version
    assert M1_PROCESSING_PROFILE.parser_version == pypdf
    assert PDFIUM_PROCESSING_PROFILE.parser_version == pdfium
    assert parser_for_profile(pypdf, M1_PARSER_CONFIG_VERSION) is not None
    assert parser_for_profile(pdfium, PDFIUM_PARSER_CONFIG_VERSION) is not None
    # Parser and block size belong together.
    assert parser_for_profile(pypdf, PDFIUM_PARSER_CONFIG_VERSION) is None
    assert parser_for_profile(pdfium, M1_PARSER_CONFIG_VERSION) is None


def test_other_library_version_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(tmp_path, "5.15.2")
    monkeypatch.syspath_prepend(str(tmp_path))
    assert (
        parser_for_profile(PDFIUM_PROCESSING_PROFILE.parser_version, PDFIUM_PARSER_CONFIG_VERSION)
        is None
    )
    with pytest.raises(RuntimeError, match="not installed"):
        PdfiumDocumentParser().parse(BytesIO(b"text"), limits=LIMITS)


def test_child_returns_exact_page_ranges_in_larger_blocks(library: None) -> None:
    first = "\n\n".join(f"Paragraph {i}. " + "word " * 100 for i in range(10))
    document = runner().parse(f"{first}\f \fLast\x00page".encode(), request())
    assert isinstance(document, ParsedPdfDocument)
    assert document.physical_page_count == 3
    assert [b.page_number for b in document.blocks] == [1, 1, 3]
    assert max(len(b.text) for b in document.blocks) <= 3000
    for block in document.blocks[:2]:
        assert first[block.start_character : block.end_character] == block.text

    run = create_captured_processing_run(
        context=FixedLocalIdentityContextProvider().resolve(),
        document_version_id=uuid4(),
        processing_run_id=uuid4(),
        created_at=datetime.now(UTC),
        profile=PDFIUM_PROCESSING_PROFILE,
    )
    now = run.created_at
    run = run.claim_for_processing(
        lease_id=uuid4(),
        claimed_at=now,
        lease_expires_at=now + PDFIUM_PROCESSING_PROFILE.lease_duration,
        maximum_attempts=3,
    )
    output = build_lexical_output(run=run, parsed_document=document, created_at=now)
    assert [c.text for c in output.chunks] == [b.text for b in output.blocks]
    # PostgreSQL cannot store NUL. The offsets stay the same.
    assert output.blocks[-1].text == "Last page"


def test_pasted_text_keeps_the_same_blocks_under_both_profiles(library: None) -> None:
    body = ("One.\n\n" + "word " * 900 + "\n\nTwo.").encode()
    old, new = (
        runner().parse(body, request(profile, "text/plain"))
        for profile in (M1_PROCESSING_PROFILE, PDFIUM_PROCESSING_PROFILE)
    )
    assert old == new


@pytest.mark.parametrize(
    ("body", "error"),
    [
        (b"damaged", DocumentParserError),
        (b"encrypted", DocumentParserError),
        (b"empty", DocumentParserError),
        (b" \f ", DocumentParserError),
        (b"a\fb\fc\fd", ParserLimitExceededError),
        (b"x" * 10_001, ParserLimitExceededError),
        (b"x" * 6_000 + b"\f" + b"x" * 6_000, ParserLimitExceededError),
        (b"abort", ParserTransportError),
    ],
)
def test_failures_are_typed_and_the_next_document_still_works(
    library: None, body: bytes, error: type[Exception]
) -> None:
    active = runner()
    with pytest.raises(error) as caught:
        active.parse(body, request())
    assert type(caught.value) is error
    assert "private" not in str(caught.value)
    assert active.parse(b"next", request()).blocks[0].text == "next"


def test_only_pdfium_children_get_the_native_memory_limit(
    library: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    limited = []
    monkeypatch.setattr(isolation, "_limit_native_memory", lambda: limited.append(True))

    class Pipe:
        def send_bytes(self, data: bytes) -> None:
            assert data[:1] == isolation.SUCCESS_PREFIX

        def close(self) -> None:
            pass

    for profile, expected in ((M1_PROCESSING_PROFILE, 0), (PDFIUM_PROCESSING_PROFILE, 1)):
        metadata = request(profile, "text/plain").model_dump_json()
        isolation._parse_in_child(Pipe(), b"text", metadata)  # type: ignore[arg-type]
        assert len(limited) == expected


def post(app_request: ParserRequestV2) -> tuple[int, bytes]:
    settings = ParserSettings(max_request_bytes=20_000)
    response = TestClient(create_parser_app(settings)).post(
        PARSER_V2_HTTP_PATH,
        content=b"Revenue 500",
        headers={
            "Content-Type": app_request.media_type,
            PARSER_REQUEST_METADATA_HEADER: app_request.model_dump_json(),
        },
    )
    return response.status_code, response.content


def test_service_parses_with_the_recorded_profile(library: None) -> None:
    status, content = post(request())
    result = ParserResponseV2.model_validate_json(content)
    assert status == 200
    assert result.parser_version == PDFIUM_PROCESSING_PROFILE.parser_version
    assert result.parser_config_version == PDFIUM_PARSER_CONFIG_VERSION
    assert result.document.blocks[0].text == "Revenue 500"


def test_service_rejects_pdfium_while_the_library_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from investment_research.infrastructure.parsing import media

    monkeypatch.setattr(media, "pdfium_installed", lambda: False)
    status, content = post(request())
    assert status == 400
    assert b"invalid_request" in content
