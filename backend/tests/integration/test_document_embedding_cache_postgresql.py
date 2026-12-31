"""Verify durable vector reuse and deletion isolation using synthetic documents."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import Engine, select, update

from investment_research.bootstrap import WorkerContainer
from investment_research.infrastructure.database.document_deletion import (
    create_document_deletion_unit_of_work_factory,
)
from investment_research.infrastructure.database.embedding_cache import (
    PostgresDocumentEmbeddingCache,
)
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.infrastructure.object_storage.local import LocalObjectStorage
from investment_research.modules.documents.deletion import (
    PurgeDocumentService,
    RequestDocumentDeletionService,
)
from investment_research.modules.documents.deletion_contracts import DeleteDocumentsCommand
from investment_research.modules.processing.persistence import SqlAlchemyProcessingRepository
from investment_research.modules.search.contracts import M1_EMBEDDING_MODEL, EmbeddingResult
from investment_research.modules.search.embedding_cache import CacheScope
from investment_research.modules.search.persistence import DocumentEmbeddingCacheRow
from scripts import compare_pdf_dense, pdf_embedding_probe
from tests.integration.factories import make_research_source, persist_research_source
from tests.integration.test_document_deletion_postgresql import (
    PURGE_TIME,
    persist_related_source,
    related_source,
)
from tests.unit.test_compare_pdf_dense import response
from tests.unit.test_processing_indexing import (
    make_provider_operation_executor,
    make_run,
    make_service,
)


def test_document_embedding_cache_scope_lifecycle(
    integration_database_engine: Engine, tmp_path: Path
) -> None:
    engine = integration_database_engine
    source = make_research_source()
    retained = related_source(source)
    foreign = make_research_source()
    persist_research_source(engine, source)
    persist_related_source(engine, retained)
    persist_research_source(engine, foreign)
    factory = create_session_factory(engine)
    cache = PostgresDocumentEmbeddingCache(factory)
    scope = CacheScope(source.context, source.processing_run.id)
    other = CacheScope(retained.context, retained.processing_run.id)
    key = bytes(32)
    vector = (0.123456789012345,) * 1536
    cache.write(scope, {key: vector})
    cache.write(scope, {key: vector})
    # A new service and database connection must see the exact original vector.
    cache = PostgresDocumentEmbeddingCache(create_session_factory(engine))
    assert cache.read(scope, {key}) == {key: vector}
    assert cache.read(other, {key}) == {}
    assert cache.read(CacheScope(foreign.context, foreign.processing_run.id), {key}) == {}
    cache.write(other, {key: vector})
    for denied in (
        CacheScope(foreign.context, scope.run_id),
        CacheScope(source.context, scope.run_id, uuid4()),
    ):
        with pytest.raises(ValueError, match="inactive"):
            cache.read(denied, {key})
        with pytest.raises(ValueError, match="inactive"):
            cache.write(denied, {key: vector})

    storage = LocalObjectStorage(tmp_path)
    storage.store_immutable(
        source.context, source.original.storage_key, BytesIO(b"synthetic original")
    )
    uow = create_document_deletion_unit_of_work_factory(factory)
    RequestDocumentDeletionService(uow, clock=lambda: PURGE_TIME).request(
        source.context, DeleteDocumentsCommand(document_ids=(source.document.id,))
    )
    with pytest.raises(ValueError, match="inactive"):
        cache.read(scope, {key})
    with pytest.raises(ValueError, match="inactive"):
        cache.write(scope, {key: vector})
    PurgeDocumentService(uow, storage, clock=lambda: PURGE_TIME).purge(
        source.context, source.document.id
    )
    row = DocumentEmbeddingCacheRow
    with factory() as db:
        assert db.scalars(
            select(row.document_version_id).where(row.workspace_id == source.context.workspace_id)
        ).all() == [retained.version.id]
    assert cache.read(other, {key}) == {key: vector}
    with factory.begin() as db:
        db.execute(
            update(row)
            .where(row.document_version_id == retained.version.id)
            .values(input_key=b"x" * 32)
        )
    with pytest.raises(ValueError, match="checksum"):
        cache.read(other, {b"x" * 32})


def test_document_embedding_cache_from_comparison_to_leased_index(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    source = make_research_source()
    persist_research_source(engine, source)
    worker = MagicMock(spec=WorkerContainer)
    worker.settings.environment = "development"
    worker.settings.runtime_location = "container"
    worker.database_engine = engine
    worker.session_factory = create_session_factory(engine)
    worker.identity_context_provider.resolve.return_value = source.context
    worker.provider_operation_executor = make_provider_operation_executor()
    provider = worker.embedding_provider
    provider.model = M1_EMBEDDING_MODEL
    provider.embedding_config_version = pdf_embedding_probe.PROFILE
    provider.client.max_retries = 0
    provider.embed.side_effect = response
    run_id = source.processing_run.id
    text = source.chunks[0].text
    _, request = compare_pdf_dense.batches({run_id: {text: uuid4()}})[0]
    line = f"{run_id} {request.model_dump_json()}\n"
    output = StringIO()
    with patch("sys.stdin", StringIO("50\n" + line + line)), patch("sys.stdout", output):
        pdf_embedding_probe.run(worker, document_cache=True)
    _, first, second = output.getvalue().splitlines()
    assert EmbeddingResult.model_validate_json(first).usage.input_units == 1
    assert EmbeddingResult.model_validate_json(second).usage.input_units == 0
    provider.embed.assert_called_once()
    worker.provider_operation_executor.execute.assert_called_once()

    run = make_run().model_copy(
        update={
            "id": uuid4(),
            "workspace_id": source.context.workspace_id,
            "document_version_id": source.version.id,
            "lease_expires_at": datetime.now(UTC) + timedelta(minutes=5),
        }
    )
    sessions = create_session_factory(engine)
    with sessions.begin() as db:
        SqlAlchemyProcessingRepository(db).add_run(source.context, run)
    service, calls, writer, _, executor = make_service()
    service = replace(service, embedding_cache=PostgresDocumentEmbeddingCache(sessions))
    chunk = source.chunks[0].model_copy(
        update={
            "id": uuid4(),
            "processing_run_id": run.id,
            "chunk_set_id": uuid4(),
        }
    )
    service.index(source.context, run, [chunk])
    assert not calls.calls
    executor.execute.assert_not_called()
    vector = writer.upsert_calls[0][1].vectors[0]
    assert vector.values == response(request).vectors[0].values
    assert vector.chunk_id == chunk.id
    for changed in (
        {"lease_id": uuid4()},
        {"embedding_config_version": "new-embedding-version"},
    ):
        with pytest.raises(ValueError, match="inactive"):
            service.index(source.context, run.model_copy(update=changed), [chunk])
    assert len(writer.upsert_calls) == 1
    executor.execute.assert_not_called()
