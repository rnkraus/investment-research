"""PostgreSQL proof of current-document catalog isolation and keyset pagination."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from investment_research.api.dependencies import get_workspace_context
from investment_research.infrastructure.database.document_catalog import (
    PostgresDocumentCatalogReader,
)
from investment_research.infrastructure.database.document_companies import (
    create_document_company_service,
)
from investment_research.infrastructure.database.session import (
    create_session_factory,
    transactional_session,
)
from investment_research.infrastructure.database.unit_of_work import (
    create_processing_read_unit_of_work_factory,
)
from investment_research.main import create_app
from investment_research.modules.documents.contracts import DocumentListQuery
from investment_research.modules.documents.domain import (
    Document,
    DocumentLifecycleState,
    DocumentVersion,
    OriginalArtifact,
    OriginalMediaType,
)
from investment_research.modules.documents.listing import ListDocumentsService
from investment_research.modules.documents.persistence import (
    DocumentRow,
    DocumentVersionRow,
    OriginalArtifactRow,
    SqlAlchemyDocumentRepository,
)
from investment_research.modules.identity.domain import Workspace, WorkspaceContext, WorkspaceType
from investment_research.modules.identity.persistence import SqlAlchemyWorkspaceRepository
from investment_research.modules.processing.application import (
    GetProcessingRunService,
    create_captured_processing_run,
)
from investment_research.modules.processing.contracts import ProcessingStatusQuery
from investment_research.modules.processing.persistence import SqlAlchemyProcessingRepository
from investment_research.settings import ApiSettings
from tests.integration.test_document_company_service_postgresql import add_company, replacement

CREATED_AT = datetime(2026, 10, 11, 12, tzinfo=UTC)


def add_workspace(session: Session) -> WorkspaceContext:
    """Create an independent synthetic workspace in the caller's transaction."""

    context = WorkspaceContext(user_id=uuid4(), workspace_id=uuid4())
    SqlAlchemyWorkspaceRepository(session).add(
        context,
        Workspace(
            id=context.workspace_id,
            name=f"Synthetic catalog {context.workspace_id}",
            workspace_type=WorkspaceType.SANITIZED_DEMO,
            created_at=CREATED_AT,
        ),
    )
    # Establish the parent row before staging documents with immediate workspace foreign keys.
    session.flush()
    return context


def add_document(
    session: Session,
    context: WorkspaceContext,
    *,
    created_at: datetime = CREATED_AT,
    published_at: datetime | None = None,
    title: str = "Synthetic catalog source",
    author_name: str | None = None,
    media_type: OriginalMediaType = OriginalMediaType.PDF,
    with_original: bool = True,
) -> Document:
    """Persist only canonical metadata; catalog reads never require object-storage bytes."""

    document = Document(
        id=uuid4(),
        workspace_id=context.workspace_id,
        document_type="earnings_brief",
        lifecycle_state=DocumentLifecycleState.ACTIVE,
        current_version_id=uuid4(),
        created_at=created_at,
    )
    version = DocumentVersion(
        id=document.current_version_id,
        workspace_id=context.workspace_id,
        document_id=document.id,
        version_number=1,
        title=title,
        author_name=author_name,
        language="en",
        content_sha256="a" * 64,
        published_at=published_at,
        captured_at=created_at,
    )
    original = OriginalArtifact(
        id=uuid4(),
        workspace_id=context.workspace_id,
        document_version_id=version.id,
        storage_key=f"workspaces/{context.workspace_id}/originals/{version.id}",
        media_type=media_type,
        byte_size=128,
        checksum_sha256="a" * 64,
        captured_at=created_at,
    )
    if with_original:
        SqlAlchemyDocumentRepository(session).add_capture(context, document, version, original)
    else:
        session.add_all(
            [DocumentRow.from_domain(document), DocumentVersionRow.from_domain(version)]
        )
    return document


def make_service(engine: Engine) -> ListDocumentsService:
    """Use the production catalog reader against migrated PostgreSQL."""

    return ListDocumentsService(
        catalog=PostgresDocumentCatalogReader(create_session_factory(engine))
    )


