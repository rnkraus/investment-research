"""Exercise the opt-in SEC HTTP boundary without a broker, database or live EDGAR."""

from collections.abc import Iterator
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from investment_research.api.dependencies import get_sec_services, get_workspace_context
from investment_research.main import create_app
from investment_research.modules.sec import SecAccessError, SecContinuationError, SecHttpError
from investment_research.modules.sec.application import SecSelectionError
from investment_research.modules.sec.confirmation import (
    SecImportCapacityError,
    SecImportConflictError,
)
from investment_research.modules.sec.contracts import SecCompanyPage, SecFilingPage, UnknownIssuer
from investment_research.modules.sec.import_contracts import (
    SecImportLabel,
    SecImportRequest,
    SecImportRetry,
    SecImportSnapshot,
    SecImportStatusItem,
)
from investment_research.modules.sec.import_limits import MAX_MANIFEST_BYTES
from investment_research.modules.sec.import_status import (
    SecImportNotFoundError,
    SecImportRetryError,
)
from investment_research.settings import ApiSettings, SecClientSettings
from tests.unit.test_document_capture import make_context
from tests.unit.test_sec_filing_index import FILING
from tests.unit.test_sec_filing_service import DOCS, REFERENCE, SELECTION
from tests.unit.test_sec_http import CONTACT

ROOT = "/api/v1/sec"
IMPORTS = ROOT + "/imports"
CONTEXT = make_context()
ID = uuid4()
STATUS = f"{IMPORTS}/{ID}"
MANIFEST = SecImportRequest(request_id=uuid4(), selections=(SELECTION,))
BODY = MANIFEST.model_dump(mode="json")


@pytest.fixture
def api() -> Iterator[tuple[TestClient, Mock]]:
    app = create_app(ApiSettings(environment="test"), sec=SecClientSettings(contact_email=CONTACT))
    services = Mock()
    services.imports.archived_files.return_value = {}
    services.delivery.ready.return_value = True
    services.delivery.html_max_bytes = None
    app.dependency_overrides[get_sec_services] = lambda: services
    app.dependency_overrides[get_workspace_context] = lambda: CONTEXT
    client = TestClient(app)
    try:
        yield client, services
    finally:
        client.close()


def test_defaults_hide_sec_and_openapi_declares_opt_in_contract(
    api: tuple[TestClient, Mock],
) -> None:
    disabled = create_app(ApiSettings(environment="test"))
    assert not any(path.startswith(ROOT) for path in disabled.openapi()["paths"])
    client, _ = api
    paths = client.get("/openapi.json").json()["paths"]
    assert len([p for p in paths if p.startswith(ROOT + "/")]) == 8
    schema = paths[IMPORTS]["post"]["requestBody"]["content"]["application/json"]["schema"]
    assert schema["$ref"].endswith("/SecImportRequest")
    assert "200" in paths[IMPORTS]["get"]["responses"]
    assert "202" in paths[IMPORTS]["post"]["responses"]


def test_discovery_preserves_continuation_and_format_hints(api: tuple[TestClient, Mock]) -> None:
    client, s = api
    assert client.get(ROOT + "/limits").json() == {
        "max_items": 100,
        "max_manifest_bytes": MAX_MANIFEST_BYTES,
        "enabled_formats": ["pdf"],
        "availability": "ready",
        "html_max_bytes": None,
    }
    s.companies.search_companies.return_value = SecCompanyPage(items=(), total=0)
    s.companies.resolve_company.return_value = UnknownIssuer()
    assert client.post(ROOT + "/companies/search", json={"term": "ACME"}).json()["total"] == 0
    assert (
        client.post(ROOT + "/companies/resolve", json={"term": "ACME"}).json()["status"]
        == "NOT_FOUND"
    )
    cursor = "0" * 65
    s.filings.list_filings.return_value = SecFilingPage(
        items=(FILING,),
        status="incomplete",
        continuation_cursor=cursor,
        incomplete_reason="request_budget",
    )
    result = client.post(
        ROOT + "/filings/search",
        json={
            "cik": "42",
            "forms": ["6-K"],
            "filed_from": "2020-01-01",
            "continuation_cursor": cursor,
        },
    )
    assert result.status_code == 200
    assert result.json()["continuation_cursor"] == cursor
    assert result.json()["items"][0]["is_selectable_for_discovery"]
    assert s.filings.list_filings.call_args.args[0].forms == ("6-K",)
    s.filings.list_filing_documents.return_value = DOCS
    s.imports.archived_files.return_value = {
        DOCS[0].filename: "ARCHIVED",
        DOCS[2].filename: "PROCESSING_FAILED",
    }
    docs = client.post(ROOT + "/filings/documents", json=REFERENCE.model_dump(mode="json")).json()
    assert [doc["importable"] for doc in docs] == [False, False, True]
    s.imports.archived_files.assert_called_once_with(CONTEXT, REFERENCE.accession_number)
    assert [doc["archive_status"] for doc in docs] == ["ARCHIVED", None, "PROCESSING_FAILED"]
    assert [doc["primary"] for doc in docs] == [True, False, False]
    s.filings.list_filing_documents.assert_called_once_with(REFERENCE)
    s.confirmation.confirm.assert_not_called()
    s.imports.retry.assert_not_called()


