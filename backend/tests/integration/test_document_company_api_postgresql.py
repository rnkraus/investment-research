"""Exercise company assignment HTTP wiring against migrated PostgreSQL."""

import json
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import Engine

from investment_research.api.dependencies import get_workspace_context
from investment_research.api.middleware import PRIVATE_JSON_BODY_LIMIT_BYTES
from investment_research.main import create_app
from investment_research.settings import ApiSettings
from tests.integration.test_document_capture_api_postgresql import FIXTURE_PDF
from tests.integration.test_document_company_service_postgresql import add_company
from tests.integration.test_document_deletion_postgresql import persist_unclaimed_source


def test_document_company_api_round_trip_conflict_and_workspace_scope(
    integration_database_engine: Engine,
    integration_api_settings: ApiSettings,
    tmp_path: Path,
) -> None:
    engine = integration_database_engine
    source = persist_unclaimed_source(engine)
    foreign = persist_unclaimed_source(engine)
    company = add_company(engine, source.context)
    foreign_company = add_company(engine, foreign.context)
    application = create_app(
        integration_api_settings.model_copy(update={"object_storage_root": tmp_path / "objects"})
    )
    application.dependency_overrides[get_workspace_context] = lambda: source.context
    path = f"/api/v1/documents/{source.document.id}/companies"

    with TestClient(application) as client:
        active = "/api/v1/companies?assigned_only=true"
        assert client.get(active).json()["items"] == []
        initial = client.get(path)
        assert initial.status_code == 200
        assert initial.headers["cache-control"] == "private, no-store"
        assert initial.json() == {
            "document_id": str(source.document.id),
            "document_version_id": str(source.version.id),
            "revision": 0,
            "companies": [],
        }
        payload = {
            "expected_document_version_id": str(source.version.id),
            "expected_revision": 0,
            "company_ids": [str(company)],
        }
        saved = client.put(path, json=payload)
        assert saved.status_code == 200
        assert saved.headers["cache-control"] == "private, no-store"
        assert saved.json()["revision"] == 1
        assert [item["company_id"] for item in saved.json()["companies"]] == [str(company)]
        assert client.get(active).json()["items"] == saved.json()["companies"]
        assert client.get(path).json() == saved.json()

        stale = client.put(path, json=payload)
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "CONFLICT"
        assert stale.headers["cache-control"] == "private, no-store"

        for unavailable in (foreign_company, uuid4()):
            missing = client.put(
                path,
                json={
                    **payload,
                    "expected_revision": 1,
                    "company_ids": [str(unavailable)],
                },
            )
            assert missing.status_code == 404
            assert missing.json()["error"]["message"] == "assignment target is unavailable"
            assert str(unavailable) not in missing.text
        assert client.get(path).json() == saved.json()

        cleared = client.put(path, json={**payload, "expected_revision": 1, "company_ids": []})
        assert cleared.status_code == 200
        assert cleared.json()["revision"] == 2 and cleared.json()["companies"] == []
        assert client.get(active).json()["items"] == []
        assert client.get("/api/v1/companies").json()["items"] == saved.json()["companies"]
        assert client.get(path).json() == cleared.json()

        application.dependency_overrides[get_workspace_context] = lambda: foreign.context
        hidden = client.get(path)
        assert hidden.status_code == 404
        assert hidden.headers["cache-control"] == "private, no-store"
        assert str(source.document.id) not in hidden.text


def test_document_company_api_rejects_untrusted_input_and_oversize_bodies(
    integration_api_settings: ApiSettings,
    tmp_path: Path,
) -> None:
    application = create_app(
        integration_api_settings.model_copy(update={"object_storage_root": tmp_path / "objects"})
    )
    path = f"/api/v1/documents/{uuid4()}/companies"
    workspace_id = str(uuid4())
    payload = {
        "expected_document_version_id": str(uuid4()),
        "expected_revision": 0,
        "company_ids": [],
        "workspace_id": workspace_id,
    }
    with TestClient(application) as client:
        invalid = client.put(path, json=payload)
        assert invalid.status_code == 422
        assert workspace_id not in invalid.text
        assert invalid.headers["cache-control"] == "private, no-store"
        assert client.get(path, params={"workspace_id": workspace_id}).status_code == 422

        body = b" " * (PRIVATE_JSON_BODY_LIMIT_BYTES + 1)
        for content in (body, iter((body[:32000], body[32000:]))):
            oversized = client.put(
                path, content=content, headers={"content-type": "application/json"}
            )
            assert oversized.status_code == 413
            assert oversized.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
            assert oversized.headers["cache-control"] == "private, no-store"


