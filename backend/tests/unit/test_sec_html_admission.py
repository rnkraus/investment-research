"""Offline HTML transfer and isolated admission regressions."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from time import monotonic
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from investment_research.infrastructure.database.sec_capture import SecArchiveCapture
from investment_research.infrastructure.parsing import client as transport
from investment_research.infrastructure.parsing.http_protocol import (
    PARSER_REQUEST_METADATA_HEADER as HEADER,
)
from investment_research.infrastructure.parsing.sec_admission import admit_html
from investment_research.modules.processing.ports import ParserProtocolError
from investment_research.modules.sec import SecAccessError
from investment_research.modules.sec.downloads import (
    SecInvalidOriginalError,
    SecOriginalSizeError,
    SecUnsupportedFormatError,
)
from investment_research.modules.sec.html_transfer import (
    MAX_HTML,
    HtmlAdmission,
    HtmlReceipt,
    candidate,
)
from investment_research.modules.sec.sources import SecSourceClaim, SecSourceWork
from investment_research.parser_app import create_parser_app
from tests.unit.test_parser_app import make_settings
from tests.unit.test_sec_download import budget, target

SCRIPT = b'<script type="text/javascript" src="/abc/xyz"></script>'
ORIGINAL = b"<html><body><p>Revenue &amp; earnings</p>\r\n</body></html>"
TRANSFER = ORIGINAL.replace(b"\r\n", SCRIPT + b"\r\n")


def request_for(body: bytes) -> HtmlAdmission:
    return HtmlAdmission.create(body, len(ORIGINAL), 1024, 1000)


@pytest.mark.parametrize("body", [ORIGINAL, TRANSFER])
def test_exact_original_and_admission(body: bytes) -> None:
    request = request_for(body)
    original, receipt = candidate(body, request)
    assert original == ORIGINAL and receipt.original_sha256 == sha256(ORIGINAL).hexdigest()
    assert receipt == admit_html(body, request)
    assert receipt.action == ("unchanged" if body == ORIGINAL else "delivery_removed")
    with pytest.raises(SecInvalidOriginalError):
        candidate(body.lower(), request)


@pytest.mark.parametrize(
    "insert",
    [
        SCRIPT * 2,
        SCRIPT.replace(b"/abc", b"//abc"),
        SCRIPT.replace(b"xyz", b"Show.js"),
        SCRIPT.replace(b"xyz", b"x?q"),
        SCRIPT.replace(b"></", b">active</"),
        pytest.param(SCRIPT + b" " * 4096, id="outside-tail"),
        b"extra",
    ],
)
def test_unexplained_delta(insert: bytes) -> None:
    body = TRANSFER.replace(SCRIPT, insert)
    with pytest.raises(SecInvalidOriginalError):
        candidate(body, HtmlAdmission.create(body, len(ORIGINAL), 8192, 1000))


@pytest.mark.parametrize(
    "prefix",
    [
        b"<!--",
        b'<p title="',
        b"<style>",
        b'<div onclick="x">',
        b'<meta http-equiv="refresh">',
        b"<iframe>",
    ],
)
def test_active_or_inert(prefix: bytes) -> None:
    body = TRANSFER.replace(SCRIPT, prefix + SCRIPT)
    with pytest.raises(ValueError):
        admit_html(body, HtmlAdmission.create(body, len(body) - len(SCRIPT), 1024, 1000))


def test_delivery_parent_is_checked_inside_the_sec_envelope() -> None:
    header = b"<DOCUMENT><TYPE>EX-99.2\n<SEQUENCE>3\n<FILENAME>f.htm\n<TEXT>"
    trailer = b"</TEXT></DOCUMENT>"
    raw = header + TRANSFER + trailer
    expected = header + ORIGINAL + trailer
    receipt = admit_html(raw, HtmlAdmission.create(raw, len(expected), 1024, 1000))
    assert receipt.original_sha256 == sha256(expected).hexdigest()
    assert receipt.start == raw.index(SCRIPT)
    for prefix in (b"<div>", b"<!--", b'<span title="'):
        invalid = raw.replace(SCRIPT, prefix + SCRIPT)
        with pytest.raises(ValueError, match="delivery element"):
            admit_html(
                invalid, HtmlAdmission.create(invalid, len(expected) + len(prefix), 1024, 1000)
            )


def test_source_opt_in_and_limits() -> None:
    with pytest.raises(SecUnsupportedFormatError):
        SecSourceWork(uuid4(), 1, uuid4(), 0, target(0, size_bytes=10)).validate_target()
    with pytest.raises(SecAccessError, match="Inconsistent SEC original target"):
        SecSourceWork(uuid4(), 1, uuid4(), 0, target(0, size_bytes=0), True).validate_target()
    for size in (None, MAX_HTML + 1):
        with pytest.raises(SecOriginalSizeError):
            SecSourceWork(
                uuid4(), 1, uuid4(), 0, target(0, size_bytes=size), True
            ).validate_target()
    SecSourceWork(uuid4(), 1, uuid4(), 0, target(0, size_bytes=MAX_HTML), True).validate_target()


@pytest.mark.parametrize("value", ["text/html", "text/html; charset=UTF-8"])
def test_head_only_declaration(value: str) -> None:
    meta = f'<meta http-equiv="Content-Type" content="{value}">'.encode()
    body = ORIGINAL.replace(b"<body>", b"<head>" + meta + b"</head><body>")
    assert admit_html(body, HtmlAdmission.create(body, len(body), 1024, 1000)).action == "unchanged"
    for bad in (
        body.replace(meta, meta * 2),
        body.replace(meta, meta[:-1] + b' extra="1">'),
        body.replace(meta, b"").replace(b"<body>", b"<body>" + meta),
        body.replace(meta, b'<meta http-equiv="refresh" content="0">'),
        body.replace(value.encode(), b"text/html; charset=ascii"),
    ):
        with pytest.raises(ValueError):
            admit_html(bad, HtmlAdmission.create(bad, len(bad), 1024, 1000))


def test_worker_recomputes_fingerprint() -> None:
    stager = Mock()
    parser = Mock()
    allowance = budget()
    work = SecSourceWork(uuid4(), 1, uuid4(), 0, target(0, size_bytes=len(ORIGINAL)), True)
    claim = SecSourceClaim(
        uuid4(), work, 1, uuid4(), datetime.now(UTC) + timedelta(seconds=30), allowance
    )

    def stage(*args: object, **kwargs: object) -> bytes:
        allowance.charge(len(TRANSFER))
        return TRANSFER

    stager.stage_html.side_effect = stage
    receipt = candidate(TRANSFER, request_for(TRANSFER))[1]
    parser.admit.return_value = receipt.model_copy(update={"original_sha256": "a" * 64})
    capture = SecArchiveCapture(
        Mock(), Mock(), Mock(), stager=stager, admitter=parser, character_limit=1000
    )
    with pytest.raises(SecInvalidOriginalError, match="invalid HTML receipt"):
        capture._stage(claim, monotonic() + 10)
    assert allowance.charged_bytes == len(TRANSFER)


def test_worker_http_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = MagicMock()
    monkeypatch.setattr(transport, "HTTPConnection", Mock(return_value=connection))
    client = transport.HttpDocumentParser("http://parser", "pdf", "config", 30, 1024)
    request = request_for(TRANSFER)
    receipt = candidate(TRANSFER, request)[1]
    response = connection.getresponse.return_value.__enter__.return_value
    response.status = 200
    response.chunked = False
    raw = receipt.model_dump_json().encode()
    response.read.return_value = raw
    response.getheader.side_effect = lambda name, default=None: {
        "Content-Type": "application/json",
        "Content-Length": str(len(raw)),
    }.get(name, default)
    assert client.admit(TRANSFER, request, deadline=monotonic() + 10) == receipt
    assert connection.request.call_args.args == ("POST", "/internal/v3/parse")
    for raw in (
        candidate(ORIGINAL, request_for(ORIGINAL))[1].model_dump_json().encode(),
        b"{" * 4097,
        b"{}",
    ):
        response.read.return_value = raw
        with pytest.raises(ParserProtocolError):
            client.admit(TRANSFER, request, deadline=monotonic() + 10)
    assert connection.close.call_count == 4


def test_private_endpoint() -> None:
    request = request_for(TRANSFER)
    headers = {"content-type": "text/html", HEADER: request.model_dump_json()}
    with TestClient(create_parser_app(make_settings())) as client:
        for version in (1, 2):
            assert (
                client.post(
                    f"/internal/v{version}/parse", content=TRANSFER, headers=headers
                ).status_code
                == 415
            )
        path = "/internal/v3/parse"
        result = client.post(path, content=TRANSFER, headers=headers)
        assert result.status_code == 200
        assert HtmlReceipt.decode(result.content) == candidate(TRANSFER, request)[1]
        assert b"Revenue" not in result.content
        for extra in ('"operation":"admit",', '"extra":1,'):
            bad = {**headers, HEADER: "{" + extra + headers[HEADER][1:]}
            assert client.post(path, content=TRANSFER, headers=bad).status_code == 400
        assert client.post(path, content=TRANSFER[:-1], headers=headers).status_code == 400
        assert client.post(path, content=TRANSFER.lower(), headers=headers).status_code == 422
