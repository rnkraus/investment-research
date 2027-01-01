"""Exercise read-only archive discovery through the real API and PostgreSQL."""

from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, func, select
from sqlalchemy.orm import Session

from investment_research.api.dependencies import get_workspace_context
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.infrastructure.search.postgresql import PostgresArchiveSearchReader
from investment_research.main import create_app
from investment_research.modules.operations.domain import (
    ProviderOperationKind,
    ProviderOperationState,
)
from investment_research.modules.operations.persistence import ProviderOperationRow
from investment_research.modules.processing.application import M1_PROCESSING_PROFILE
from investment_research.modules.research.persistence import ResearchRequestRow
from investment_research.modules.search.application import build_lexical_search_query
from investment_research.modules.search.contracts import (
    DenseQualificationRequest,
    DenseRetrievalHit,
)
from investment_research.modules.search.domain import RetrievalFilters
from investment_research.settings import ApiSettings
from tests.integration.factories import (
    FIXTURE_TIME,
    make_searchable_research_source,
    persist_research_source,
)
from tests.integration.test_document_company_service_postgresql import add_company
from tests.integration.test_lexical_search_postgresql import with_chunk_texts
from tests.integration.test_m1_dual_retrieval_api_postgresql import (
    install_provider_fakes,
    make_m1_api_settings,
    make_searchable_source,
)

SEMANTIC_QUERY = "What difficulty slowed down expansion to new customers?"


def test_archive_search_returns_scoped_phrase_matches_without_saving_questions(
    integration_database_engine: Engine,
    integration_api_settings: ApiSettings,
    tmp_path: Path,
) -> None:
    engine = integration_database_engine
    passage = "Capacity expansion remained on track."
    source, foreign = (
        make_searchable_research_source(
            label=label,
            primary_text=passage,
            lexical_config_version=M1_PROCESSING_PROFILE.lexical_config_version,
        )
        for label in ("Archive search owner", "Archive search foreign")
    )
    for item in (source, foreign):
        persist_research_source(engine, item)
    company_id = add_company(engine, source.context)
    application = create_app(
        integration_api_settings.model_copy(update={"object_storage_root": tmp_path / "objects"})
    )
    application.dependency_overrides[get_workspace_context] = lambda: source.context
    with TestClient(application) as client:
        assigned = client.put(
            f"/api/v1/documents/{source.document.id}/companies",
            json={
                "expected_document_version_id": str(source.version.id),
                "expected_revision": 0,
                "company_ids": [str(company_id)],
            },
        )
        assert assigned.status_code == 200
        route = "/api/v1/archive-search"
        query = {"query": '"Capacity expansion"'}
        unfiltered = client.post(route, json=query)
        filtered = client.post(
            route,
            json={
                **query,
                "company_id": str(company_id),
                "published_from": FIXTURE_TIME.date().isoformat(),
                "published_to": FIXTURE_TIME.date().isoformat(),
            },
        )
        assert unfiltered.status_code == filtered.status_code == 200
        assert filtered.headers["cache-control"] == "private, no-store"
        assert filtered.json() == unfiltered.json()
        assert filtered.json() == {
            "companies": [],
            "documents": [],
            "items": [
                {
                    "chunk_id": str(source.chunks[0].id),
                    "document_id": str(source.document.id),
                    "document_version_id": str(source.version.id),
                    "title": source.version.title,
                    "published_at": FIXTURE_TIME.isoformat().replace("+00:00", "Z"),
                    "source_locator_kind": "PDF_PAGE",
                    "page_number": 2,
                    "passage": passage,
                }
            ],
            "has_more": False,
        }
        for payload in ({**query, "company_id": str(uuid4())}, {"query": '"expansion capacity"'}):
            assert client.post(route, json=payload).json() == {
                "companies": [],
                "documents": [],
                "items": [],
                "has_more": False,
            }
        assert client.post(route, json={"query": "   "}).status_code == 422
        assert client.post(route, json={**query, "mode": "semantic"}).status_code == 503
        assert client.post(route, json={**query, "mode": "hybrid"}).status_code == 503
        assert client.post(route, json={**query, "workspace_id": str(uuid4())}).status_code == 422

    with Session(engine) as session:
        count = session.scalar(
            select(func.count())
            .select_from(ResearchRequestRow)
            .where(ResearchRequestRow.workspace_id == source.context.workspace_id)
        )
    assert count == 1  # Only the existing fixture request.


