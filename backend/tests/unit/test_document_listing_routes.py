"""HTTP checks for bounded document metadata and current processing status."""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock, create_autospec
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from investment_research.api.dependencies import (
    get_list_documents_service,
    get_workspace_context,
)
from investment_research.api.routes.documents import catalog_html_chat_enabled, catalog_html_enabled
from investment_research.main import create_app
from investment_research.modules.documents.contracts import (
    DocumentListCursor,
    DocumentListEntry,
    DocumentListPage,
    DocumentListQuery,
    DocumentProcessingSnapshot,
)
from investment_research.modules.documents.domain import DocumentCategory, OriginalMediaType
from investment_research.modules.documents.listing import ListDocumentsService
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.domain import ProcessingState
from investment_research.settings import ApiSettings

CREATED_AT = datetime(2026, 10, 11, 12, tzinfo=UTC)
CONTEXT = WorkspaceContext(user_id=UUID(int=1), workspace_id=UUID(int=2))


def make_entry() -> DocumentListEntry:
    """Return one public-synthetic current-original metadata snapshot."""

    return DocumentListEntry(
        document_id=UUID(int=3),
        document_version_id=UUID(int=4),
        title="Synthetic catalog document",
        document_type="transcript",
        language="en",
        media_type=OriginalMediaType.PDF,
        byte_size=128,
        created_at=CREATED_AT,
        captured_at=CREATED_AT,
    )


@pytest.fixture
def catalog_client(tmp_path: Path) -> Iterator[tuple[TestClient, MagicMock]]:
    """Exercise the real route without storage, database, queue, or paid-provider calls."""

    application = create_app(
        ApiSettings.model_validate(
            {
                "environment": "test",
                "database_url": "postgresql+psycopg://test-user:test-password@127.0.0.1:1/test",
                "redis_url": "redis://:synthetic-secret@127.0.0.1:1/0",
                "object_storage_root": tmp_path / "objects",
            }
        )
    )
    documents = create_autospec(ListDocumentsService, instance=True)
    documents.list_documents.return_value = DocumentListPage(items=(make_entry(),))
    application.dependency_overrides[get_list_documents_service] = lambda: cast(
        ListDocumentsService, documents
    )
    application.dependency_overrides[get_workspace_context] = lambda: CONTEXT

    with TestClient(application) as client:
        yield client, documents


def test_document_catalog_composes_safe_status_and_current_original_link(
    catalog_client: tuple[TestClient, MagicMock],
) -> None:
    client, documents = catalog_client
    entry = make_entry()
    run = DocumentProcessingSnapshot(
        document_version_id=entry.document_version_id,
        processing_run_id=UUID(int=5),
        state=ProcessingState.CAPTURED,
    )
    documents.list_documents.return_value = DocumentListPage(
        items=(entry.model_copy(update={"processing": run}),)
    )

    response = client.get(
        "/api/v1/documents",
        params={
            "document_type": "transcript",
            "media_type": "application/pdf",
            "processing_state": "CAPTURED",
            "source_attribution": "  Northstar  ",
        },
    )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert response.json() == {
        "items": [
            {
                **entry.model_dump(mode="json"),
                "processing": {
                    "processing_run_id": str(run.processing_run_id),
                    "document_version_id": str(entry.document_version_id),
                    "state": "CAPTURED",
                    "error_summary": None,
                },
                "original_url": (
                    f"/api/v1/documents/{entry.document_id}"
                    f"/versions/{entry.document_version_id}/original"
                ),
            }
        ],
        "next_cursor": None,
    }
    documents.list_documents.assert_called_once_with(
        CONTEXT,
        DocumentListQuery(
            document_type=DocumentCategory.TRANSCRIPT,
            media_type=OriginalMediaType.PDF,
            processing_state=ProcessingState.CAPTURED,
            source_attribution="Northstar",
        ),
    )
    for private_field in ("workspace_id", "storage_key", "checksum_sha256", "parser_version"):
        assert private_field not in response.text


def test_document_catalog_preserves_missing_status_and_maps_cursor_to_utc(
    catalog_client: tuple[TestClient, MagicMock],
) -> None:
    client, documents = catalog_client
    entry = make_entry()
    cursor = DocumentListCursor(created_at=CREATED_AT, document_id=entry.document_id)
    documents.list_documents.return_value = DocumentListPage(items=(entry,), next_cursor=cursor)

    response = client.get(
        "/api/v1/documents",
        params={
            "page_size": "1",
            "after_created_at": "2026-10-11T14:00:00+02:00",
            "after_document_id": str(entry.document_id),
        },
    )

    assert response.status_code == 200
    assert response.json()["items"][0]["processing"] is None
    assert response.json()["next_cursor"] == cursor.model_dump(mode="json")
    documents.list_documents.assert_called_once_with(
        CONTEXT, DocumentListQuery(page_size=1, after=cursor)
    )