def test_document_name_is_scoped_and_never_changes_the_captured_title(
    integration_database_engine: Engine,
    integration_api_settings: ApiSettings,
    tmp_path: Path,
) -> None:
    factory = create_session_factory(integration_database_engine)
    with transactional_session(factory) as session:
        owner = add_workspace(session)
        foreign = add_workspace(session)
        document = add_document(session, owner, media_type=OriginalMediaType.PLAIN_TEXT)
        foreign_document = add_document(session, foreign)
        pending = add_document(session, owner)
        session.flush()
        session.execute(
            update(DocumentRow)
            .where(DocumentRow.id == pending.id)
            .values(lifecycle_state=DocumentLifecycleState.PURGE_PENDING)
        )

    def captured() -> str | None:
        with factory() as session:
            return session.scalar(
                select(DocumentVersionRow.title).where(
                    DocumentVersionRow.document_id == document.id
                )
            )

    original = captured()
    application = create_app(
        integration_api_settings.model_copy(update={"object_storage_root": tmp_path / "objects"})
    )
    application.dependency_overrides[get_workspace_context] = lambda: owner
    with TestClient(application) as client:

        def shown() -> str:
            (entry,) = client.get("/api/v1/documents").json()["items"]
            return str(entry["title"])

        path = f"/api/v1/documents/{document.id}/title"
        for unavailable_id in (foreign_document.id, pending.id, uuid4()):
            response = client.put(
                f"/api/v1/documents/{unavailable_id}/title", json={"title": "Own name"}
            )
            assert response.status_code == 404
        for invalid in ({}, {"title": " "}, {"title": "x" * 301}, {"title": "a\nb"}):
            assert client.put(path, json=invalid).status_code == 422
        response = client.put(path, json={"title": " Quarter notes "})
        assert response.json() == {"document_id": str(document.id), "title": "Quarter notes"}
        assert shown() == "Quarter notes"
        for term in ("quarter notes", original):
            hits = client.post("/api/v1/archive-search", json={"query": term})
            assert [hit["title"] for hit in hits.json()["documents"]] == ["Quarter notes"]
        assert captured() == original
        assert client.put(path, json={"title": None}).json()["title"] == original
        assert shown() == original


def test_document_category_edit_and_list_filter_are_workspace_scoped(
    integration_database_engine: Engine,
    integration_api_settings: ApiSettings,
    tmp_path: Path,
) -> None:
    factory = create_session_factory(integration_database_engine)
    with transactional_session(factory) as session:
        owner = add_workspace(session)
        foreign = add_workspace(session)
        document = add_document(session, owner, media_type=OriginalMediaType.PLAIN_TEXT)
        add_document(session, owner, created_at=CREATED_AT + timedelta(days=1))
        foreign_document = add_document(session, foreign)
        pending = add_document(session, owner)
        session.flush()
        session.execute(
            update(DocumentRow)
            .where(DocumentRow.id == pending.id)
            .values(lifecycle_state=DocumentLifecycleState.PURGE_PENDING)
        )

    application = create_app(
        integration_api_settings.model_copy(update={"object_storage_root": tmp_path / "objects"})
    )
    application.dependency_overrides[get_workspace_context] = lambda: owner
    category = {"document_type": "transcript"}
    with TestClient(application) as client:
        path = f"/api/v1/documents/{document.id}/category"
        for unavailable_id in (foreign_document.id, pending.id, uuid4()):
            response = client.put(f"/api/v1/documents/{unavailable_id}/category", json=category)
            assert response.status_code == 404
        assert client.put(path, json={"document_type": "unknown"}).status_code == 422
        for _ in range(2):
            response = client.put(path, json=category)
            assert response.status_code == 200
            assert response.json() == {"document_id": str(document.id), **category}

        result = client.get(
            "/api/v1/documents",
            params={**category, "media_type": "text/plain", "page_size": 1},
        )
        assert result.status_code == 200
        assert result.json()["next_cursor"] is None
        (entry,) = result.json()["items"]
        assert entry["document_id"] == str(document.id)
        assert entry["document_version_id"] == str(document.current_version_id)
        assert entry["document_type"] == "transcript"

        assert client.put(path, json={"document_type": "earnings_brief"}).status_code == 200
        assert client.get("/api/v1/documents", params=category).json()["items"] == []


