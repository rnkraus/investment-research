"""Private HTML handoff through real PostgreSQL accounting and fake vector I/O."""

from collections.abc import Sequence
from functools import partial
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.sec_chunks import (
    _publish,
    process_claimed_html,
    publish_html_chunks,
)
from investment_research.infrastructure.database.sec_extraction import SecHtmlExtractionService
from investment_research.infrastructure.database.sec_status import PostgresSecImportMonitor
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.infrastructure.database.unit_of_work import (
    create_processing_unit_of_work_factory,
    create_provider_operation_unit_of_work_factory,
)
from investment_research.infrastructure.operations.opentelemetry import create_operation_tracer
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import (
    ExecuteProviderOperationService,
    FinalizeProviderOperationService,
    ProviderBudgetExceededError,
    ProviderBudgetPolicy,
    ProviderCostPolicy,
    ReserveProviderOperationService,
)
from investment_research.modules.operations.domain import (
    ProviderOperation,
    ProviderOperationKind,
    ProviderOperationState,
    ProviderUsage,
)
from investment_research.modules.operations.persistence import SqlAlchemyProviderOperationRepository
from investment_research.modules.processing.application import (
    M1_PROCESSING_PROFILE,
    ProcessDocumentService,
    ProcessingRetryableError,
    ProcessingRunUnavailableError,
)
from investment_research.modules.processing.contracts import ParserLimits
from investment_research.modules.processing.domain import ProcessingState
from investment_research.modules.processing.indexing import IndexProcessingRunService
from investment_research.modules.processing.persistence import ChunkRow, ProcessingRunRow
from investment_research.modules.processing.ports import ParserTransportError
from investment_research.modules.search.application import dense_vector_id
from investment_research.modules.search.contracts import (
    DenseIndexWriteRequest,
    DenseIndexWriteResult,
    DenseVectorId,
    EmbeddingRequest,
    EmbeddingResult,
)
from investment_research.modules.search.indexing import (
    DocumentEmbeddingAccountingProfile,
    IndexActiveChunksService,
)
from investment_research.modules.search.ports import SearchProviderTransientError
from investment_research.modules.sec.html_extraction import ExtractionResult, ExtractRequest
from investment_research.modules.sec.persistence import SecHtmlExtractionRow
from investment_research.modules.sec.sources import SecSourceReuse, SecSourceUnavailableError
from tests.integration.test_processing_service_postgresql import RecordingEmbeddingProvider
from tests.integration.test_sec_confirmation_postgresql import workspace
from tests.integration.test_sec_html_extraction_postgresql import RestrictedParser, _capture
from tests.integration.test_sec_sources_postgresql import service, start
from tests.unit.test_sec_filing_service import SELECTION


@pytest.mark.parametrize("lost", [False, True])
def test_html_job_rechecks_ownership_and_replays_once(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lost: bool
) -> None:
    engine = integration_database_engine
    context, capture, _, storage, _ = _capture(engine, tmp_path, monkeypatch, "dense")
    run = capture.processing_run_id
    sessions = create_session_factory(engine)
    parser = Mock()
    extraction = SecHtmlExtractionService(sessions, storage, parser)
    fallback = Mock()
    original = Mock()

    def worker(enabled: bool) -> ProcessDocumentService:
        return ProcessDocumentService(
            parser=fallback,
            original_provider=original,
            unit_of_work_factory=create_processing_unit_of_work_factory(sessions),
            parser_limits=ParserLimits(max_pages=10, max_extracted_characters=2000000),
            profile=M1_PROCESSING_PROFILE,
            html_processor=partial(process_claimed_html, extraction) if enabled else None,
        )

    with pytest.raises(ProcessingRunUnavailableError):
        worker(False).process_attempt(context, run)
    processor = worker(True)
    parser.extract.side_effect = ParserTransportError("temporary")
    with pytest.raises(ProcessingRetryableError):
        processor.process_attempt(context, run)
    replacement = uuid4()

    def extract(body: bytes, request: ExtractRequest, *, deadline: float) -> ExtractionResult:
        result = RestrictedParser().extract(body, request, deadline=deadline)
        if lost:
            with sessions.begin() as db:
                db.execute(
                    update(ProcessingRunRow)
                    .where(
                        ProcessingRunRow.workspace_id == context.workspace_id,
                        ProcessingRunRow.id == run,
                    )
                    .values(lease_id=replacement)
                )
        return result

    parser.extract.side_effect = extract
    if lost:
        with pytest.raises(SecSourceUnavailableError):
            processor.process_attempt(context, run)
        with sessions() as db:
            assert db.get(SecHtmlExtractionRow, (context.workspace_id, run)) is None
            assert (
                db.scalar(select(ProcessingRunRow.lease_id).where(ProcessingRunRow.id == run))
                == replacement
            )
            assert db.scalar(select(ChunkRow).where(ChunkRow.processing_run_id == run)) is None
    else:
        first = processor.process_attempt(context, run)
        assert first.run.attempt_count == 2 and first.run.state == ProcessingState.LEXICAL_READY
        assert first.owned_indexing_lease_id == first.run.lease_id is not None
        repeated = processor.process_attempt(context, run)
        assert repeated.run == first.run and repeated.owned_indexing_lease_id is None
    assert parser.extract.call_count == 2
    fallback.parse.assert_not_called()
    original.open_for_processing.assert_not_called()


