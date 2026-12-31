"""Unit tests for the authorized evidence-span HTTP boundary."""

from base64 import b64decode
from collections.abc import Iterator
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import cast
from unittest.mock import Mock
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from investment_research.api.dependencies import (
    get_request_page_view_service,
    get_resolve_evidence_span_service,
    get_workspace_context,
)
from investment_research.main import create_app
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.evidence.application import (
    EvidenceSpanUnavailableError,
    ResolveEvidenceSpanService,
)
from investment_research.modules.evidence.contracts import (
    EvidenceSpanAdjacency,
    ResolvedEvidenceSpan,
)
from investment_research.modules.evidence.domain import EvidenceSpan
from investment_research.modules.evidence.page_view import (
    PageViewResult,
    PageViewState,
    RequestPageViewService,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.settings import ApiSettings
from tests.unit.test_page_view_service import make_view

USER_ID = UUID("00000000-0000-4000-8000-000000000001")
WORKSPACE_ID = UUID("00000000-0000-4000-8000-000000000002")
SPAN_ID = UUID("10000000-0000-4000-8000-000000000001")
DOCUMENT_ID = UUID("10000000-0000-4000-8000-000000000002")
VERSION_ID = UUID("10000000-0000-4000-8000-000000000003")
BLOCK_ID = UUID("10000000-0000-4000-8000-000000000004")
CREATED_AT = datetime(2026, 2, 20, 12, tzinfo=UTC)
PUBLISHED_AT = datetime(2026, 2, 18, tzinfo=UTC)
DOCUMENT_TITLE = "Synthetic FY2025 earnings"
EVIDENCE_TEXT = "FY2025 revenue was $184.2 million."
TEXT_SOURCE_START = 185
LOCAL_DATABASE_URL = "postgresql+psycopg://test-user:test-password@127.0.0.1:5432/test-database"
LOCAL_REDIS_URL = "redis://:synthetic-secret@127.0.0.1:6379/0"


class FakeResolveEvidenceSpanService:
    """Return one configured location and record the trusted lookup input."""

    def __init__(self) -> None:
        self.result = make_result()
        self.error: Exception | None = None
        self.calls: list[tuple[WorkspaceContext, UUID]] = []

    def resolve(
        self,
        context: WorkspaceContext,
        evidence_span_id: UUID,
    ) -> ResolvedEvidenceSpan:
        """Record the call before returning or raising the configured outcome."""

        self.calls.append((context, evidence_span_id))
        if self.error is not None:
            raise self.error
        return self.result


def make_context() -> WorkspaceContext:
    """Return the server-owned workspace used by route tests."""

    return WorkspaceContext(user_id=USER_ID, workspace_id=WORKSPACE_ID)


def make_result() -> ResolvedEvidenceSpan:
    """Build one authorized exact citation location."""

    return ResolvedEvidenceSpan(
        document_id=DOCUMENT_ID,
        document_title=DOCUMENT_TITLE,
        author_name="Northstar Research",
        username="@NorthstarIR",
        published_at=PUBLISHED_AT,
        adjacency=EvidenceSpanAdjacency(
            processing_run_id=BLOCK_ID,
            block_ordinal=3,
            starts_block=True,
            ends_block=False,
            following_whitespace="\n",
        ),
        span=EvidenceSpan(
            id=SPAN_ID,
            workspace_id=WORKSPACE_ID,
            document_version_id=VERSION_ID,
            structure_block_id=BLOCK_ID,
            source_locator_kind=SourceLocatorKind.PDF_PAGE,
            page_number=2,
            source_start_character=None,
            source_end_character=None,
            start_character=0,
            end_character=len(EVIDENCE_TEXT),
            exact_text=EVIDENCE_TEXT,
            text_sha256=sha256(EVIDENCE_TEXT.encode()).hexdigest(),
            created_at=CREATED_AT,
        ),
    )


def make_text_result() -> ResolvedEvidenceSpan:
    """Build one authorized pasted-text citation location."""

    return ResolvedEvidenceSpan(
        document_id=DOCUMENT_ID,
        document_title=DOCUMENT_TITLE,
        span=EvidenceSpan(
            id=SPAN_ID,
            workspace_id=WORKSPACE_ID,
            document_version_id=VERSION_ID,
            structure_block_id=BLOCK_ID,
            source_locator_kind=SourceLocatorKind.TEXT_PASSAGE,
            page_number=None,
            source_start_character=TEXT_SOURCE_START,
            source_end_character=TEXT_SOURCE_START + len(EVIDENCE_TEXT),
            start_character=0,
            end_character=len(EVIDENCE_TEXT),
            exact_text=EVIDENCE_TEXT,
            text_sha256=sha256(EVIDENCE_TEXT.encode()).hexdigest(),
            created_at=CREATED_AT,
        ),
    )


@pytest.fixture
def evidence_client(
    tmp_path: Path,
) -> Iterator[tuple[TestClient, FakeResolveEvidenceSpanService]]:
    """Run the real route with controlled service and workspace dependencies."""

    application = create_app(
        ApiSettings.model_validate(
            {
                "environment": "test",
                "database_url": LOCAL_DATABASE_URL,
                "redis_url": LOCAL_REDIS_URL,
                "object_storage_root": tmp_path / "objects",
            }
        )
    )
    fake_service = FakeResolveEvidenceSpanService()
    application.dependency_overrides[get_resolve_evidence_span_service] = lambda: cast(
        ResolveEvidenceSpanService,
        fake_service,
    )
    application.dependency_overrides[get_workspace_context] = make_context

    with TestClient(application) as client:
        yield client, fake_service


def test_evidence_route_returns_exact_location_and_protected_viewer_target(
    evidence_client: tuple[TestClient, FakeResolveEvidenceSpanService],
) -> None:
    client, service = evidence_client

    response = client.get(f"/api/v1/evidence-spans/{SPAN_ID}")
    expected_viewer_url = f"/sources/{SPAN_ID}"

    assert response.status_code == 200
    assert response.json() == {
        "evidence_span_id": str(SPAN_ID),
        "document_id": str(DOCUMENT_ID),
        "document_version_id": str(VERSION_ID),
        "document_title": DOCUMENT_TITLE,
        "author_name": "Northstar Research",
        "username": "@NorthstarIR",
        "published_at": "2026-02-18T00:00:00Z",
        "start_character": 0,
        "end_character": len(EVIDENCE_TEXT),
        "exact_text": EVIDENCE_TEXT,
        "text_sha256": sha256(EVIDENCE_TEXT.encode()).hexdigest(),
        "locator": {"kind": "PDF_PAGE", "page": 2},
        "viewer_url": expected_viewer_url,
        "adjacency": {
            "processing_run_id": str(BLOCK_ID),
            "block_ordinal": 3,
            "starts_block": True,
            "ends_block": False,
            "following_whitespace": "\n",
        },
    }
    assert response.headers["cache-control"] == "private, no-store"
    assert "workspace" not in response.text
    assert "storage_key" not in response.text
    assert service.calls == [(make_context(), SPAN_ID)]


def test_evidence_route_returns_absolute_text_passage_locator(
    evidence_client: tuple[TestClient, FakeResolveEvidenceSpanService],
) -> None:
    client, service = evidence_client
    service.result = make_text_result()

    response = client.get(f"/api/v1/evidence-spans/{SPAN_ID}")

    assert response.status_code == 200
    assert response.json()["locator"] == {
        "kind": "TEXT_PASSAGE",
        "start_character": TEXT_SOURCE_START,
        "end_character": TEXT_SOURCE_START + len(EVIDENCE_TEXT),
    }
    assert response.json()["viewer_url"] == f"/sources/{SPAN_ID}"
    assert response.json()["document_title"] == DOCUMENT_TITLE
    assert response.json()["published_at"] is None
    assert response.headers["cache-control"] == "private, no-store"


def test_evidence_route_names_a_quote_that_was_read_from_an_image(
    evidence_client: tuple[TestClient, FakeResolveEvidenceSpanService],
) -> None:
    client, service = evidence_client
    result = service.result
    assert result is not None
    span = result.span.model_copy(
        update={"source_locator_kind": SourceLocatorKind.PDF_IMAGE_REGION}
    )
    service.result = result.model_copy(update={"span": span})

    response = client.get(f"/api/v1/evidence-spans/{SPAN_ID}")

    assert response.status_code == 200
    assert response.json()["locator"] == {"kind": "PDF_IMAGE_REGION", "page": 2}


@pytest.mark.parametrize(
    ("error", "expected_status", "expected_code"),
    [
        pytest.param(EvidenceSpanUnavailableError(), 404, "NOT_FOUND", id="unavailable"),
        pytest.param(
            SQLAlchemyError("private database detail"),
            500,
            "INTERNAL_ERROR",
            id="database",
        ),
    ],
)
def test_evidence_route_translates_failures_without_internal_details(
    evidence_client: tuple[TestClient, FakeResolveEvidenceSpanService],
    error: Exception,
    expected_status: int,
    expected_code: str,
) -> None:
    client, service = evidence_client
    service.error = error

    response = client.get(f"/api/v1/evidence-spans/{SPAN_ID}")

    assert response.status_code == expected_status
    assert response.json()["error"]["code"] == expected_code
    assert "private database detail" not in response.text
    assert DOCUMENT_TITLE not in response.text
    assert "published_at" not in response.text


def test_evidence_route_hides_invalid_identifier_before_service_call(
    evidence_client: tuple[TestClient, FakeResolveEvidenceSpanService],
) -> None:
    client, service = evidence_client

    response = client.get("/api/v1/evidence-spans/not-a-uuid")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"
    assert "not-a-uuid" not in response.text
    assert service.calls == []


@pytest.fixture
def page_views(evidence_client: tuple[TestClient, FakeResolveEvidenceSpanService]) -> Mock:
    """Replace the page view service of the same application."""

    service = Mock(spec=["request"])
    application = cast(FastAPI, evidence_client[0].app)
    application.dependency_overrides[get_request_page_view_service] = lambda: cast(
        RequestPageViewService, service
    )
    return service


def test_page_view_route_returns_standard_base64_for_a_ready_view(
    evidence_client: tuple[TestClient, FakeResolveEvidenceSpanService], page_views: Mock
) -> None:
    client, _ = evidence_client
    page_views.request.return_value = PageViewResult(PageViewState.READY, make_view())

    response = client.post(f"/api/v1/evidence-spans/{SPAN_ID}/page-view")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    body = response.json()
    encoded = body["image"].pop("png_base64")
    assert b64decode(encoded, validate=True) == make_view().image_png
    assert set("+/") & set(encoded)
    assert body == {
        "evidence_span_id": str(SPAN_ID),
        "state": "READY",
        "image": {
            "page": 2,
            "width": 100,
            "height": 200,
            "passage": "LOCATED",
            "regions": [{"left": 0.1, "top": 0.2, "right": 0.5, "bottom": 0.25}],
        },
    }
    page_views.request.assert_called_once_with(make_context(), SPAN_ID)


@pytest.mark.parametrize("state", [PageViewState.PENDING, PageViewState.UNAVAILABLE])
def test_page_view_route_reports_a_missing_image(
    evidence_client: tuple[TestClient, FakeResolveEvidenceSpanService],
    page_views: Mock,
    state: PageViewState,
) -> None:
    page_views.request.return_value = PageViewResult(state)
    response = evidence_client[0].post(f"/api/v1/evidence-spans/{SPAN_ID}/page-view")
    assert response.status_code == 200
    assert response.json() == {
        "evidence_span_id": str(SPAN_ID),
        "state": state.value,
        "image": None,
    }


@pytest.mark.parametrize(
    ("error", "expected_status"),
    [
        pytest.param(EvidenceSpanUnavailableError(), 404, id="unavailable"),
        pytest.param(SQLAlchemyError("private database detail"), 500, id="database"),
    ],
)
def test_page_view_route_hides_failure_details(
    evidence_client: tuple[TestClient, FakeResolveEvidenceSpanService],
    page_views: Mock,
    error: Exception,
    expected_status: int,
) -> None:
    page_views.request.side_effect = error
    response = evidence_client[0].post(f"/api/v1/evidence-spans/{SPAN_ID}/page-view")
    assert response.status_code == expected_status
    assert "private database detail" not in response.text