def test_isolated_html_hints_require_known_bounded_size(api: tuple[TestClient, Mock]) -> None:
    client, services = api
    services.delivery.html_max_bytes = 4096
    limits = client.get(ROOT + "/limits").json()
    assert limits["enabled_formats"] == ["pdf", "html"]
    assert limits["html_max_bytes"] == 4096
    services.filings.list_filing_documents.return_value = [
        DOCS[0].model_copy(update={"filename": "test.HTM", "size_bytes": n})
        for n in (None, 0, 4096, 4097)
    ]
    docs = client.post(ROOT + "/filings/documents", json=REFERENCE.model_dump(mode="json")).json()
    assert [doc["importable"] for doc in docs] == [False, False, True, False]


@pytest.mark.parametrize("availability", ["browse_only", "worker_unavailable"])
def test_missing_delivery_blocks_new_work_only(
    api: tuple[TestClient, Mock], availability: str
) -> None:
    client, services = api
    if availability == "browse_only":
        services.delivery = None
    else:
        services.delivery.ready.return_value = False
    limits = client.get(ROOT + "/limits").json()
    assert limits["availability"] == availability and limits["enabled_formats"] == []
    services.filings.list_filing_documents.return_value = DOCS
    docs = client.post(ROOT + "/filings/documents", json=REFERENCE.model_dump(mode="json")).json()
    assert len(docs) == len(DOCS) and not any(d["importable"] for d in docs)
    assert client.post(IMPORTS, json=BODY).status_code == 503
    assert client.post(STATUS + "/retry", json={"positions": [0]}).status_code == 503
    services.confirmation.confirm.assert_not_called()
    services.imports.retry.assert_not_called()
    services.imports.status.side_effect = SecImportNotFoundError()
    assert client.get(STATUS).status_code == 404
    services.imports.status.assert_called_once_with(CONTEXT, ID)


def test_browser_boundary_before_sec_confirmation(api: tuple[TestClient, Mock]) -> None:
    client, services = api
    origin = {"Origin": "http://localhost:3000"}
    for headers in (
        origin,
        {"Host": "invalid.example"},
        {"Origin": "https://invalid.example", "X-Research-Request": "1"},
    ):
        assert client.post(IMPORTS, json=BODY, headers=headers).status_code == 403
    services.confirmation.confirm.assert_not_called()


