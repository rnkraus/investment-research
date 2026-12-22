"""Manual recovery through the real ledger and outbox, using only synthetic providers."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import Engine, select

from investment_research.infrastructure.database.outbox_delivery import (
    SqlAlchemyOutboxDeliveryRepository,
)
from investment_research.infrastructure.database.processing_retry import PostgresProcessingRecovery
from investment_research.infrastructure.database.sec_chunks import _publish
from investment_research.infrastructure.database.sec_extraction import SecHtmlExtractionService
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.infrastructure.database.unit_of_work import (
    create_capture_unit_of_work_factory,
    create_processing_unit_of_work_factory,
    create_provider_operation_unit_of_work_factory,
)
from investment_research.infrastructure.object_storage.local import LocalObjectStorage
from investment_research.infrastructure.operations.opentelemetry import create_operation_tracer
from investment_research.infrastructure.parsing.media import MediaAwareDocumentParser
from investment_research.infrastructure.search.openai import (
    OpenAIEmbeddingProviderConfigurationError,
)
from investment_research.modules.delivery.domain import OutboxKind, outbox_event_id
from investment_research.modules.delivery.persistence import OutboxEventRow
from investment_research.modules.documents.application import CaptureDocumentService
from investment_research.modules.documents.contracts import PastedTextCaptureInput
from investment_research.modules.operations.application import (
    ExecuteProviderOperationService,
    FinalizeProviderOperationService,
    ProviderBudgetPolicy,
    ProviderCostPolicy,
    ReserveProviderOperationService,
)
from investment_research.modules.operations.domain import ProviderOperationErrorCode
from investment_research.modules.operations.persistence import ProviderOperationRow
from investment_research.modules.processing.application import (
    M1_PROCESSING_PROFILE,
    ProcessingRunConflictError,
    ProcessingRunUnavailableError,
)
from investment_research.modules.processing.contracts import ParserLimits
from investment_research.modules.processing.domain import ProcessingState
from investment_research.modules.processing.indexing import IndexProcessingRunService
from investment_research.modules.processing.persistence import ChunkSetRow, ProcessingRunRow
from investment_research.modules.search.indexing import (
    DocumentEmbeddingAccountingProfile,
    IndexActiveChunksService,
)
from tests.fakes import RecordingProcessingDispatcher
from tests.integration.test_processing_service_postgresql import (
    CAPTURED_AT,
    ImmediatelyVisibleDenseIndexWriter,
    RecordingEmbeddingProvider,
    capture_fixture,
    make_processing_service,
)
from tests.integration.test_sec_confirmation_postgresql import workspace
from tests.integration.test_sec_html_extraction_postgresql import RestrictedParser, _capture


@pytest.mark.parametrize("kind", ["html", "pdf", "text"])
def test_failed_embedding_retry(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    engine = integration_database_engine
    sessions = create_session_factory(engine)
    if kind == "html":
        context, capture, _, storage, _ = _capture(engine, tmp_path, monkeypatch, "dense")
    else:
        context = workspace(engine)
        storage = LocalObjectStorage(tmp_path / "objects")
        if kind == "pdf":
            capture = capture_fixture(engine, context, storage, profile=M1_PROCESSING_PROFILE)
        else:
            capture = CaptureDocumentService(
                object_storage=storage,
                unit_of_work_factory=create_capture_unit_of_work_factory(sessions),
                max_upload_bytes=1024,
                processing_dispatcher=RecordingProcessingDispatcher(),
                processing_profile=M1_PROCESSING_PROFILE,
                clock=lambda: CAPTURED_AT,
            ).capture_text(
                context,
                PastedTextCaptureInput(
                    title="Synthetic",
                    language="en",
                    published_at=CAPTURED_AT,
                    available_at=CAPTURED_AT,
                    text="Synthetic research text.",
                ),
            )
    run = capture.processing_run_id
    version = capture.document_version_id

    def deliver(generation: int) -> None:
        with sessions.begin() as db:
            repo = SqlAlchemyOutboxDeliveryRepository(db, maximum_processing_attempts=3)
            key = outbox_event_id(
                context.workspace_id, OutboxKind.PROCESS_DOCUMENT, run, generation
            )
            event = repo.claim_due_event(context, event_id=key, now=datetime.now(UTC))
            assert event and event.lease_id
            assert repo.record_published(
                context, event_id=key, lease_id=event.lease_id, now=datetime.now(UTC)
            )

    deliver(0)
    if kind == "html":
        extraction = SecHtmlExtractionService(sessions, storage, RestrictedParser())
        extraction.extract(context, run)
        lease = uuid4()
        assert _publish(extraction, context, run, indexing_lease=lease)
    else:
        attempt = make_processing_service(
            engine,
            storage,
            limits=ParserLimits(max_pages=10, max_extracted_characters=100000),
            parser=MediaAwareDocumentParser(),
            timestamps=iter((datetime.now(UTC), datetime.now(UTC))),
            profile=M1_PROCESSING_PROFILE,
        ).process_attempt(context, run)
        assert attempt.owned_indexing_lease_id
        lease = attempt.owned_indexing_lease_id

    operations = create_provider_operation_unit_of_work_factory(sessions)
    embeddings = Mock()
    embeddings.embed.side_effect = OpenAIEmbeddingProviderConfigurationError(http_status=401)
    writer = ImmediatelyVisibleDenseIndexWriter()
    index = IndexProcessingRunService(
        unit_of_work_factory=create_processing_unit_of_work_factory(sessions),
        indexing_service=IndexActiveChunksService(
            embedding_provider=embeddings,
            dense_index_writer=writer,
            provider_operation_executor=ExecuteProviderOperationService(
                reservation_service=ReserveProviderOperationService(
                    operations, ProviderBudgetPolicy(monthly_limit_micro_usd=5000000)
                ),
                finalization_service=FinalizeProviderOperationService(operations),
                tracer=create_operation_tracer(service_name="retry-test", service_version="1"),
            ),
            embedding_accounting=DocumentEmbeddingAccountingProfile(
                provider="fake",
                model="test",
                cost_policy=ProviderCostPolicy(
                    input_micro_usd_per_million_units=20000, output_micro_usd_per_million_units=0
                ),
            ),
        ),
    )
    with pytest.raises(OpenAIEmbeddingProviderConfigurationError):
        index.index(context, run, owned_lease_id=lease)
    recovery = PostgresProcessingRecovery(sessions, enabled=True, include_sec_html=True)
    view = recovery.inspect(context, version)
    assert view.error_summary and "authentication" in view.error_summary
    assert view.retry is not None
    command = view.retry
    assert command.attempt == 1
    with pytest.raises(ProcessingRunUnavailableError):
        recovery.submit(workspace(engine), version, command)
    with pytest.raises(ProcessingRunConflictError):
        recovery.submit(context, version, command.model_copy(update={"attempt": 2}))
    if kind == "html":
        with pytest.raises(ProcessingRunUnavailableError):
            PostgresProcessingRecovery(sessions, True, False).submit(context, version, command)
    with sessions.begin() as db:
        row = db.get(ProcessingRunRow, run)
        assert row
        row.error_summary = "Dense indexing failed safely"
        operation = db.scalars(
            select(ProviderOperationRow).where(ProviderOperationRow.processing_run_id == run)
        ).one()
        operation.safe_error_code = ProviderOperationErrorCode.UNAVAILABLE
    with pytest.raises(ProcessingRunConflictError):
        recovery.submit(context, version, command)
    with sessions.begin() as db:
        operation = db.scalars(
            select(ProviderOperationRow).where(ProviderOperationRow.processing_run_id == run)
        ).one()
        operation.safe_error_code = ProviderOperationErrorCode.CONFIGURATION
        batch = db.scalars(select(ChunkSetRow).where(ChunkSetRow.processing_run_id == run)).one()
        batch.is_active = False
    assert recovery.inspect(context, version).retry is None
    with sessions.begin() as db:
        batch = db.scalars(select(ChunkSetRow).where(ChunkSetRow.processing_run_id == run)).one()
        batch.is_active = True
    assert "document API key" in (recovery.inspect(context, version).error_summary or "")

    def click() -> bool:
        try:
            assert recovery.submit(context, version, command).state == ProcessingState.INDEXING
            return True
        except ProcessingRunConflictError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(click) for _ in range(2)]
        assert sorted(f.result(timeout=10) for f in results) == [False, True]
    assert embeddings.embed.call_count == 1 and not writer.upsert_calls
    with sessions() as db:
        assert sorted(
            db.scalars(
                select(OutboxEventRow.generation).where(OutboxEventRow.processing_run_id == run)
            )
        ) == [0, 1]
    deliver(1)
    embeddings.embed.side_effect = RecordingEmbeddingProvider().embed
    completed = index.index(context, run)
    assert completed.state == ProcessingState.SEARCHABLE and completed.attempt_count == 2
    assert index.index(context, run) == completed and not click()
    assert len(embeddings.embed.call_args_list) == 2
    assert embeddings.embed.call_args_list[0] == embeddings.embed.call_args_list[1]
    assert len(writer.upsert_calls) == 1