def test_archive_keyword_strategy_defaults_to_weighted_or_and_uses_shared_lanes(
    integration_database_engine: Engine,
    integration_api_settings: ApiSettings,
    tmp_path: Path,
) -> None:
    sources = [
        with_chunk_texts(
            make_searchable_research_source(
                label=label,
                primary_text=texts[0],
                lexical_config_version=M1_PROCESSING_PROFILE.lexical_config_version,
            ),
            texts,
        )
        for label, texts in (
            ("Archive owner", ("Signalforge released a production update.", "Production grew.")),
            ("Archive foreign", ("Signalforge production bottleneck.", "Production grew.")),
        )
    ]
    for item in sources:
        persist_research_source(integration_database_engine, item)
    source = sources[0]
    application = create_app(
        integration_api_settings.model_copy(update={"object_storage_root": tmp_path / "objects"})
    )
    application.dependency_overrides[get_workspace_context] = lambda: source.context
    query = {"query": "Signalforge production bottleneck"}
    route = "/api/v1/archive-search"
    with TestClient(application) as client:
        default = client.post(route, json=query)
        weighted = client.post(route, json={**query, "lexical_strategy": "weighted_or"})
        simple = client.post(route, json={**query, "lexical_strategy": "plain_or"})
        websearch = client.post(route, json={**query, "lexical_strategy": "websearch"})
        invalid = client.post(route, json={**query, "lexical_strategy": "random"})

    assert (
        default.status_code
        == weighted.status_code
        == simple.status_code
        == websearch.status_code
        == 200
    )
    assert invalid.status_code == 422
    assert default.json() == weighted.json()
    assert [item["chunk_id"] for item in weighted.json()["items"]] == [
        str(chunk.id) for chunk in source.chunks
    ]
    assert {item["chunk_id"] for item in simple.json()["items"]} == {
        str(chunk.id) for chunk in source.chunks
    }
    assert websearch.json()["items"] == []


