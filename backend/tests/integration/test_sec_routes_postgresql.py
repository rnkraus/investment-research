"""Exercise the actual SEC API composition with PostgreSQL and no EDGAR traffic."""

from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from investment_research.api.dependencies import get_workspace_context
from investment_research.infrastructure.sec_readiness import SecDeliverySignal
from investment_research.main import create_app
from investment_research.modules.delivery.persistence import OutboxEventRow
from investment_research.modules.sec.persistence import SecImportItemRow
from investment_research.settings import ApiSettings, SecClientSettings
from tests.integration.test_sec_confirmation_postgresql import request, workspace
from tests.unit.test_sec_http import CONTACT


def test_confirm_poll_and_recover_with_scoped_replay(
    integration_database_engine: Engine,
    integration_api_settings: ApiSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = integration_database_engine
    owner, foreign = workspace(engine), workspace(engine)
    app = create_app(
        integration_api_settings.model_copy(update={"object_storage_root": tmp_path / "objects"}),
        sec=SecClientSettings(contact_email=CONTACT),
    )
    app.dependency_overrides[get_workspace_context] = lambda: owner
    path = "/api/v1/sec/imports"
    manifest = request().model_dump(mode="json")
    # This PostgreSQL test has no broker. The queue verifier runs real Redis and Celery.
    ready = False
    monkeypatch.setattr(SecDeliverySignal, "ready", lambda self: ready)
    with TestClient(app) as client:
        assert client.post(path, json=manifest).status_code == 503
        with Session(engine) as session:
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(OutboxEventRow)
                    .where(OutboxEventRow.workspace_id == owner.workspace_id)
                )
                == 0
            )
        ready = True
        accepted = client.post(path, json=manifest)
        assert accepted.status_code == 202
        # Reopen using only the workspace after losing the confirmation response.
        ready = False
        recent = client.get(path)
        assert recent.status_code == 200 and recent.headers["cache-control"] == "private, no-store"
        (summary,) = recent.json()
        job = UUID(summary["import_id"])
        assert summary["import_id"] == accepted.json()["import_id"]
        assert summary["status"] == "PENDING" and summary["counts"]["pending"] == 1
        assert summary["label"] == {
            **{k: v for k, v in manifest["selections"][0].items() if k != "filename"},
            "sequence": str(manifest["selections"][0]["sequence"]),
        }
        assert "request_id" not in recent.text and "workspace_id" not in recent.text
        assert "filename" not in recent.text and "fingerprint" not in recent.text
        assert client.get(path).json() == [summary]
        ready = True
        assert client.post(path, json=manifest).json() == accepted.json()
        changed = request().model_dump(mode="json")
        changed["request_id"] = manifest["request_id"]
        changed["selections"][0]["filename"] = "different.pdf"
        assert client.post(path, json=changed).status_code == 409
        status = f"{path}/{job}"
        retry = f"{status}/retry"
        for _ in range(2):
            assert client.get(status).json()["status"] == "PENDING"
        with Session(engine) as session, session.begin():
            item = session.get(SecImportItemRow, (owner.workspace_id, job, 0))
            assert item is not None
            item.status = "FAILED"
            item.attempts = 3
            item.error = "ATTEMPTS_EXHAUSTED"
        detail = client.get(status).json()
        assert detail["items"][0]["can_retry"]
        assert detail["items"][0]["label"] == summary["label"]
        assert client.get(path).json()[0]["counts"] == detail["counts"]
        app.dependency_overrides[get_workspace_context] = lambda: foreign
        assert client.get(path).json() == []
        assert client.get(status).status_code == 404
        assert client.post(retry, json={"positions": [0]}).status_code == 404
        app.dependency_overrides[get_workspace_context] = lambda: owner
        for _ in range(2):
            response = client.post(retry, json={"positions": [0]})
            assert response.status_code == 202 and response.json() == accepted.json()
        item_status = client.get(status).json()["items"][0]
        assert item_status["status"] == "PENDING" and item_status["manual_recoveries"] == 1
        with Session(engine) as session:
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(OutboxEventRow)
                    .where(OutboxEventRow.workspace_id == owner.workspace_id)
                )
                == 2
            )
