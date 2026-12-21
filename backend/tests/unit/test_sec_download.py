"""Exercise original downloads with in-memory HTTP and synthetic time and Redis."""

from hashlib import sha256
from io import BytesIO
from unittest.mock import Mock

import pytest

from investment_research.infrastructure import sec, sec_download
from investment_research.infrastructure.sec_download import SecOriginalDownloader
from investment_research.modules.sec import (
    SecAccessError,
    SecDeadlineError,
    SecHttpError,
    SecRateLimitedError,
)
from investment_research.modules.sec.contracts import SecResolvedDocument
from investment_research.modules.sec.downloads import (
    SecInvalidOriginalError,
    SecOriginalSizeError,
    SecTransferBudget,
    SecTransferMetrics,
    SecUnsupportedFormatError,
)
from investment_research.settings_models import SecClientSettings
from tests.unit.test_sec_filing_index import FILING
from tests.unit.test_sec_filing_service import DOCS
from tests.unit.test_sec_http import CONTACT, respond
from tests.unit.test_sec_retries import Scenario

PDF = b"%PDF-1.7\nsynthetic\x00\n%%EOF\n"
TYPE = b"Content-Type: application/pdf\r\n"


def target(index: int = 2, /, **changes: object) -> SecResolvedDocument:
    doc = DOCS[index].model_copy(update={"size_bytes": None, **changes})
    return SecResolvedDocument(filing=FILING, document=doc)


def budget(size: int = 1024) -> SecTransferBudget:
    return SecTransferBudget(reserved_bytes=size, upload_limit=size, parser_limit=size)


def response(body: bytes = PDF, headers: bytes = TYPE, status: int = 200) -> Mock:
    conn = Mock()
    respond(conn, body, headers, status)
    return conn


@pytest.fixture
def case(monkeypatch: pytest.MonkeyPatch) -> Scenario:
    scenario = Scenario(monkeypatch)
    monkeypatch.setattr(sec_download, "monotonic", lambda: scenario.now)
    return scenario


def downloader(case: Scenario) -> SecOriginalDownloader:
    return SecOriginalDownloader(SecClientSettings(contact_email=CONTACT), redis=case.redis)


def test_scoped_path_exact_bytes_digest_and_cleanup(case: Scenario) -> None:
    conn = response(headers=TYPE + f"Content-Length: {len(PDF)}\r\n".encode())
    case.factory.return_value = conn
    allowance = budget(len(PDF))
    resolved = target(archive_cik="0000000043", size_bytes=len(PDF))
    with downloader(case).download_pdf(
        resolved, budget=allowance, execution_deadline=4
    ) as original:
        assert original.stream.read() == PDF
        assert original.sha256 == sha256(PDF).hexdigest()
        assert original.size_bytes == allowance.charged_bytes == len(PDF)
        conn.close.assert_called_once()
    assert original.stream.closed
    case.factory.assert_called_once_with("www.sec.gov", timeout=4)
    conn.request.assert_called_once_with(
        "GET",
        "/Archives/edgar/data/43/000000007726000001/letter.pdf",
        headers={
            "User-Agent": f"Investment Research {CONTACT}",
            "Accept": "application/pdf",
            "Accept-Encoding": "identity",
        },
    )
    case.reserve.assert_called_once()


@pytest.mark.parametrize(
    "changes",
    [
        {"filename": "../escape.pdf"},
        {"filename": "https://other.invalid/file.pdf"},
        {"filename": "viewer.pdf?doc=a"},
        {"accession_number": "0000000011-26-000001"},
        {"archive_cik": "../42"},
        {"cik": "0000000044"},
        {"document_type": "6-K"},
        {"size_bytes": 0},
    ],
)
def test_bad_target_never_contacts_provider(case: Scenario, changes: dict[str, object]) -> None:
    with (
        pytest.raises(SecAccessError),
        downloader(case).download_pdf(target(**changes), budget=budget(), execution_deadline=30),
    ):
        pytest.fail("unexpected download")
    case.reserve.assert_not_called()
    case.factory.assert_not_called()


def test_html_stage_charges_entire_transfer(case: Scenario) -> None:
    body = b'<html><body>Text<script src="/abc/xyz"></script></body></html>'
    case.factory.return_value = response(body, b"Content-Type: text/html; charset=utf-8\r\n")
    allowance = budget()
    assert (
        downloader(case).stage_html(
            target(0, size_bytes=30), budget=allowance, execution_deadline=30
        )
        == body
    )
    assert allowance.charged_bytes == len(body)


