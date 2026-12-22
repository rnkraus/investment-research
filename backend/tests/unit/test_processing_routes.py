"""Unit tests for the processing-status HTTP boundary."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from unittest.mock import Mock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from investment_research.api.dependencies import (
    get_container,
    get_processing_run_service,
    get_workspace_context,
)
from investment_research.main import create_app
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.application import (
    GetProcessingRunService,
    ProcessingRunConflictError,
    ProcessingRunUnavailableError,
)
from investment_research.modules.processing.domain import ProcessingRun, ProcessingState
from investment_research.modules.processing.retry import ProcessingRecovery, RetryProcessing
from investment_research.settings import ApiSettings

USER_ID = UUID("00000000-0000-4000-8000-000000000001")
WORKSPACE_ID = UUID("00000000-0000-4000-8000-000000000002")
DOCUMENT_VERSION_ID = UUID("10000000-0000-4000-8000-000000000001")
PROCESSING_RUN_ID = UUID("20000000-0000-4000-8000-000000000001")
CREATED_AT = datetime(2026, 2, 20, 12, tzinfo=UTC)
LOCAL_DATABASE_URL = "postgresql+psycopg://test-user:test-password@127.0.0.1:5432/test-database"
LOCAL_REDIS_URL = "redis://:synthetic-secret@127.0.0.1:6379/0"


class FakeGetProcessingRunService:
    """Return one configured run or raise one controlled service error."""

    def __init__(self) -> None:
        self.result = make_run()
        self.error: Exception | None = None
        self.calls: list[tuple[WorkspaceContext, UUID]] = []

    def get(self, context: WorkspaceContext, processing_run_id: UUID) -> ProcessingRun:
        """Record trusted input before returning the configured outcome."""

        self.calls.append((context, processing_run_id))
        if self.error is not None:
            raise self.error
        return self.result


def make_context() -> WorkspaceContext:
    """Return the trusted workspace used by route tests."""

    return WorkspaceContext(user_id=USER_ID, workspace_id=WORKSPACE_ID)


def make_run(*, failed: bool = False) -> ProcessingRun:
    """Build one captured or safely failed processing snapshot."""

    return ProcessingRun(
        id=PROCESSING_RUN_ID,
        workspace_id=WORKSPACE_ID,
        document_version_id=DOCUMENT_VERSION_ID,
        state=ProcessingState.FAILED if failed else ProcessingState.CAPTURED,
        parser_version="synthetic-parser-1",
        parser_config_version="parser-m0.0-v1",
        chunker_version="structure-block-1",
        chunking_config_version="chunking-m0.0-v1",
        lexical_config_version="english-lexical-v1",
        embedding_config_version="m0.0-embedding-disabled-v1",
        dense_index_config_version="m0.0-dense-index-disabled-v1",
        created_at=CREATED_AT,
        attempt_count=1 if failed else 0,
        started_at=CREATED_AT + timedelta(seconds=1) if failed else None,
        completed_at=CREATED_AT + timedelta(seconds=2) if failed else None,
        error_summary="Document parsing failed safely" if failed else None,
    )


@pytest.fixture
def status_client(
    tmp_path: Path,
) -> Iterator[tuple[TestClient, FakeGetProcessingRunService]]:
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
    fake_service = FakeGetProcessingRunService()
    application.dependency_overrides[get_processing_run_service] = lambda: cast(
        GetProcessingRunService,
        fake_service,
    )
    application.dependency_overrides[get_workspace_context] = make_context

    with TestClient(application) as client:
        yield client, fake_service


def test_processing_status_returns_scoped_snapshot_without_workspace_identifier(
    status_client: tuple[TestClient, FakeGetProcessingRunService],
) -> None:
    client, service = status_client

    response = client.get(f"/api/v1/processing-runs/{PROCESSING_RUN_ID}")

    assert response.status_code == 200
    assert response.json() == {
        "processing_run_id": str(PROCESSING_RUN_ID),
        "document_version_id": str(DOCUMENT_VERSION_ID),
        "state": "CAPTURED",
        "error_summary": None,
    }
    assert response.headers["cache-control"] == "private, no-store"
    assert "workspace" not in response.text
    assert service.calls == [(make_context(), PROCESSING_RUN_ID)]


def test_processing_status_exposes_only_safe_persisted_failure_summary(
    status_client: tuple[TestClient, FakeGetProcessingRunService],
) -> None:
    client, service = status_client
    service.result = make_run(failed=True)

    response = client.get(f"/api/v1/processing-runs/{PROCESSING_RUN_ID}")

    assert response.status_code == 200
    assert response.json()["state"] == "FAILED"
    assert response.json()["error_summary"] == "Document parsing failed safely"


@pytest.mark.parametrize(
    ("error", "expected_status", "expected_code"),
    [
        pytest.param(ProcessingRunUnavailableError(), 404, "NOT_FOUND", id="unavailable"),
        pytest.param(
            SQLAlchemyError("private database detail"),
            500,
            "INTERNAL_ERROR",
            id="database",
        ),
    ],
)
def test_processing_status_translates_failures_without_internal_details(
    status_client: tuple[TestClient, FakeGetProcessingRunService],
    error: Exception,
    expected_status: int,
    expected_code: str,
) -> None:
    client, service = status_client
    service.error = error

    response = client.get(f"/api/v1/processing-runs/{PROCESSING_RUN_ID}")

    assert response.status_code == expected_status
    assert response.json()["error"]["code"] == expected_code
    assert "private database detail" not in response.text


def test_processing_status_hides_invalid_identifier_value(
    status_client: tuple[TestClient, FakeGetProcessingRunService],
) -> None:
    client, service = status_client

    response = client.get("/api/v1/processing-runs/not-a-uuid")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"
    assert "not-a-uuid" not in response.text
    assert service.calls == []


def test_processing_retry_confirms_exact_attempt_and_only_returns_scoped_status() -> None:
    app = create_app(ApiSettings(environment="test"))
    container = Mock()
    service = container.processing_recovery
    app.dependency_overrides[get_container] = lambda: container
    app.dependency_overrides[get_workspace_context] = make_context
    command = RetryProcessing(processing_run_id=PROCESSING_RUN_ID, attempt=1)
    service.inspect.return_value = ProcessingRecovery(
        processing_run_id=PROCESSING_RUN_ID,
        document_version_id=DOCUMENT_VERSION_ID,
        state=ProcessingState.FAILED,
        error_summary="Embedding request rejected.",
        retry=command,
    )
    service.submit.return_value = ProcessingRecovery(
        processing_run_id=PROCESSING_RUN_ID,
        document_version_id=DOCUMENT_VERSION_ID,
        state=ProcessingState.INDEXING,
        error_summary=None,
        retry=None,
    )
    url = f"/api/v1/processing-runs/by-version/{DOCUMENT_VERSION_ID}/retry"
    client = TestClient(app)
    try:
        view = client.get(url)
        assert view.status_code == 200 and "no-store" in view.headers["cache-control"]
        body = view.json()["retry"]
        assert body == command.model_dump(mode="json")
        assert client.post(url, json=body | {"workspace_id": str(WORKSPACE_ID)}).status_code == 422
        assert client.post(url, json=body | {"attempt": True}).status_code == 422
        assert (
            client.post(url, json=body, headers={"Origin": "https://invalid.example"}).status_code
            == 403
        )
        service.submit.assert_not_called()
        result = client.post(url, json=body)
        assert result.status_code == 202 and result.json()["state"] == "INDEXING"
        service.submit.assert_called_once_with(make_context(), DOCUMENT_VERSION_ID, command)
        for error, code in (
            (ProcessingRunConflictError, 409),
            (ProcessingRunUnavailableError, 404),
            (SQLAlchemyError, 500),
        ):
            service.submit.side_effect = error("sensitive")
            response = client.post(url, json=body)
            assert response.status_code == code and "sensitive" not in response.text
    finally:
        client.close()


def test_html_upgrade_is_optional_scoped_and_confirmation_bound(tmp_path: Path) -> None:
    from investment_research.modules.operations.application import ProviderBudgetPolicy
    from investment_research.settings import SecClientSettings, SecRuntimeSettings

    url = f"/api/v1/processing-runs/by-version/{DOCUMENT_VERSION_ID}/reprocess"
    assert TestClient(create_app(ApiSettings(environment="test"))).get(url).status_code == 404
    settings = ApiSettings(
        environment="test",
        processing_profile="m1",
        sec=SecRuntimeSettings(
            mode="test_html", client=SecClientSettings(contact_email="contract@example.test")
        ),
        acceptance_dense_index_path=tmp_path / "unused",
        provider_monthly_budget_micro_usd=1000000,
    )
    app = create_app(settings)
    container = Mock(settings=settings)
    service = container.processing_recovery
    app.dependency_overrides[get_container] = lambda: container
    app.dependency_overrides[get_workspace_context] = make_context
    service.preview_html.return_value = dict(
        active_run_id=str(PROCESSING_RUN_ID),
        pending_run_id="",
        current_parser="old",
        target_parser="new",
        upgrade_available=True,
        original_bytes=500,
        published_blocks=12,
        withheld_blocks=1,
        monthly_limit_micro_usd=1000000,
        remaining_micro_usd=900000,
        preview_cost_micro_usd=0,
        can_submit=True,
    )
    service.queue_html.return_value = UUID(int=42)
    client = TestClient(app)
    try:
        preview = client.get(url)
        assert preview.status_code == 200 and "no-store" in preview.headers["cache-control"]
        assert preview.json()["pending_run_id"] is None
        service.preview_html.assert_called_once_with(
            make_context(), DOCUMENT_VERSION_ID, ProviderBudgetPolicy(1000000)
        )
        body = dict(
            expected_run=str(PROCESSING_RUN_ID), expected_parser="new", request_id=str(UUID(int=20))
        )
        assert client.post(url, json=body | {"workspace_id": str(WORKSPACE_ID)}).status_code == 422
        assert client.post(url, json={}).status_code == 422
        assert (
            client.post(url, json=body, headers={"Origin": "https://invalid.example"}).status_code
            == 403
        )
        assert client.post(url, json=body | {"extra": "a" * 65536}).status_code == 413
        service.queue_html.assert_not_called()
        result = client.post(url, json=body)
        assert result.status_code == 202 and result.json()["processing_run_id"] == str(UUID(int=42))
        service.queue_html.assert_called_once_with(
            make_context(),
            DOCUMENT_VERSION_ID,
            ProviderBudgetPolicy(1000000),
            expected_run=PROCESSING_RUN_ID,
            expected_parser="new",
            request_id=UUID(int=20),
        )
        for error, code in [
            (ProcessingRunConflictError, 409),
            (ProcessingRunUnavailableError, 404),
            (SQLAlchemyError, 500),
        ]:
            service.queue_html.side_effect = error("sensitive")
            failure = client.post(url, json=body)
            assert failure.status_code == code and "sensitive" not in failure.text
        container.settings = Mock(provider_monthly_budget_micro_usd=None)
        assert client.get(url).status_code == 404
    finally:
        client.close()