def test_archive_search_finds_exact_tickers_and_literal_current_titles(
    integration_database_engine: Engine,
    integration_api_settings: ApiSettings,
    tmp_path: Path,
) -> None:
    engine = integration_database_engine
    title = "Grid letter 100%_Straße"
    source, foreign = (
        make_searchable_research_source(
            label=label,
            primary_text="Capacity expansion remained on track.",
            lexical_config_version=M1_PROCESSING_PROFILE.lexical_config_version,
        )
        for label in ("Archive metadata owner", "Archive metadata foreign")
    )
    for item in (source, foreign):
        persist_research_source(
            engine,
            replace(
                item,
                version=item.version.model_copy(update={"title": title, "username": "@Grid_IR"}),
            ),
        )

    application = create_app(
        integration_api_settings.model_copy(update={"object_storage_root": tmp_path / "objects"})
    )
    route = "/api/v1/archive-search"
    with TestClient(application) as client:
        application.dependency_overrides[get_workspace_context] = lambda: foreign.context
        assert (
            client.post(
                "/api/v1/companies", json={"name": "Foreign Grid", "ticker": "NGRID"}
            ).status_code
            == 201
        )
        application.dependency_overrides[get_workspace_context] = lambda: source.context
        created = client.post("/api/v1/companies", json={"name": "Northstar", "ticker": "NGRID"})
        assert created.status_code == 201
        company_id = created.json()["company_id"]
        assert (
            client.post(
                "/api/v1/companies", json={"name": "Other Grid", "ticker": "NGRID.A"}
            ).status_code
            == 201
        )
        assert (
            client.put(
                f"/api/v1/documents/{source.document.id}/companies",
                json={
                    "expected_document_version_id": str(source.version.id),
                    "expected_revision": 0,
                    "company_ids": [company_id],
                },
            ).status_code
            == 200
        )

        ticker_result = client.post(route, json={"query": "ngrid"})
        assert ticker_result.status_code == 200
        assert ticker_result.json()["companies"] == [created.json()]
        assert client.post(route, json={"query": "ngri"}).json()["companies"] == []
        filtered = client.post(route, json={"query": "ngrid", "source_attribution": "@grid_ir"})
        assert filtered.status_code == 200
        assert filtered.json()["companies"] == [created.json()]
        assert (
            client.post(route, json={"query": "ngrid", "source_attribution": "@grid%"}).json()[
                "companies"
            ]
            == []
        )
        for term, expected in (("@grid_ir", True), ("@missing", False)):
            passages = client.post(
                route, json={"query": "capacity expansion", "source_attribution": term}
            )
            assert passages.status_code == 200
            assert bool(passages.json()["items"]) is expected

        title_query = {
            "query": '"100%_straße"',
            "company_id": company_id,
            "source_attribution": "@grid_ir",
        }
        multi = {
            "query": title_query["query"],
            "company_ids": [str(uuid4()), company_id],
            "source_authors": ["Other author"],
            "source_handles": ["@other", "@GRID_IR"],
        }
        assert [
            hit["document_id"] for hit in client.post(route, json=multi).json()["documents"]
        ] == [str(source.document.id)]
        for one_miss in (
            {"company_ids": [str(uuid4()), str(uuid4())]},
            {"source_handles": ["@other", "@grid"]},
        ):
            assert (
                client.post(route, json={**multi, **one_miss}).json()["documents"]
                == client.post(route, json=multi).json()["documents"]
            )
            assert client.post(route, json={**multi, **one_miss, "query": "ngrid"}).json()[
                "companies"
            ] == [created.json()]
        neither = {**multi, "company_ids": [str(uuid4())], "source_handles": ["@other"]}
        assert client.post(route, json=neither).json()["documents"] == []
        title_result = client.post(route, json=title_query)
        assert title_result.status_code == 200
        assert title_result.json()["items"] == []
        assert [(hit["document_id"], hit["title"]) for hit in title_result.json()["documents"]] == [
            (str(source.document.id), title)
        ]
        assert client.post(route, json={"query": "100_"}).json()["documents"] == []
        for single_miss in ({"company_id": str(uuid4())}, {"source_attribution": "@missing"}):
            assert (
                client.post(route, json={**title_query, **single_miss}).json()["documents"]
                == title_result.json()["documents"]
            )
        for extra in (
            {"company_id": str(uuid4()), "source_attribution": "@missing"},
            {"published_from": (FIXTURE_TIME.date() + timedelta(days=1)).isoformat()},
        ):
            assert client.post(route, json={**title_query, **extra}).json()["documents"] == []