def test_product_rejects_html_before_admission_and_diagnostic_discards_it(
    case: Scenario,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stage = Mock()
    monkeypatch.setattr(sec_download, "TemporaryFile", stage)
    client = downloader(case)
    with (
        pytest.raises(SecUnsupportedFormatError),
        client.download_pdf(target(0), budget=budget(), execution_deadline=30),
    ):
        pytest.fail("unexpected HTML import")
    with pytest.raises(SecUnsupportedFormatError):
        client.diagnose_html(target(), budget=budget(), execution_deadline=30)
    case.reserve.assert_not_called()
    body = b"<html>diagnostic only</html>"
    case.factory.return_value = response(body, b"Content-Type: text/html; charset=utf-8\r\n")
    metrics = client.diagnose_html(target(0), budget=budget(), execution_deadline=30)
    assert metrics == SecTransferMetrics(200, "text/html", len(body), 0)
    stage.assert_not_called()
    case.factory.return_value.close.assert_called_once()


@pytest.mark.parametrize(
    "body,headers",
    [
        (b"", TYPE),
        (b"<html>provider error</html>", TYPE),
        (PDF, b"Content-Type: text/html\r\n"),
        (PDF, TYPE + b"Content-Encoding: gzip\r\n"),
        (PDF, TYPE + TYPE),
        (PDF, TYPE + b"Content-Range: bytes 0-5/6\r\n"),
        (PDF, TYPE + b"Content-Length: invalid\r\n"),
        (PDF, TYPE + b"Content-Length: 8\r\nContent-Length: 9\r\n"),
        (PDF, TYPE + b"Transfer-Encoding: chunked\r\nContent-Length: 8\r\n"),
    ],
)
def test_rejected_original_is_closed(
    case: Scenario, monkeypatch: pytest.MonkeyPatch, body: bytes, headers: bytes
) -> None:
    stage = BytesIO()
    monkeypatch.setattr(sec_download, "TemporaryFile", Mock(return_value=stage))
    case.factory.return_value = response(body, headers)
    with (
        pytest.raises(SecInvalidOriginalError),
        downloader(case).download_pdf(target(), budget=budget(), execution_deadline=30),
    ):
        pytest.fail("unexpected original")
    assert stage.closed
    case.factory.return_value.close.assert_called_once()


@pytest.mark.parametrize("limit", [0, -1, 11, True])
def test_reservations_cannot_exceed_parser_or_upload_limit(limit: int) -> None:
    for upload, parser in ((10, 20), (20, 10)):
        with pytest.raises(SecOriginalSizeError):
            SecTransferBudget(reserved_bytes=limit, upload_limit=upload, parser_limit=parser)


def test_known_oversize_stops_before_admission(case: Scenario) -> None:
    with (
        pytest.raises(SecOriginalSizeError),
        downloader(case).download_pdf(
            target(size_bytes=11), budget=budget(10), execution_deadline=30
        ),
    ):
        pytest.fail("oversized")
    case.factory.assert_not_called()
    case.reserve.assert_not_called()


@pytest.mark.parametrize("headers,charged", [(TYPE, 12), (TYPE + b"Content-Length: 99\r\n", 0)])
def test_stream_and_header_caps(case: Scenario, headers: bytes, charged: int) -> None:
    allowance = budget(12)
    case.factory.return_value = response(headers=headers)
    with (
        pytest.raises(SecOriginalSizeError),
        downloader(case).download_pdf(target(), budget=allowance, execution_deadline=30),
    ):
        pytest.fail("oversized")
    assert allowance.charged_bytes == charged


@pytest.mark.parametrize("headers", [TYPE, TYPE + b"Content-Length: 26\r\n"])
def test_verify_index_size(case: Scenario, headers: bytes) -> None:
    case.factory.return_value = response(headers=headers)
    with (
        pytest.raises(SecInvalidOriginalError),
        downloader(case).download_pdf(
            target(size_bytes=50), budget=budget(), execution_deadline=30
        ),
    ):
        pytest.fail("mismatched size")


@pytest.mark.parametrize("sufficient", [True, False])
def test_retry_charges_partial_bytes_and_resets_staging(case: Scenario, sufficient: bool) -> None:
    partial = b"partial"
    first = response(partial, TYPE + f"Content-Length: {len(PDF)}\r\n".encode())
    second = response() if sufficient else Mock()
    case.factory.side_effect = [first, second]
    allowance = budget(len(PDF) + len(partial) + (1 if sufficient else -1))
    transfer = downloader(case).download_pdf(
        target(size_bytes=len(PDF)), budget=allowance, execution_deadline=30
    )
    if sufficient:
        with transfer as original:
            assert original.stream.read() == PDF
            assert original.sha256 == sha256(PDF).hexdigest()
        assert allowance.charged_bytes == len(PDF) + len(partial)
        assert case.reserve.call_count == 2
        second.close.assert_called_once()
    else:
        with pytest.raises(SecOriginalSizeError), transfer:
            pytest.fail("no capacity for retry")
        assert allowance.charged_bytes == len(partial)
        case.reserve.assert_called_once()
    first.close.assert_called_once()


@pytest.mark.parametrize("status", [302, 403, 429])
def test_no_redirect_or_cooldown_bypass(case: Scenario, status: int) -> None:
    case.factory.return_value = response(
        b"ignored", b"Location: https://other.invalid/\r\n", status
    )
    with (
        pytest.raises(SecHttpError) as error,
        downloader(case).download_pdf(target(), budget=budget(), execution_deadline=30),
    ):
        pytest.fail("unexpected original")
    assert error.value.status == status
    case.factory.assert_called_once()
    if status == 429:
        assert case.extend.call_args.args[-1] == "600000"


def test_admission_fails_closed(case: Scenario) -> None:
    case.reserve.return_value = 9000
    with (
        pytest.raises(SecRateLimitedError),
        downloader(case).download_pdf(target(), budget=budget(), execution_deadline=30),
    ):
        pytest.fail("cooldown")
    with (
        pytest.raises(sec.SecAdmissionError),
        SecOriginalDownloader(SecClientSettings(contact_email=CONTACT)).download_pdf(
            target(), budget=budget(), execution_deadline=30
        ),
    ):
        pytest.fail("missing Redis")
    case.factory.assert_not_called()


@pytest.mark.parametrize("until,elapsed", [(60, 30), (2, 2)])
def test_late_bytes_are_charged_but_not_delivered(case: Scenario, until: int, elapsed: int) -> None:
    conn = response()
    case.factory.return_value = conn
    http = conn.getresponse.return_value
    read = http.read1

    def slow(amount: int) -> bytes:
        case.now += elapsed
        result = read(amount)
        assert isinstance(result, bytes)
        return result

    http.read1 = slow
    allowance = budget()
    with (
        pytest.raises(SecDeadlineError),
        downloader(case).download_pdf(target(), budget=allowance, execution_deadline=until),
    ):
        pytest.fail("late response")
    assert allowance.charged_bytes == len(PDF)
    conn.close.assert_called_once()


def test_chunked_pdf_is_closed_on_consumer_failure(case: Scenario) -> None:
    data = PDF + b"x" * 70000
    body = f"{len(data):x}\r\n".encode() + data + b"\r\n0\r\n\r\n"
    case.factory.return_value = response(body, TYPE + b"Transfer-Encoding: chunked\r\n")
    allowance = budget(len(data) + 1)
    with (
        pytest.raises(RuntimeError, match="capture failed"),
        downloader(case).download_pdf(
            target(size_bytes=len(data)), budget=allowance, execution_deadline=30
        ) as original,
    ):
        assert original.stream.read() == data
        assert original.sha256 == sha256(data).hexdigest()
        raise RuntimeError("capture failed")
    assert original.stream.closed
    assert allowance.charged_bytes == len(data)


def test_diagnostic_enforces_stream_cap_without_staging(
    case: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage = Mock()
    monkeypatch.setattr(sec_download, "TemporaryFile", stage)
    case.factory.return_value = response(b"0123456789", b"Content-Type: text/html\r\n")
    allowance = budget(5)
    with pytest.raises(SecOriginalSizeError):
        downloader(case).diagnose_html(target(0), budget=allowance, execution_deadline=30)
    assert allowance.charged_bytes == 5
    stage.assert_not_called()
    case.factory.return_value.close.assert_called_once()