def test_manual_upload_and_edit_share_reviewed_issuers(
    integration_database_engine: Engine,
    integration_api_settings: ApiSettings,
    tmp_path: Path,
) -> None:
    engine = integration_database_engine
    owner = persist_unclaimed_source(engine).context
    local = str(add_company(engine, owner))
    foreign = str(add_company(engine, persist_unclaimed_source(engine).context))
    app = create_app(
        integration_api_settings.model_copy(update={"object_storage_root": tmp_path / "objects"})
    )
    app.dependency_overrides[get_workspace_context] = lambda: owner
    root = "/api/v1/documents"
    new = {"cik": "0000000042", "name": "Synthetic Blue", "ticker": "BLUE", "company_id": None}
    selection = {"company_ids": [local], "sec_groups": [new]}
    with TestClient(app) as client:

        def upload(pick: object) -> int:
            return client.post(
                root + "/text", json={"title": "Test", "text": "Test", "company_selection": pick}
            ).status_code

        assert upload({"company_ids": [foreign]}) == 409
        assert upload({"company_ids": [], "sec_groups": [new, new]}) == 422
        assert (
            upload({"company_ids": [str(uuid4()) for _ in range(20)], "sec_groups": [new]}) == 422
        )
        assert upload(selection) == 202
        first = next(d for d in client.get(root).json()["items"] if d["title"] == "Test")
        assert len(first["companies"]) == 2
        company = next(c for c in first["companies"] if c["ticker"] == "BLUE")
        saved = {**new, "company_id": company["company_id"]}
        choice = {"company_ids": [], "sec_groups": [saved]}
        files = {"file": ("test.pdf", FIXTURE_PDF.read_bytes(), "application/pdf")}
        assert (
            client.post(
                root, files=files, data={"title": "Report", "company_selection": "{"}
            ).status_code
            == 422
        )
        pdf = client.post(
            root, files=files, data={"title": "Report", "company_selection": json.dumps(choice)}
        )
        assert pdf.status_code == 202
        path = root + "/" + pdf.json()["document_id"] + "/companies"
        snapshot = client.get(path).json()
        assert snapshot["companies"] == [company]
        assert snapshot["revision"] == 1
        another = {**new, "name": "Synthetic Green", "ticker": "GREEN", "cik": "0000000043"}
        before = client.get(root).json()
        assert upload({"company_ids": [], "sec_groups": [another, new]}) == 409
        assert client.get(root).json() == before
        command = {
            "expected_document_version_id": snapshot["document_version_id"],
            "expected_revision": 1,
            "company_ids": [local],
            "sec_groups": [saved, another],
        }
        edited = client.put(path, json=command)
        assert edited.status_code == 200
        assert len(edited.json()["companies"]) == 3
        assert client.put(path, json=command).status_code == 409
        assert (
            client.put(
                path,
                json={
                    **command,
                    "expected_revision": 2,
                    "sec_groups": [{**saved, "name": "Changed"}],
                },
            ).status_code
            == 409
        )
        assert client.get(path).json() == edited.json()