@pytest.mark.parametrize(
    "query_string",
    [
        "?page_size=0",
        "?page_size=101",
        "?page_size=invalid",
        "?after_created_at=2026-10-11T12:00:00Z",
        f"?after_document_id={UUID(int=3)}",
        f"?after_created_at=2026-10-11T12:00:00&after_document_id={UUID(int=3)}",
        "?after_created_at=invalid&after_document_id=invalid",
        f"?workspace_id={UUID(int=99)}",
        "?unexpected=private-value",
        "?media_type=text/html",
        "?processing_state=ACTIVE",
        "?source_attribution=%20%20",
    ],
)
def test_document_catalog_rejects_invalid_or_client_scoped_queries_before_services(
    catalog_client: tuple[TestClient, MagicMock], query_string: str
) -> None:
    client, documents = catalog_client

    response = client.get(f"/api/v1/documents{query_string}")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"
    assert "private-value" not in response.text
    documents.list_documents.assert_not_called()


@pytest.mark.parametrize("chat", [False, True])
def test_enabled_html_catalog_filters_metadata_without_an_original_link(
    chat: bool,
    catalog_client: tuple[TestClient, MagicMock],
) -> None:
    client, documents = catalog_client
    cast(FastAPI, client.app).dependency_overrides[catalog_html_enabled] = lambda: True
    cast(FastAPI, client.app).dependency_overrides[catalog_html_chat_enabled] = lambda: chat
    entry = make_entry().model_copy(update={"media_type": "text/html"})
    documents.list_documents.return_value = DocumentListPage(items=(entry,))

    response = client.get("/api/v1/documents", params={"media_type": "text/html"})

    assert response.status_code == 200
    assert response.json()["html_filter_enabled"] is True
    assert response.json()["items"][0]["media_type"] == "text/html"
    assert response.json()["items"][0]["original_url"] is None
    assert response.json()["items"][0].get("html_chat_enabled", False) is chat
    documents.list_documents.assert_called_once_with(
        CONTEXT, DocumentListQuery(media_type="text/html")
    )


def test_document_catalog_hides_database_details_without_partial_success(
    catalog_client: tuple[TestClient, MagicMock],
) -> None:
    client, documents = catalog_client
    documents.list_documents.side_effect = SQLAlchemyError("private database detail")

    response = client.get("/api/v1/documents")

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_ERROR"
    assert response.json()["error"]["message"] == "document list could not be read"
    assert "private database detail" not in response.text
    assert "items" not in response.json()


def test_document_catalog_empty_page_returns_empty_items(
    catalog_client: tuple[TestClient, MagicMock],
) -> None:
    client, documents = catalog_client
    documents.list_documents.return_value = DocumentListPage(items=())

    response = client.get("/api/v1/documents")

    assert response.status_code == 200
    assert response.json() == {"items": [], "next_cursor": None}
    documents.list_documents.assert_called_once_with(CONTEXT, DocumentListQuery())


def test_multi_select_catalog_keeps_repeated_query_parameters(
    catalog_client: tuple[TestClient, MagicMock],
) -> None:
    client, documents = catalog_client
    documents.list_documents.return_value = DocumentListPage(items=())
    a, b = UUID(int=11), UUID(int=12)
    url = (
        f"/api/v1/documents?company_ids={a}&company_ids={b}"
        "&source_authors=Sam&source_handles=@alex&source_handles=@pat"
    )
    assert client.get(url).status_code == 200
    documents.list_documents.assert_called_once_with(
        CONTEXT,
        DocumentListQuery(
            company_ids=(a, b), source_authors=("Sam",), source_handles=("@alex", "@pat")
        ),
    )
    for extra in [
        f"company_id={a}",
        f"company_ids={a}",
        "source_attribution=Pat",
        "source_handles=Alex",
        "source_authors=sam",
        "source_handles=@@",
        "&".join(f"source_authors=a{i}" for i in range(18)),
    ]:
        assert client.get(f"{url}&{extra}").status_code == 422
    documents.list_documents.assert_called_once()


def test_catalog_version_options_are_scoped_and_validated(
    catalog_client: tuple[TestClient, MagicMock],
) -> None:
    client, documents = catalog_client
    documents.list_documents.return_value = DocumentListPage(items=())
    response = client.get(
        "/api/v1/documents?include_processing_versions=true&version_status=OUTDATED"
    )
    assert response.status_code == 200
    documents.list_documents.assert_called_once_with(
        CONTEXT, DocumentListQuery(include_processing_versions=True, version_status="OUTDATED")
    )
    assert client.get("/api/v1/documents?version_status=SEARCHABLE").status_code == 422
    assert documents.list_documents.call_count == 1