def test_document_list_hides_foreign_sources_and_preserves_unknown_publication_time(
    integration_database_engine: Engine,
) -> None:
    session_factory = create_session_factory(integration_database_engine)
    with transactional_session(session_factory) as session:
        owner = add_workspace(session)
        foreign = add_workspace(session)
        empty = add_workspace(session)
        own_document = add_document(session, owner, media_type=OriginalMediaType.PLAIN_TEXT)
        foreign_document = add_document(session, foreign, title="Foreign synthetic source")

    service = make_service(integration_database_engine)
    own_page = service.list_documents(owner, DocumentListQuery())
    foreign_page = service.list_documents(foreign, DocumentListQuery())

    assert [entry.document_id for entry in own_page.items] == [own_document.id]
    assert [entry.document_id for entry in foreign_page.items] == [foreign_document.id]
    assert service.list_documents(empty, DocumentListQuery()).items == ()
    assert own_page.next_cursor is None
    assert own_page.items[0].media_type is OriginalMediaType.PLAIN_TEXT
    assert own_page.items[0].published_at is None
    assert own_page.items[0].available_at is None
    assert own_page.items[0].captured_at == CREATED_AT
    assert "storage_key" not in own_page.model_dump_json()
    assert "checksum_sha256" not in own_page.model_dump_json()
    assert str(foreign_document.id) not in own_page.model_dump_json()


def test_document_list_keyset_handles_equal_times_and_new_imports_without_duplicates(
    integration_database_engine: Engine,
) -> None:
    session_factory = create_session_factory(integration_database_engine)
    with transactional_session(session_factory) as session:
        context = add_workspace(session)
        sources = [
            add_document(session, context, created_at=CREATED_AT - timedelta(days=1)),
            add_document(session, context),
            add_document(session, context),
            add_document(session, context, created_at=CREATED_AT + timedelta(days=1)),
        ]

    expected = sorted(sources, key=lambda source: (source.created_at, source.id), reverse=True)
    service = make_service(integration_database_engine)
    first = service.list_documents(context, DocumentListQuery(page_size=2))
    assert first.next_cursor is not None

    with transactional_session(session_factory) as session:
        newly_imported = add_document(session, context, created_at=CREATED_AT + timedelta(days=2))

    second = service.list_documents(
        context, DocumentListQuery(page_size=2, after=first.next_cursor)
    )

    assert [entry.document_id for entry in (*first.items, *second.items)] == [
        source.id for source in expected
    ]
    assert second.next_cursor is None
    assert newly_imported.id not in {entry.document_id for entry in second.items}
    refreshed = service.list_documents(context, DocumentListQuery(page_size=1))
    assert refreshed.items[0].document_id == newly_imported.id