class PartialIndex:
    """Lose one acknowledged vector until the next successful upsert."""

    def __init__(self, owner: WorkspaceContext) -> None:
        self.owner = owner
        self.writes: list[DenseIndexWriteRequest] = []
        self.visible: set[DenseVectorId] = set()
        self.polls: list[tuple[DenseVectorId, ...]] = []

    def upsert(
        self, context: WorkspaceContext, request: DenseIndexWriteRequest
    ) -> DenseIndexWriteResult:
        assert context == self.owner
        self.writes.append(request)
        ids = tuple(vector.vector_id for vector in request.vectors)
        self.visible.add(ids[0])
        if len(self.writes) == 1:
            raise SearchProviderTransientError("lost acknowledgement")
        if len(self.writes) > 2:
            self.visible.update(ids)
        return DenseIndexWriteResult(vector_ids=ids)

    def fetch_visible(
        self,
        context: WorkspaceContext,
        vector_ids: Sequence[DenseVectorId],
        *,
        timeout_seconds: float | None = None,
    ) -> tuple[DenseVectorId, ...]:
        assert context == self.owner
        self.polls.append(tuple(vector_ids))
        return tuple(key for key in vector_ids if key in self.visible)


@pytest.mark.parametrize("blocked", [False, True])
def test_sec_dense_indexing(
    integration_database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    blocked: bool,
) -> None:
    result = index_synthetic_html(integration_database_engine, tmp_path, monkeypatch, blocked)
    assert (result is None) == blocked
    if result:
        context, (prose, _) = result
        replay = service(integration_database_engine).reserve(
            context, start(integration_database_engine, context, html=True)
        )
        assert isinstance(replay, SecSourceReuse)
        assert replay.document_version_id == prose.document_version_id
        assert replay.processing_state == ProcessingState.SEARCHABLE
        with Session(integration_database_engine) as db:
            assert (
                db.scalars(
                    select(ProcessingRunRow.id).where(
                        ProcessingRunRow.document_version_id == replay.document_version_id
                    )
                ).one()
                == prose.processing_run_id
            )