@pytest.mark.parametrize("mode", ["semantic", "hybrid"])
def test_semantic_archive_search_returns_canonical_passages_without_chat(
    mode: str,
    integration_database_engine: Engine,
    integration_api_settings: ApiSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = integration_database_engine
    passage = "The primary constraint on new deployments is a shortage of transformers."
    source, foreign = (
        make_searchable_source(label=label, primary_text=passage)
        for label in ("Semantic archive owner", "Semantic archive foreign")
    )
    source = replace(source, version=source.version.model_copy(update={"author_name": "Grid IR"}))
    for item in (source, foreign):
        persist_research_source(engine, item)
    fakes = install_provider_fakes(
        monkeypatch,
        hits=(
            DenseRetrievalHit(chunk_id=foreign.chunks[0].id, raw_score=0.99),
            DenseRetrievalHit(chunk_id=source.chunks[1].id, raw_score=0.98),
            DenseRetrievalHit(chunk_id=uuid4(), raw_score=0.97),
            DenseRetrievalHit(chunk_id=source.chunks[0].id, raw_score=0.96),
        ),
        statement=None,
    )
    application = create_app(make_m1_api_settings(integration_api_settings, tmp_path / "objects"))
    application.dependency_overrides[get_workspace_context] = lambda: source.context
    published_from = FIXTURE_TIME.date().isoformat()
    with TestClient(application) as client:
        response = client.post(
            "/api/v1/archive-search",
            json={
                "query": SEMANTIC_QUERY,
                "mode": mode,
                "published_from": published_from,
                "source_attribution": "grid ir",
            },
        )
    assert response.status_code == 200
    payload = response.json()
    assert payload["companies"] == payload["documents"] == []
    # In hybrid mode, the lower dense hit also matches "new" in the keyword lane.
    passage_index = 0 if mode == "hybrid" else 1
    expected = [str(chunk.id) for chunk in source.chunks]
    assert [item["chunk_id"] for item in payload["items"]] == (
        expected if mode == "hybrid" else expected[::-1]
    )
    assert payload["items"][passage_index]["page_number"] == 2
    assert payload["items"][passage_index]["passage"] == passage
    assert payload["items"][passage_index]["title"] == source.version.title
    assert fakes.embedding.requests[0].inputs[0].text == SEMANTIC_QUERY
    assert len(fakes.embedding.requests) == len(fakes.dense.queries) == 1
    assert fakes.dense.queries[0].filters.published_from == FIXTURE_TIME.date()
    assert fakes.dense.queries[0].filters.source_attribution == "grid ir"
    assert not fakes.generator.requests and not fakes.support.requests

    with Session(engine) as session:
        request_count = session.scalar(
            select(func.count())
            .select_from(ResearchRequestRow)
            .where(ResearchRequestRow.workspace_id == source.context.workspace_id)
        )
        operation = (
            session.scalars(
                select(ProviderOperationRow).where(
                    ProviderOperationRow.workspace_id == source.context.workspace_id
                )
            )
            .one()
            .to_domain()
        )
    assert request_count == 1
    assert operation.operation is ProviderOperationKind.ARCHIVE_QUERY_EMBEDDING
    assert operation.state is ProviderOperationState.SUCCEEDED
    assert operation.research_request_id is None
    assert operation.reserved_cost_micro_usd > 0


@pytest.mark.parametrize("mode", ["semantic", "hybrid"])
def test_archive_search_budget_rejection_precedes_all_provider_calls(
    mode: str,
    integration_database_engine: Engine,
    integration_api_settings: ApiSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = make_searchable_source(
        label="Archive budget guard", primary_text="Capacity expansion."
    )
    persist_research_source(integration_database_engine, source)
    fakes = install_provider_fakes(monkeypatch, hits=(), statement=None)
    settings = make_m1_api_settings(integration_api_settings, tmp_path / "objects").model_copy(
        update={"provider_monthly_budget_micro_usd": 1}
    )
    application = create_app(settings)
    application.dependency_overrides[get_workspace_context] = lambda: source.context
    with TestClient(application) as client:
        denied = client.post("/api/v1/archive-search", json={"query": SEMANTIC_QUERY, "mode": mode})
        keyword = client.post("/api/v1/archive-search", json={"query": "capacity expansion"})
    assert denied.status_code == 429
    assert denied.json()["error"]["message"] == "workspace provider budget exhausted"
    assert keyword.status_code == 200
    assert keyword.json()["items"][0]["document_id"] == str(source.document.id)
    assert not fakes.embedding.requests and not fakes.dense.queries


def test_hybrid_archive_fuses_shared_hits_and_preserves_scoped_metadata(
    integration_database_engine: Engine,
    integration_api_settings: ApiSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = with_chunk_texts(
        make_searchable_source(label="Hybrid owner", primary_text="Capacity expansion."),
        ("Capacity expansion.", "Capacity expansion."),
    )
    source = replace(
        source,
        version=source.version.model_copy(
            update={"title": "Capacity reference", "author_name": "Grid IR"}
        ),
    )
    foreign = make_searchable_source(label="Hybrid foreign", primary_text="Capacity expansion.")
    for item in (source, foreign):
        persist_research_source(integration_database_engine, item)
    shared = max(source.chunks, key=lambda chunk: chunk.id.int)
    fakes = install_provider_fakes(
        monkeypatch,
        hits=(
            DenseRetrievalHit(chunk_id=foreign.chunks[0].id, raw_score=0.99),
            DenseRetrievalHit(chunk_id=shared.id, raw_score=0.98),
        ),
        statement=None,
    )
    application = create_app(make_m1_api_settings(integration_api_settings, tmp_path / "objects"))
    application.dependency_overrides[get_workspace_context] = lambda: source.context
    with TestClient(application) as client:
        company = client.post(
            "/api/v1/companies", json={"name": "Capacity Grid", "ticker": "CAPACITY"}
        )
        company_id = company.json()["company_id"]
        assigned = client.put(
            f"/api/v1/documents/{source.document.id}/companies",
            json={
                "expected_document_version_id": str(source.version.id),
                "expected_revision": 0,
                "company_ids": [company_id],
            },
        )
        assert assigned.status_code == 200
        query = {
            "query": "capacity",
            "company_id": company_id,
            "source_attribution": "grid ir",
            "published_from": FIXTURE_TIME.date().isoformat(),
            "published_to": FIXTURE_TIME.date().isoformat(),
        }
        keyword = client.post("/api/v1/archive-search", json=query)
        hybrid = client.post("/api/v1/archive-search", json={**query, "mode": "hybrid"})
        assert keyword.status_code == hybrid.status_code == 200
        assert keyword.json()["items"][-1]["chunk_id"] == str(shared.id)
        payload = hybrid.json()
        assert payload["companies"] == keyword.json()["companies"] == [company.json()]
        assert payload["documents"] == keyword.json()["documents"]
        assert len(payload["documents"]) == 1
        assert [item["chunk_id"] for item in payload["items"]] == [
            str(shared.id),
            str(min(source.chunks, key=lambda chunk: chunk.id.int).id),
        ]
        assert payload["has_more"] is False
        assert all(item["document_id"] == str(source.document.id) for item in payload["items"])
        excluded = client.post(
            "/api/v1/archive-search",
            json={
                **query,
                "mode": "hybrid",
                "published_from": (FIXTURE_TIME.date() + timedelta(days=1)).isoformat(),
                "published_to": (FIXTURE_TIME.date() + timedelta(days=1)).isoformat(),
            },
        )
        assert excluded.status_code == 200
        assert excluded.json() == {
            "companies": [],
            "documents": [],
            "items": [],
            "has_more": False,
        }
    assert len(fakes.embedding.requests) == len(fakes.dense.queries) == 2
    assert not fakes.generator.requests and not fakes.support.requests


def test_hybrid_candidate_read_attaches_metadata_in_the_two_lane_queries(
    integration_database_engine: Engine,
) -> None:
    source = make_searchable_source(label="Hybrid query count", primary_text="Capacity expansion.")
    persist_research_source(integration_database_engine, source)
    query = build_lexical_search_query(
        query_text="capacity",
        filters=RetrievalFilters(),
        lexical_config_version=M1_PROCESSING_PROFILE.lexical_config_version,
        candidate_limit=21,
    )
    request = DenseQualificationRequest(
        provider_hits=(DenseRetrievalHit(chunk_id=source.chunks[0].id, raw_score=0.75),),
        filters=query.filters,
        lexical_config_version=query.lexical_config_version,
        embedding_config_version=M1_PROCESSING_PROFILE.embedding_config_version,
        dense_index_config_version=M1_PROCESSING_PROFILE.dense_index_config_version,
    )
    statements: list[str] = []

    def record_statement(*args: object) -> None:
        statements.append(str(args[2]))

    event.listen(integration_database_engine, "before_cursor_execute", record_statement)
    try:
        result = PostgresArchiveSearchReader(
            create_session_factory(integration_database_engine)
        ).read(source.context, query=query, request=request, metadata_term="capacity")
    finally:
        event.remove(integration_database_engine, "before_cursor_execute", record_statement)

    assert result.lexical[0].hit.chunk_id == result.dense[0].hit.chunk_id == source.chunks[0].id
    assert result.dense[0].hit.raw_score == 0.75
    assert result.lexical[0].title == result.dense[0].title == source.version.title
    # One query per lane and one each for company and title matches.
    reads = [each for each in statements if each.startswith(("SELECT", "WITH"))]
    assert len(reads) == 4
    # The vector lane also fixes its join order and restores the setting.
    others = [each for each in statements if each not in reads]
    assert [each.split()[0] for each in others] == ["SAVEPOINT", "SET", "ROLLBACK"]
