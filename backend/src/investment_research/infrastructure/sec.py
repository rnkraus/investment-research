"""Single-attempt HTTPS adapter for public SEC metadata."""

import json
from http.client import HTTPException, HTTPResponse, HTTPSConnection
from re import fullmatch

from investment_research.modules.sec import SecAccessError, SecHttpError, SecMetadataReader
from investment_research.settings_models import SecClientSettings

MAX_METADATA_BYTES = 16 * 1024 * 1024


def _require_admission() -> None:
    """Keep live requests disabled until shared rate limiting is available."""
    raise SecAccessError("SEC request admission is unavailable")


def _reject_constant(value: str) -> object:
    raise ValueError("Non-finite JSON number")


def _read_metadata(response: HTTPResponse) -> dict[str, object]:
    if response.status != 200:
        raise SecHttpError(response.status)
    if response.headers.get_content_type() != "application/json":
        raise SecAccessError("Expected SEC JSON metadata")
    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
        raise SecAccessError("Unsupported SEC response encoding")
    if response.length is not None and response.length > MAX_METADATA_BYTES:
        raise SecAccessError("SEC metadata exceeds size limit")
    expected = response.length
    data = response.read(MAX_METADATA_BYTES + 1)
    if len(data) > MAX_METADATA_BYTES:
        raise SecAccessError("SEC metadata exceeds size limit")
    if expected is not None and len(data) != expected:
        raise SecAccessError("Incomplete SEC metadata")
    try:
        payload = json.loads(data.decode("utf-8"), parse_constant=_reject_constant)
    except ValueError, RecursionError:
        raise SecAccessError("Invalid SEC JSON metadata") from None
    if not isinstance(payload, dict):
        raise SecAccessError("Expected a SEC metadata object")
    return payload


class SecHttpClient(SecMetadataReader):
    def __init__(self, settings: SecClientSettings) -> None:
        self._settings = settings

    def company_tickers(self) -> dict[str, object]:
        return self._get("www.sec.gov", "/files/company_tickers_exchange.json")

    def submissions(self, cik: str) -> dict[str, object]:
        if not fullmatch(r"[0-9]{1,10}", cik) or int(cik) == 0:
            raise ValueError("Invalid SEC CIK")
        return self._get("data.sec.gov", f"/submissions/CIK{cik.zfill(10)}.json")

    def _get(self, host: str, path: str) -> dict[str, object]:
        _require_admission()
        settings = self._settings
        connection = HTTPSConnection(host, timeout=settings.connect_timeout_seconds)
        try:
            connection.connect()
            if connection.sock is None:
                raise SecAccessError("SEC connection unavailable")
            connection.sock.settimeout(settings.read_timeout_seconds)
            connection.request(
                "GET",
                path,
                headers={
                    "User-Agent": f"Investment Research Archive {settings.contact_email}",
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                },
            )
            with connection.getresponse() as response:
                return _read_metadata(response)
        except HTTPException, OSError:
            raise SecAccessError("SEC transport failed") from None
        finally:
            connection.close()