def index_synthetic_html(
    engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    blocked: bool = False,
    *,
    cell_text: str = "12%",
    quarterly: bool = False,
) -> tuple[WorkspaceContext, tuple[ChunkRow, ...]] | None:
    """Return only fully indexed HTML chunks for downstream retrieval probes."""
    context, capture, _, storage, _ = _capture(
        engine, tmp_path, monkeypatch, "dense", cell_text=cell_text, quarterly=quarterly
    )
    sessions = create_session_factory(engine)
    service = SecHtmlExtractionService(sessions, storage, RestrictedParser())
    run = capture.processing_run_id
    lease = uuid4()
    service.extract(context, run)
    with pytest.raises(SecSourceUnavailableError):
        publish_html_chunks(service, context, run)
    batch = _publish(service, context, run, indexing_lease=lease)
    assert batch
    with Session(engine) as db:
        chunks = db.scalars(
            select(ChunkRow).where(ChunkRow.chunk_set_id == batch).order_by(ChunkRow.ordinal)
        ).all()
    assert [item.text for item in chunks] == [
        "Revenue & profit\n📊 Operating margins grew.",
        cell_text,
    ]
    expected = tuple(
        dense_vector_id(
            context,
            chunk_id=item.id,
            embedding_config_version=M1_PROCESSING_PROFILE.embedding_config_version,
        )
        for item in chunks
    )

    def ledger() -> Sequence[ProviderOperation]:
        with Session(engine) as db:
            return SqlAlchemyProviderOperationRepository(db).list_by_correlation_id(context, run)

    # The fake tariff charges one micro-dollar per UTF-8 byte. Budget for
    # the initial failure, retry and visibility recovery even for large cells.
    attempt_cost = sum(len(c.text.encode()) for c in chunks)

    class Embeddings(RecordingEmbeddingProvider):
        def embed(self, request: EmbeddingRequest) -> EmbeddingResult:
            # A separate transaction must see the reservation before every attempt.
            entries = ledger()
            assert len(entries) == len(self.calls) + 1
            operation = entries[-1]
            assert operation.state == ProviderOperationState.STARTED
            assert operation.processing_run_id == run
            assert operation.operation == ProviderOperationKind.DOCUMENT_EMBEDDING
            assert operation.reserved_cost_micro_usd == attempt_cost
            assert [(i.input_id, i.text) for i in request.inputs] == [
                (c.id, c.text) for c in chunks
            ]
            result = super().embed(request)
            if len(self.calls) == 1:
                raise SearchProviderTransientError("temporary outage")
            return result.model_copy(update={"usage": ProviderUsage(input_units=7, output_units=0)})

    embeddings = Embeddings()
    writer = PartialIndex(context)
    operations = create_provider_operation_unit_of_work_factory(sessions)
    executor = ExecuteProviderOperationService(
        reservation_service=ReserveProviderOperationService(
            operations,
            ProviderBudgetPolicy(monthly_limit_micro_usd=0 if blocked else 3 * attempt_cost),
        ),
        finalization_service=FinalizeProviderOperationService(operations),
        tracer=create_operation_tracer(service_name="sec-index-test", service_version="1"),
    )
    clock = 0.0

    def advance(delay: float) -> None:
        nonlocal clock
        clock += delay

    index = IndexProcessingRunService(
        unit_of_work_factory=create_processing_unit_of_work_factory(sessions),
        indexing_service=IndexActiveChunksService(
            embedding_provider=embeddings,
            dense_index_writer=writer,
            provider_operation_executor=executor,
            embedding_accounting=DocumentEmbeddingAccountingProfile(
                provider="fake",
                model="test-embedding",
                cost_policy=ProviderCostPolicy(
                    input_micro_usd_per_million_units=1_000_000,
                    output_micro_usd_per_million_units=0,
                ),
            ),
            readiness_timeout_seconds=1,
            poll_interval_seconds=0.5,
            retry_delay_seconds=0,
            monotonic_clock=lambda: clock,
            sleeper=advance,
        ),
    )
    with pytest.raises(ProcessingRunUnavailableError):
        index.index(workspace(engine), run, owned_lease_id=lease)
    assert not ledger()
    if blocked:
        with pytest.raises(ProviderBudgetExceededError):
            index.index(context, run, owned_lease_id=lease)
        assert not ledger() and not embeddings.calls and not writer.writes
        with Session(engine) as db:
            assert (
                db.scalar(select(ProcessingRunRow.state).where(ProcessingRunRow.id == run))
                == ProcessingState.FAILED
            )
        assert PostgresSecImportMonitor(sessions).archived_files(
            context, SELECTION.accession_number
        ) == {"letter.htm": "PROCESSING_FAILED"}
        return None

    with pytest.raises(ProcessingRetryableError):
        index.index(context, run, owned_lease_id=lease)
    assert writer.visible == {expected[0]}
    assert writer.polls == [expected, expected[1:]]
    assert len(embeddings.calls) == len(writer.writes) == 2
    with Session(engine) as db:
        assert (
            db.scalar(select(ProcessingRunRow.state).where(ProcessingRunRow.id == run))
            == ProcessingState.INDEXING
        )

    completed = index.index(context, run)
    assert completed.state == ProcessingState.SEARCHABLE
    assert completed.attempt_count == 2
    assert index.index(context, run) == completed
    assert writer.visible == set(expected)
    assert writer.polls == [expected, expected[1:], expected]
    assert writer.writes == [writer.writes[0]] * 3
    assert len(embeddings.calls) == 3
    for vector, chunk, key in zip(writer.writes[0].vectors, chunks, expected, strict=True):
        assert vector.vector_id == key and vector.chunk_id == chunk.id
        assert (
            vector.chunk_set_id == batch
            and vector.document_version_id == capture.document_version_id
        )
    failed, first, second = ledger()
    assert failed.state == ProviderOperationState.FAILED
    for successful in (first, second):
        assert successful.state == ProviderOperationState.SUCCEEDED
        assert successful.actual_cost_micro_usd == 7
    return context, tuple(chunks)