def test_confirmation_status_retry_use_trusted_scope(api: tuple[TestClient, Mock]) -> None:
    client, s = api
    s.confirmation.confirm.return_value = ID
    accepted = client.post(IMPORTS, json=BODY)
    assert accepted.status_code == 202 and accepted.json() == {"import_id": str(ID)}
    s.confirmation.confirm.assert_called_once_with(CONTEXT, MANIFEST)
    s.imports.status.return_value = SecImportSnapshot(
        import_id=ID,
        items=(
            SecImportStatusItem(
                label=SecImportLabel(
                    **REFERENCE.model_dump(),
                    sequence=str(SELECTION.sequence),
                    document_type=SELECTION.document_type,
                ),
                position=0,
                status="FAILED",
                error="ATTEMPTS_EXHAUSTED",
                attempts=3,
                manual_recoveries=0,
                processing_state=None,
                can_retry=True,
                retry_at=None,
            ),
        ),
    )
    for _ in range(2):
        response = client.get(STATUS)
        assert response.headers["cache-control"] == "private, no-store"
        assert response.json()["counts"]["failed"] == 1
        assert response.json()["status"] == "FAILED"
        assert response.json()["items"][0]["can_retry"]
        assert response.json()["items"][0]["label"]["sequence"] == str(SELECTION.sequence)
        assert "workspace_id" not in response.text and SELECTION.filename not in response.text
    s.imports.status.assert_called_with(CONTEXT, ID)
    s.imports.retry.assert_not_called()
    s.imports.retry.return_value = ID
    retried = client.post(STATUS + "/retry", json={"positions": [0]})
    assert retried.status_code == 202 and retried.json() == accepted.json()
    s.imports.retry.assert_called_once_with(CONTEXT, ID, SecImportRetry(positions=(0,)))
    s.confirmation.confirm.assert_called_once()
    assert not s.filings.mock_calls and not s.companies.mock_calls


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        (IMPORTS, {**BODY, "workspace_id": "private-input"}),
        (
            IMPORTS,
            {**BODY, "selections": [{**SELECTION.model_dump(mode="json"), "url": "private-input"}]},
        ),
        (IMPORTS, {**BODY, "selections": []}),
        (IMPORTS, {**BODY, "selections": [SELECTION.model_dump(mode="json")] * 101}),
        (STATUS + "/retry", {"positions": [True]}),
        (STATUS + "/retry", {"positions": [0, 0]}),
        (ROOT + "/filings/search", {"cik": 42, "limit": "3"}),
        (ROOT + "/filings/search", {"cik": 42, "filed_from": "not-a-date"}),
        (ROOT + "/companies/search", {"term": "ACME", "limit": True}),
        (IMPORTS + "?workspace_id=private-input", BODY),
    ],
)
def test_invalid_inputs_never_call_services(
    api: tuple[TestClient, Mock], path: str, payload: dict[str, object]
) -> None:
    client, s = api
    response = client.post(path, json=payload)
    assert response.status_code == 422
    assert "private-input" not in response.text
    assert not s.mock_calls


def test_bounded_manifest_and_media_type(api: tuple[TestClient, Mock]) -> None:
    client, s = api
    headers = {"content-type": "application/json"}
    raw = MANIFEST.model_dump_json().encode().ljust(MAX_MANIFEST_BYTES)
    for response in (
        client.post(IMPORTS, content=raw + b" ", headers=headers),
        client.post(IMPORTS, content=iter([raw, b" "]), headers=headers),
    ):
        assert response.status_code == 413
        assert response.headers["cache-control"] == "private, no-store"
    wrong = client.post(IMPORTS, content=raw, headers={"content-type": "text/plain"})
    assert wrong.status_code == 415
    assert not s.mock_calls
    s.confirmation.confirm.return_value = ID
    assert client.post(IMPORTS, content=raw, headers=headers).status_code == 202


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (SecContinuationError("private-input"), 409),
        (SecAccessError("private-input"), 503),
        (SecHttpError(429), 429),
        (SecSelectionError("private-input"), 404),
    ],
)
def test_safe_discovery_errors(
    api: tuple[TestClient, Mock], failure: Exception, status: int
) -> None:
    client, s = api
    s.filings.list_filings.side_effect = failure
    response = client.post(ROOT + "/filings/search", json={"cik": 42})
    assert response.status_code == status
    assert "private-input" not in response.text
    assert response.json()["error"]["request_id"] == response.headers["x-request-id"]


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (SecImportConflictError("private-input"), 409),
        (SecImportCapacityError("private-input"), 429),
        (SQLAlchemyError("private-input"), 503),
    ],
)
def test_safe_import_errors(api: tuple[TestClient, Mock], failure: Exception, status: int) -> None:
    client, s = api
    s.confirmation.confirm.side_effect = failure
    response = client.post(IMPORTS, json=BODY)
    assert response.status_code == status
    assert "private-input" not in response.text


def test_foreign_status_and_ineligible_retry(api: tuple[TestClient, Mock]) -> None:
    client, s = api
    s.imports.status.side_effect = SecImportNotFoundError()
    assert client.get(STATUS).status_code == 404
    s.imports.retry.side_effect = SecImportRetryError()
    assert client.post(STATUS + "/retry", json={"positions": [0]}).status_code == 409