def test_company_and_publication_filters_precede_catalog_pagination(
    integration_database_engine: Engine,
    integration_api_settings: ApiSettings,
    tmp_path: Path,
) -> None:
    engine = integration_database_engine
    session_factory = create_session_factory(engine)
    with transactional_session(session_factory) as session:
        owner = add_workspace(session)
        foreign = add_workspace(session)
        older = add_document(session, owner, published_at=CREATED_AT.replace(hour=0))
        newer = add_document(
            session,
            owner,
            created_at=CREATED_AT + timedelta(days=1),
            published_at=CREATED_AT.replace(hour=23, minute=59, second=59, microsecond=999999),
        )
        by_author = add_document(session, owner, published_at=CREATED_AT, author_name="Sam")
        unknown = add_document(session, owner, created_at=CREATED_AT + timedelta(days=2))
        outside = add_document(
            session,
            owner,
            created_at=CREATED_AT + timedelta(days=3),
            published_at=CREATED_AT.replace(hour=0) + timedelta(days=1),
        )
        foreign_document = add_document(
            session, foreign, published_at=CREATED_AT, author_name="Sam"
        )

    company = add_company(engine, owner)
    partner = add_company(engine, owner, "Synthetic partner")
    foreign_company = add_company(engine, foreign)
    assignments = create_document_company_service(session_factory)
    for context, document, company_id in (
        (owner, older, company),
        (owner, newer, company),
        (owner, unknown, company),
        (owner, outside, company),
        (foreign, foreign_document, foreign_company),
    ):
        snapshot = assignments.get(context, document.id)
        assignments.replace(context, document.id, replacement(snapshot, company_id))
    snapshot = assignments.get(owner, newer.id)
    assignments.replace(owner, newer.id, replacement(snapshot, company, partner))

    application = create_app(
        integration_api_settings.model_copy(update={"object_storage_root": tmp_path / "objects"})
    )
    application.dependency_overrides[get_workspace_context] = lambda: owner
    with TestClient(application) as client:
        params = {
            "company_id": str(company),
            "page_size": "1",
            "published_from": "2026-10-11",
            "published_to": "2026-10-11",
        }
        multiple = client.get(
            "/api/v1/documents",
            params={
                "company_ids": [str(partner), str(company), str(foreign_company)],
                "published_from": "2026-10-11",
                "published_to": "2026-10-11",
            },
        )
        assert multiple.status_code == 200
        assert [item["document_id"] for item in multiple.json()["items"]] == [
            str(newer.id),
            str(older.id),
        ]
        either = client.get(
            "/api/v1/documents",
            params={
                "company_ids": [str(partner), str(foreign_company)],
                "source_authors": ["Sam", "Other"],
                "published_to": "2026-10-11",
            },
        )
        assert either.status_code == 200
        assert [item["document_id"] for item in either.json()["items"]] == [
            str(newer.id),
            str(by_author.id),
        ]
        first = client.get("/api/v1/documents", params=params)
        assert first.status_code == 200
        assert [item["document_id"] for item in first.json()["items"]] == [str(newer.id)]
        assert [item["company_id"] for item in first.json()["items"][0]["companies"]] == [
            str(company),
            str(partner),
        ]
        cursor = first.json()["next_cursor"]
        second = client.get(
            "/api/v1/documents",
            params={
                **params,
                "after_created_at": cursor["created_at"],
                "after_document_id": cursor["document_id"],
            },
        )
        assert second.status_code == 200
        assert [item["document_id"] for item in second.json()["items"]] == [str(older.id)]
        assert [item["company_id"] for item in second.json()["items"][0]["companies"]] == [
            str(company)
        ]
        assert second.json()["next_cursor"] is None
        for unavailable in (foreign_company, uuid4()):
            missing = client.get("/api/v1/documents", params={"company_id": str(unavailable)})
            assert missing.status_code == 200
            assert missing.json() == {"items": [], "next_cursor": None}
        assert (
            client.get(
                "/api/v1/documents", params={**params, "published_from": "2026-10-12"}
            ).status_code
            == 422
        )


def test_document_list_returns_only_the_current_version_with_an_original(
    integration_database_engine: Engine,
) -> None:
    session_factory = create_session_factory(integration_database_engine)
    with transactional_session(session_factory) as session:
        context = add_workspace(session)
        document = add_document(session, context, title="Superseded synthetic title")
        add_document(session, context, title="Incomplete capture", with_original=False)
        session.flush()
        version = DocumentVersion(
            id=uuid4(),
            workspace_id=context.workspace_id,
            document_id=document.id,
            version_number=2,
            title="Current synthetic title",
            language="en",
            content_sha256="b" * 64,
            published_at=CREATED_AT - timedelta(days=2),
            captured_at=CREATED_AT + timedelta(days=1),
        )
        original = OriginalArtifact(
            id=uuid4(),
            workspace_id=context.workspace_id,
            document_version_id=version.id,
            storage_key=f"workspaces/{context.workspace_id}/originals/{version.id}",
            media_type=OriginalMediaType.PLAIN_TEXT,
            byte_size=256,
            checksum_sha256="b" * 64,
            captured_at=version.captured_at,
        )
        session.add_all(
            [DocumentVersionRow.from_domain(version), OriginalArtifactRow.from_domain(original)]
        )
        session.flush()
        session.execute(
            update(DocumentRow)
            .where(DocumentRow.workspace_id == context.workspace_id, DocumentRow.id == document.id)
            .values(current_version_id=version.id)
        )

    page = make_service(integration_database_engine).list_documents(context, DocumentListQuery())

    assert len(page.items) == 1
    assert page.items[0].document_id == document.id
    assert page.items[0].document_version_id == version.id
    assert page.items[0].title == "Current synthetic title"
    assert page.items[0].media_type is OriginalMediaType.PLAIN_TEXT
    assert page.items[0].published_at == version.published_at
    assert page.items[0].created_at == document.created_at
    assert page.items[0].captured_at == version.captured_at