def test_bulk_company_edits_are_atomic_and_preserve_unrelated_links(
    integration_database_engine: Engine,
    integration_api_settings: ApiSettings,
    tmp_path: Path,
) -> None:
    engine = integration_database_engine
    owner = persist_unclaimed_source(engine).context
    other = persist_unclaimed_source(engine)
    old = str(add_company(engine, owner, "Example"))
    retained = str(add_company(engine, owner, "Unrelated"))
    app = create_app(
        integration_api_settings.model_copy(update={"object_storage_root": tmp_path / "objects"})
    )
    app.dependency_overrides[get_workspace_context] = lambda: owner
    root = "/api/v1/documents"
    path = root + "/companies"
    with TestClient(app) as client:
        for index, ids in enumerate(([old, retained], [old], [])):
            assert (
                client.post(
                    root + "/text",
                    json={
                        "title": str(index),
                        "text": "Synthetic",
                        "company_selection": {"company_ids": ids},
                    },
                ).status_code
                == 202
            )

        def catalog() -> list[dict[str, object]]:
            return sorted(
                [d for d in client.get(root).json()["items"] if d["title"].isdigit()],
                key=lambda d: d["title"],
            )

        before = catalog()
        targets = [
            {
                "document_id": d["document_id"],
                "expected_document_version_id": d["document_version_id"],
                "expected_revision": d["company_revision"],
            }
            for d in before
        ]
        sec = {"cik": "0000000044", "name": "Example Inc.", "ticker": "EX", "company_id": None}
        command = {
            "targets": targets[:2],
            "company_ids": [],
            "sec_groups": [sec],
            "remove_company_id": old,
        }
        for invalid, code in [
            ([targets[0], targets[0]], 422),
            ([*targets[:1], {**targets[1], "expected_revision": 0}], 409),
            ([*targets[:1], {**targets[1], "expected_document_version_id": str(uuid4())}], 409),
            ([*targets[:1], {**targets[1], "document_id": str(other.document.id)}], 404),
            (targets, 409),
        ]:
            assert client.put(path, json={**command, "targets": invalid}).status_code == code
            assert catalog() == before
        chips = {"targets": targets[:2], "company_ids": [], "remove_company_ids": [old]}
        assert client.put(path, json=chips).status_code == 409
        assert catalog() == before
        for invalid_ids in ([old, old], [retained, retained]):
            invalid_edit = {**chips, "remove_company_ids": invalid_ids}
            assert client.put(path, json=invalid_edit).status_code == 422
        assert client.put(path, json=command).json() == {"changed": 2}
        assert client.put(path, json=command).status_code == 409
        after = catalog()
        assert after[2] == before[2]
        for i in [0, 1]:
            data = client.get(root + "/" + str(after[i]["document_id"]) + "/companies").json()
            assert data["revision"] == after[i]["company_revision"] == 2
            assert {c["name"] for c in data["companies"]} == (
                {"Unrelated", "Example Inc."} if i == 0 else {"Example Inc."}
            )
        add = {
            "targets": [{**t, "expected_revision": 2} for t in targets[:2]],
            "company_ids": [retained],
        }
        assert client.put(path, json=add).json() == {"changed": 1}
        remove = {
            "targets": [
                {**targets[0], "expected_revision": 2},
                {**targets[1], "expected_revision": 3},
            ],
            "company_ids": [],
            "remove_company_id": retained,
        }
        assert client.put(path, json=remove).json() == {"changed": 2}
        example = catalog()[0]["companies"]
        assert isinstance(example, list)
        restore = {
            "targets": [
                {**targets[0], "expected_revision": 3},
                {**targets[1], "expected_revision": 4},
            ],
            "company_ids": [old, retained],
            "remove_company_ids": [example[0]["company_id"]],
        }
        assert client.put(path, json=restore).json() == {"changed": 2}
        restore["targets"] = [{**targets[0], "expected_revision": 4}]
        restore["company_ids"] = []
        restore["remove_company_ids"] = [old]
        assert client.put(path, json=restore).json() == {"changed": 1}
        mixed = {
            "targets": [{**t, "expected_revision": 5} for t in targets[:2]],
            "company_ids": [example[0]["company_id"]],
            "remove_company_ids": [old, retained],
        }
        assert client.put(path, json=mixed).json() == {"changed": 2}
        assert all(row["companies"] == example for row in catalog()[:2])
