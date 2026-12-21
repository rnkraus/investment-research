"""Exercise SEC request policy with in-memory HTTP responses only."""

import json
from http.client import HTTPResponse
from io import BytesIO
from unittest.mock import Mock, patch

import pytest
from pydantic import ValidationError

from investment_research.infrastructure import sec
from investment_research.modules.sec import SecAccessError, SecHttpError
from investment_research.modules.sec.submissions import parse_submissions
from investment_research.settings_models import SecClientSettings

CONTACT = "research@example.test"
DIRECTORY = {
    "fields": ["cik", "name", "ticker", "exchange"],
    "data": [[42, "Example Inc.", "TEST", "Test Exchange"]],
}


def submissions(cik: str) -> dict[str, object]:
    recent: dict[str, list[str]] = {
        "accessionNumber": [],
        "form": [],
        "filingDate": [],
        "primaryDocument": [],
    }
    return {"cik": cik.zfill(10), "filings": {"recent": recent}}


@pytest.fixture
def client() -> sec.SecHttpClient:
    return sec.SecHttpClient(SecClientSettings(contact_email=CONTACT, max_retries=0))


@pytest.fixture
def connection(monkeypatch: pytest.MonkeyPatch) -> Mock:
    conn = Mock()
    monkeypatch.setattr(sec, "HTTPSConnection", Mock(return_value=conn))
    return conn


def respond(connection: Mock, body: bytes, headers: bytes = b"", status: int = 200) -> None:
    sock = Mock()
    sock.makefile.return_value = BytesIO(
        f"HTTP/1.1 {status} Test\r\n".encode() + headers + b"\r\n" + body
    )
    response = HTTPResponse(sock)
    response.begin()
    connection.getresponse.return_value = response


@pytest.mark.parametrize("contact", ["", "invalid", "a@b", "a@b.test\r\nX: bad", "a@b..test"])
def test_invalid_contact(contact: str) -> None:
    with pytest.raises(ValidationError):
        SecClientSettings(contact_email=contact)


def test_settings_hide_contact_and_bound_timeouts() -> None:
    assert CONTACT not in repr(SecClientSettings(contact_email=CONTACT))
    with pytest.raises(ValidationError):
        SecClientSettings(contact_email=CONTACT, connect_timeout_seconds=0)
    with pytest.raises(ValidationError):
        SecClientSettings(contact_email=CONTACT, read_timeout_seconds=61)


def test_no_live_access(client: sec.SecHttpClient) -> None:
    with patch.object(sec, "HTTPSConnection") as factory:
        with pytest.raises(SecAccessError, match="admission"):
            client.company_tickers()
        with pytest.raises(SecAccessError, match="admission"):
            client.submissions("123")
        factory.assert_not_called()


@pytest.mark.parametrize(
    "cik", ["", "0", "0000000000", "\uff11\uff12", "12345678901", "../123", "1\n"]
)
def test_invalid_cik(client: sec.SecHttpClient, cik: str, connection: Mock) -> None:
    with pytest.raises(ValueError, match="CIK"):
        client.submissions(cik)
    connection.connect.assert_not_called()


@pytest.mark.parametrize("cik", [None, "123", "0000000123"])
def test_fixed_requests(client: sec.SecHttpClient, cik: str | None) -> None:
    with patch.object(sec, "HTTPSConnection") as factory, patch.object(sec, "_require_admission"):
        conn = factory.return_value
        expected = DIRECTORY if cik is None else submissions(cik)
        respond(
            conn,
            json.dumps(expected).encode(),
            b"Content-Type: application/json; charset=utf-8\r\n",
        )
        if cik is None:
            assert client.company_tickers() == expected
            host, path = "www.sec.gov", "/files/company_tickers_exchange.json"
        else:
            assert client.submissions(cik) == parse_submissions(expected, cik)
            host, path = "data.sec.gov", "/submissions/CIK0000000123.json"
        factory.assert_called_once_with(host, timeout=5)
        assert conn.sock.settimeout.call_count >= 3
        assert all(args.args == (10,) for args in conn.sock.settimeout.call_args_list)
        conn.request.assert_called_once_with(
            "GET",
            path,
            headers={
                "User-Agent": f"Investment Research {CONTACT}",
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            },
        )
        conn.close.assert_called_once()


@pytest.mark.parametrize("status", [301, 302, 403, 404, 429, 503])
def test_no_redirect_or_retry(client: sec.SecHttpClient, connection: Mock, status: int) -> None:
    respond(connection, b"private body", b"Location: https://example.test/\r\n", status)
    with (
        patch.object(sec, "_require_admission"),
        patch.object(sec, "_pause"),
        pytest.raises(SecHttpError) as error,
    ):
        client.company_tickers()
    assert error.value.status == status
    assert "private body" not in str(error.value)
    connection.request.assert_called_once()
    connection.close.assert_called_once()


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        (b"{}", b"Content-Length: 3\r\n"),
        (b"{}", b"Content-Length: 99\r\n"),
        (b"{}", b"Content-Encoding: gzip\r\n"),
        (b" " * 17, b""),
        (b"[]", b""),
        (b"{", b""),
        (b"\xff", b""),
        (b'{"n":NaN}', b""),
    ],
)
def test_invalid_metadata(
    client: sec.SecHttpClient, connection: Mock, body: bytes, headers: bytes
) -> None:
    respond(connection, body, b"Content-Type: application/json\r\n" + headers)
    with (
        patch.object(sec, "_require_admission"),
        patch.object(sec, "MAX_METADATA_BYTES", 16),
        pytest.raises(SecAccessError),
    ):
        client.company_tickers()
    connection.close.assert_called_once()


def test_reject_html(client: sec.SecHttpClient, connection: Mock) -> None:
    respond(connection, b"{}", b"Content-Type: text/html\r\n")
    with patch.object(sec, "_require_admission"), pytest.raises(SecAccessError, match="JSON"):
        client.company_tickers()
    connection.close.assert_called_once()


def test_transport_failure(client: sec.SecHttpClient, connection: Mock) -> None:
    connection.connect.side_effect = TimeoutError("internal detail")
    with patch.object(sec, "_require_admission"), pytest.raises(SecAccessError) as error:
        client.company_tickers()
    assert "internal detail" not in str(error.value)
    connection.close.assert_called_once()