def test_latest_status_batch_is_scoped_bounded_and_deterministic(
    integration_database_engine: Engine,
) -> None:
    session_factory = create_session_factory(integration_database_engine)
    with transactional_session(session_factory) as session:
        owner = add_workspace(session)
        foreign = add_workspace(session)
        document = add_document(session, owner)
        missing_status = add_document(session, owner)
        foreign_document = add_document(session, foreign)
        session.flush()
        repository = SqlAlchemyProcessingRepository(session)
        ordered_ids = sorted(uuid4() for _ in range(3))
        older_run = create_captured_processing_run(
            context=owner,
            document_version_id=document.current_version_id,
            processing_run_id=ordered_ids[-1],
            created_at=CREATED_AT - timedelta(days=1),
        )
        repository.add_run(owner, older_run)
        tied_ids = ordered_ids[:2]
        for identifier in tied_ids:
            repository.add_run(
                owner,
                create_captured_processing_run(
                    context=owner,
                    document_version_id=document.current_version_id,
                    processing_run_id=identifier,
                    created_at=CREATED_AT,
                ),
            )
        repository.add_run(
            foreign,
            create_captured_processing_run(
                context=foreign,
                document_version_id=foreign_document.current_version_id,
                processing_run_id=uuid4(),
                created_at=CREATED_AT + timedelta(days=1),
            ),
        )

    service = GetProcessingRunService(
        unit_of_work_factory=create_processing_read_unit_of_work_factory(session_factory)
    )
    result = service.get_latest_for_versions(
        owner,
        ProcessingStatusQuery(
            document_version_ids=(
                document.current_version_id,
                missing_status.current_version_id,
                foreign_document.current_version_id,
                UUID(int=0),
            )
        ),
    )

    assert len(result) == 1
    assert result[0].id == tied_ids[-1]
    assert result[0].workspace_id == owner.workspace_id
    assert result[0].document_version_id == document.current_version_id


def test_document_catalog_api_paginates_statuses_and_hides_foreign_sources(
    integration_database_engine: Engine,
    integration_api_settings: ApiSettings,
    tmp_path: Path,
) -> None:
    session_factory = create_session_factory(integration_database_engine)
    with transactional_session(session_factory) as session:
        owner = add_workspace(session)
        foreign = add_workspace(session)
        empty = add_workspace(session)
        failed_document = add_document(session, owner, title="Failed synthetic PDF")
        pending_document = add_document(
            session,
            owner,
            title="Synthetic text without processing status",
            created_at=CREATED_AT + timedelta(days=1),
            media_type=OriginalMediaType.PLAIN_TEXT,
        )
        foreign_document = add_document(session, foreign, title="Foreign synthetic PDF")
        session.flush()
        repository = SqlAlchemyProcessingRepository(session)
        captured = create_captured_processing_run(
            context=owner,
            document_version_id=failed_document.current_version_id,
            processing_run_id=uuid4(),
            created_at=CREATED_AT,
        )
        lease_id = uuid4()
        failed = captured.claim_for_processing(
            lease_id=lease_id,
            claimed_at=CREATED_AT + timedelta(seconds=1),
            lease_expires_at=CREATED_AT + timedelta(minutes=1),
            maximum_attempts=3,
        ).mark_failed(
            lease_id=lease_id,
            completed_at=CREATED_AT + timedelta(seconds=2),
            error_summary="Document parsing failed safely",
        )
        repository.add_run(owner, failed)
        repository.add_run(
            owner,
            create_captured_processing_run(
                context=owner,
                document_version_id=failed_document.current_version_id,
                processing_run_id=uuid4(),
                created_at=CREATED_AT - timedelta(days=1),
            ),
        )
        repository.add_run(
            foreign,
            create_captured_processing_run(
                context=foreign,
                document_version_id=foreign_document.current_version_id,
                processing_run_id=uuid4(),
                created_at=CREATED_AT,
            ),
        )

    application = create_app(
        integration_api_settings.model_copy(update={"object_storage_root": tmp_path / "objects"})
    )
    application.dependency_overrides[get_workspace_context] = lambda: owner
    with TestClient(application) as client:
        first = client.get("/api/v1/documents", params={"page_size": "1"})
        assert first.status_code == 200
        cursor = first.json()["next_cursor"]
        assert cursor is not None
        second = client.get(
            "/api/v1/documents",
            params={
                "page_size": "1",
                "after_created_at": cursor["created_at"],
                "after_document_id": cursor["document_id"],
            },
        )
        for filters, expected_id in (
            ({"processing_state": "FAILED"}, failed_document.id),
            ({"processing_state": "NO_STATUS"}, pending_document.id),
            ({"media_type": "text/plain"}, pending_document.id),
        ):
            filtered = client.get("/api/v1/documents", params={**filters, "page_size": "1"})
            assert filtered.status_code == 200
            assert [item["document_id"] for item in filtered.json()["items"]] == [str(expected_id)]
            assert filtered.json()["next_cursor"] is None
        for filters in (
            {"processing_state": "CAPTURED"},
            {"media_type": "text/plain", "processing_state": "FAILED"},
        ):
            filtered = client.get("/api/v1/documents", params=filters)
            assert filtered.status_code == 200
            assert filtered.json() == {"items": [], "next_cursor": None}
        application.dependency_overrides[get_workspace_context] = lambda: foreign
        foreign_response = client.get("/api/v1/documents")
        application.dependency_overrides[get_workspace_context] = lambda: empty
        empty_response = client.get("/api/v1/documents")

    assert first.json()["items"][0]["document_id"] == str(pending_document.id)
    assert first.json()["items"][0]["media_type"] == "text/plain"
    assert first.json()["items"][0]["processing"] is None
    assert second.status_code == 200
    entry = second.json()["items"][0]
    assert entry["document_id"] == str(failed_document.id)
    assert entry["processing"]["processing_run_id"] == str(failed.id)
    assert entry["processing"]["state"] == "FAILED"
    assert entry["processing"]["error_summary"] == "Document parsing failed safely"
    assert entry["original_url"] == (
        f"/api/v1/documents/{failed_document.id}"
        f"/versions/{failed_document.current_version_id}/original"
    )
    assert second.json()["next_cursor"] is None
    assert str(foreign_document.id) not in first.text + second.text
    assert foreign_response.status_code == 200
    assert [entry["document_id"] for entry in foreign_response.json()["items"]] == [
        str(foreign_document.id)
    ]
    assert empty_response.status_code == 200
    assert empty_response.json() == {"items": [], "next_cursor": None}
    for response in (first, second, foreign_response, empty_response):
        assert response.headers["cache-control"] == "private, no-store"
        for private_field in ("workspace_id", "storage_key", "checksum_sha256", "parser_version"):
            assert private_field not in response.text


def test_version_filter_uses_active_output_before_pagination(
    integration_database_engine: Engine,
) -> None:
    from investment_research.modules.processing.domain import ProcessingState
    from tests.integration.test_processing_postgresql import make_lexical_output, make_run

    engine = integration_database_engine
    sessions = create_session_factory(engine)
    with transactional_session(sessions) as session:
        context = add_workspace(session)
        foreign = add_workspace(session)
        published = add_document(session, context)
        missing = add_document(session, context, created_at=CREATED_AT + timedelta(days=1))
        add_document(session, foreign)
    active = make_run(context, published.current_version_id, state=ProcessingState.LEXICAL_READY)
    block, batch, chunk = make_lexical_output(context, active)
    with transactional_session(sessions) as session:
        repo = SqlAlchemyProcessingRepository(session)
        repo.add_run(context, active)
        session.flush()
        repo.add_lexical_output(context, [block], batch, [chunk])
    with transactional_session(sessions) as session:
        newer = create_captured_processing_run(
            context=context,
            document_version_id=published.current_version_id,
            processing_run_id=uuid4(),
            created_at=CREATED_AT + timedelta(days=2),
        )
        SqlAlchemyProcessingRepository(session).add_run(context, newer)
    service = make_service(engine)
    page = service.list_documents(
        context, DocumentListQuery(version_status="OUTDATED", page_size=1)
    )
    (entry,) = page.items
    assert page.next_cursor is None and entry.document_id == published.id
    assert entry.processing and entry.processing.processing_run_id == newer.id
    versions = entry.processing_versions
    assert versions and versions.active_run_id == active.id and versions.active
    assert versions.active.parser_version == active.parser_version
    assert versions.target.embedding_dimensions == 1536
    assert versions.status == "OUTDATED"
    assert not service.list_documents(foreign, DocumentListQuery(version_status="OUTDATED")).items
    (empty,) = service.list_documents(context, DocumentListQuery(version_status="NO_ACTIVE")).items
    assert empty.document_id == missing.id and empty.processing_versions
    assert empty.processing_versions.active is None
    assert all(
        e.processing_versions is None
        for e in service.list_documents(context, DocumentListQuery()).items
    )
