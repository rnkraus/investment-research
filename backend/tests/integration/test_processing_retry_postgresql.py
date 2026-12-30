"""Manual recovery through the real ledger and outbox, using only synthetic providers."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID, uuid4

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
    ProcessingProfile,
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
from investment_research.modules.sec.html_extraction import (
    CSS_RETRY_RUN_PARSER,
    NORMALIZATION,
    PREVIOUS_RUN_PARSER,
    RUN_PARSER,
)
from investment_research.modules.sec.persistence import SecHtmlExtractionRow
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
    budget = ProviderBudgetPolicy(1000000)
    if kind == "pdf":
        estimate = recovery.preview_pdf(context, version, run, budget)
        assert estimate.document_version_id == version and estimate.active_run_id == run
        assert estimate.projected_chunks
        assert 0 < estimate.projected_chunks <= estimate.current_chunks
        assert 0 < estimate.single_pass_micro_usd <= estimate.with_retries_micro_usd
        assert estimate.preview_cost_micro_usd == 0
        assert recovery.preview_pdf(context, version, run, budget) == estimate
        assert (
            recovery.preview_pdf(context, version, run, ProviderBudgetPolicy(0)).remaining_micro_usd
            == 0
        )
        assert recovery.inspect(context, version).processing_run_id == run
        with pytest.raises(ProcessingRunUnavailableError):
            recovery.preview_pdf(workspace(engine), version, run, budget)
        with pytest.raises(ProcessingRunUnavailableError):
            recovery.preview_pdf(context, version, uuid4(), budget)
        with sessions.begin() as db:
            batch = db.scalars(
                select(ChunkSetRow).where(ChunkSetRow.processing_run_id == run)
            ).one()
            batch.is_active = False
        with pytest.raises(ProcessingRunUnavailableError):
            recovery.preview_pdf(context, version, run, budget)
    else:
        with pytest.raises(ProcessingRunUnavailableError):
            recovery.preview_pdf(context, version, run, budget)
    if kind != "html":
        with pytest.raises(ProcessingRunUnavailableError):
            recovery.preview_html(context, version, budget)
        return
    with pytest.raises(ProcessingRunUnavailableError):
        recovery.preview_html(context.model_copy(update={"workspace_id": uuid4()}), version, budget)
    assert not recovery.preview_html(context, version, budget)["upgrade_available"]
    # Simulate the next preview release without mutating immutable extraction records.
    monkeypatch.setattr(
        "investment_research.infrastructure.database.processing_retry.RUN_PARSER",
        "sec-text-vNext:selectolax-1.0.2",
    )
    preview = recovery.preview_html(context, version, budget)
    assert preview["upgrade_available"] and preview["current_parser"] == RUN_PARSER
    assert preview["target_parser"] == "sec-text-vNext:selectolax-1.0.2"
    assert 0 <= int(preview["remaining_micro_usd"]) <= budget.monthly_limit_micro_usd
    assert preview["preview_cost_micro_usd"] == 0 and preview["can_submit"]
    assert preview == recovery.preview_html(context, version, budget)
    assert recovery.inspect(context, version).processing_run_id == run
    assert len(writer.upsert_calls) == 1 and embeddings.embed.call_count == 2

    from investment_research.modules.processing.persistence import SqlAlchemyProcessingRepository

    predecessor = run

    def queue(key: UUID, expected: UUID = predecessor) -> UUID:
        return recovery.queue_html(context, version, budget, expected_run=expected, request_id=key)

    def active(old: UUID, new: UUID) -> None:
        assert recovery.inspect(context, version).processing_run_id == old
        with sessions() as db:
            repo = SqlAlchemyProcessingRepository(db)
            assert repo.list_active_chunks(context, old)
            assert not repo.list_active_chunks(context, new)

    with pytest.raises(ProcessingRunUnavailableError):
        recovery.queue_html(
            context.model_copy(update={"workspace_id": uuid4()}),
            version,
            budget,
            expected_run=predecessor,
            request_id=uuid4(),
        )
    with pytest.raises(ProcessingRunConflictError):
        queue(uuid4(), uuid4())
    with pytest.raises(ProcessingRunConflictError):
        recovery.queue_html(
            context, version, ProviderBudgetPolicy(0), expected_run=predecessor, request_id=uuid4()
        )
    with pytest.raises(ProcessingRunConflictError):
        recovery.queue_html(
            context,
            version,
            budget,
            expected_run=predecessor,
            request_id=uuid4(),
            expected_parser="stale-version",
        )
    for fail in (True, False):
        key = uuid4()
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = [pool.submit(queue, key) for _ in range(2)]
            run = first.result(timeout=10)
            assert second.result(timeout=10) == run
        with sessions() as db:
            assert list(
                db.scalars(
                    select(OutboxEventRow.generation).where(OutboxEventRow.processing_run_id == run)
                )
            ) == [0]
        assert queue(key) == run
        assert not recovery.preview_html(context, version, budget)["can_submit"]
        with pytest.raises(ProcessingRunConflictError):
            queue(key, uuid4())
        with pytest.raises(ProcessingRunConflictError):
            queue(uuid4())
        deliver(0)
        extraction.extract(context, run)
        lease = uuid4()
        assert _publish(extraction, context, run, indexing_lease=lease)
        active(predecessor, run)
        if fail:
            embeddings.embed.side_effect = OpenAIEmbeddingProviderConfigurationError(
                http_status=401
            )
            with pytest.raises(OpenAIEmbeddingProviderConfigurationError):
                index.index(context, run, owned_lease_id=lease)
            active(predecessor, run)
        else:
            embeddings.embed.side_effect = RecordingEmbeddingProvider().embed
            assert (
                index.index(context, run, owned_lease_id=lease).state == ProcessingState.SEARCHABLE
            )
            active(run, predecessor)
        assert queue(key) == run


@pytest.mark.parametrize(
    "case", ["format", "sparse", "current", "previous", "v39", "tampered", "unknown"]
)
def test_failed_html_retry(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    engine = integration_database_engine
    sessions = create_session_factory(engine)
    context, capture, _, storage, body = _capture(engine, tmp_path, monkeypatch, "font")
    run, version = capture.processing_run_id, capture.document_version_id
    scope = context.workspace_id
    with sessions.begin() as db:
        repo = SqlAlchemyOutboxDeliveryRepository(db, maximum_processing_attempts=3)
        key = outbox_event_id(scope, OutboxKind.PROCESS_DOCUMENT, run, 0)
        event = repo.claim_due_event(context, event_id=key, now=datetime.now(UTC))
        assert event and event.lease_id
        assert repo.record_published(
            context, event_id=key, lease_id=event.lease_id, now=datetime.now(UTC)
        )
        row = db.get(ProcessingRunRow, run)
        assert row
        row.state = ProcessingState.FAILED
        row.attempt_count = 1
        row.started_at = row.completed_at = datetime.now(UTC)
        row.error_summary = "SEC HTML requires review"
        if case == "previous":
            row.parser_version = PREVIOUS_RUN_PARSER
        elif case == "v39":
            row.parser_version = "sec-text-v3.9:selectolax-1.0.2"
        elif case == "unknown":
            row.parser_version = "sec-text-v3.1:selectolax-1.0.2"
        elif case != "current":
            row.parser_version = CSS_RETRY_RUN_PARSER
        warnings = {"unsupported_css": 1}
        if case == "sparse":
            warnings.update(sparse_text=1, image_omitted=28)
        db.add(
            SecHtmlExtractionRow(
                workspace_id=scope,
                processing_run_id=run,
                document_version_id=version,
                original_sha256="0" * 64 if case == "tampered" else sha256(body).hexdigest(),
                parser_version=row.parser_version.replace(":", "/"),
                normalization_version=NORMALIZATION,
                status="REVIEW_REQUIRED",
                block_manifest=[],
                diagnostics=dict(
                    input_bytes=len(body),
                    nodes=12,
                    text_nodes=3,
                    included_nodes=2,
                    excluded={"hidden_attribute": 1},
                    warnings=warnings,
                    candidates=3,
                    output_characters=19,
                    output_blocks=2,
                    withheld_ordinals=[],
                ),
            )
        )
    recovery = PostgresProcessingRecovery(sessions, enabled=True, include_sec_html=True)
    view = recovery.inspect(context, version)
    assert view.error_summary
    if case not in {"format", "previous", "v39"}:
        assert view.retry is None
        if case == "sparse":
            assert "images" in view.error_summary
        return
    assert "formatting" in view.error_summary
    command = view.retry
    assert command is not None and command.action == "reparse_html"
    assert PostgresProcessingRecovery(sessions, False, True).inspect(context, version).retry is None
    with pytest.raises(ProcessingRunUnavailableError):
        recovery.submit(workspace(engine), version, command)
    with pytest.raises(ProcessingRunUnavailableError):
        PostgresProcessingRecovery(sessions, True, False).submit(context, version, command)
    for change in ({"attempt": 2}, {"action": None}, {"processing_run_id": uuid4()}):
        with pytest.raises(ProcessingRunConflictError):
            recovery.submit(context, version, command.model_copy(update=change))

    def click() -> bool:
        try:
            result = recovery.submit(context, version, command)
            assert result.state == ProcessingState.CAPTURED and result.processing_run_id != run
            return True
        except ProcessingRunConflictError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(click) for _ in range(2)]
        assert sorted(f.result(timeout=10) for f in results) == [False, True]
    latest = recovery.inspect(context, version)
    assert latest.retry is None and latest.state == ProcessingState.CAPTURED
    new_id = latest.processing_run_id
    with sessions() as db:
        previous = db.get(ProcessingRunRow, run)
        current = db.get(ProcessingRunRow, new_id)
        assert previous and previous.state == ProcessingState.FAILED and previous.attempt_count == 1
        assert current and current.parser_version == RUN_PARSER and current.attempt_count == 0
        assert db.get(SecHtmlExtractionRow, (scope, run))
        assert db.get(
            OutboxEventRow, outbox_event_id(scope, OutboxKind.PROCESS_DOCUMENT, new_id, 0)
        )
        assert not db.scalar(
            select(ProviderOperationRow).where(ProviderOperationRow.workspace_id == scope)
        )
    extraction = SecHtmlExtractionService(sessions, storage, RestrictedParser())
    assert extraction.extract(context, new_id).status == "SUCCESS"
    assert _publish(extraction, context, new_id, indexing_lease=uuid4())
    assert not click()


def test_confirm_pdf_upgrade(integration_database_engine: Engine, tmp_path: Path) -> None:
    from functools import partial

    from investment_research.infrastructure.database.pdf_upgrade import process_claimed_pdf
    from investment_research.infrastructure.evidence.sec_members import _members
    from investment_research.infrastructure.search.sec_lexical import MixedRetrievalProbe
    from investment_research.modules.documents.domain import SourceLocatorKind
    from investment_research.modules.processing.application import ProcessDocumentService
    from investment_research.modules.processing.contracts import ParsedBlockV2, ParsedPdfDocument
    from investment_research.modules.processing.domain import StructureBlockType
    from investment_research.modules.processing.pdf_preview import ConfirmPdfUpgrade
    from investment_research.modules.processing.persistence import (
        ChunkSourceRangeRow,
        StructureBlockRow,
    )
    from investment_research.modules.research.citable_unit_contracts import CitableUnitError
    from investment_research.modules.research.contracts import (
        CanonicalCandidateSource,
        UnvalidatedEvidenceReference,
    )
    from investment_research.modules.search.contracts import LexicalSearchQuery
    from investment_research.modules.search.domain import RetrievalFilters

    engine = integration_database_engine
    sessions = create_session_factory(engine)
    context = workspace(engine)
    storage = LocalObjectStorage(tmp_path / "objects")
    capture = capture_fixture(engine, context, storage, profile=M1_PROCESSING_PROFILE)
    version, run = capture.document_version_id, capture.processing_run_id
    limits = ParserLimits(max_pages=10, max_extracted_characters=100000)
    source_parser = Mock(parser_version=M1_PROCESSING_PROFILE.parser_version)
    texts = ("Revenue increased.", "Margins improved.")
    source_parser.parse.return_value = ParsedPdfDocument(
        physical_page_count=1,
        blocks=tuple(
            ParsedBlockV2(
                ordinal=i,
                source_locator_kind=SourceLocatorKind.PDF_PAGE,
                page_number=1,
                block_type=StructureBlockType.PARAGRAPH,
                text=value,
                start_character=i * 20,
                end_character=i * 20 + len(value),
            )
            for i, value in enumerate(texts)
        ),
    )
    query = LexicalSearchQuery(
        normalized_query="margins",
        filters=RetrievalFilters(),
        lexical_config_version=M1_PROCESSING_PROFILE.lexical_config_version,
        candidate_limit=2,
    )
    initial = make_processing_service(
        engine,
        storage,
        limits=limits,
        parser=source_parser,
        timestamps=iter((datetime.now(UTC), datetime.now(UTC))),
        profile=M1_PROCESSING_PROFILE,
    )
    attempt = initial.process_attempt(context, run)
    index, embeddings = _fake_pdf_index(engine)
    assert (
        index.index(context, run, owned_lease_id=attempt.owned_indexing_lease_id).state
        == ProcessingState.SEARCHABLE
    )
    with sessions() as db:
        (legacy,) = MixedRetrievalProbe(db).search(context, query)
        assert legacy.text == texts[1]
    disabled = PostgresProcessingRecovery(sessions, True, False)
    service = PostgresProcessingRecovery(sessions, True, False, enable_pdf_upgrade=True)
    budget = ProviderBudgetPolicy(1000000)
    assert not disabled.preview_pdf(context, version, run, budget).can_submit
    preview = service.preview_pdf(context, version, run, budget)
    assert preview.can_submit and not preview.pending_run_id
    confirm = ConfirmPdfUpgrade(
        request_id=uuid4(),
        expected_run=run,
        confirmed=True,
        preview_config=preview.preview_config,
        embedding_config_version=preview.embedding_config_version,
        with_retries_micro_usd=preview.with_retries_micro_usd,
    )
    with pytest.raises(ProcessingRunUnavailableError):
        disabled.queue_pdf(context, version, budget, confirm)
    with pytest.raises(ProcessingRunUnavailableError):
        service.queue_pdf(workspace(engine), version, budget, confirm)
    with pytest.raises(ProcessingRunConflictError):
        service.queue_pdf(context, version, ProviderBudgetPolicy(0), confirm)
    for field in ("preview_config", "embedding_config_version", "with_retries_micro_usd"):
        with pytest.raises(ProcessingRunConflictError):
            service.queue_pdf(
                context,
                version,
                budget,
                confirm.model_copy(update={field: 999 if field.endswith("usd") else "changed"}),
            )
    parser, original = Mock(), Mock()
    worker = ProcessDocumentService(
        parser=parser,
        original_provider=original,
        unit_of_work_factory=create_processing_unit_of_work_factory(sessions),
        parser_limits=limits,
        pdf_processor=partial(process_claimed_pdf, sessions),
        profile=M1_PROCESSING_PROFILE,
    )

    def active() -> UUID:
        with sessions() as db:
            return db.scalars(
                select(ChunkSetRow.processing_run_id).where(
                    ChunkSetRow.document_version_id == version, ChunkSetRow.is_active.is_(True)
                )
            ).one()

    for outcome in ("expired", "failure", "success"):
        command = confirm.model_copy(update={"request_id": uuid4()})
        key = service.queue_pdf(context, version, budget, command)
        assert service.queue_pdf(context, version, budget, command) == key
        with pytest.raises(ProcessingRunConflictError):
            service.queue_pdf(context, version, budget, confirm)
        pending = service.preview_pdf(context, version, run, budget)
        assert not pending.can_submit and pending.pending_run_id == key
        with sessions() as db:
            assert db.scalars(
                select(OutboxEventRow).where(OutboxEventRow.processing_run_id == key)
            ).one()
        with pytest.raises(ProcessingRunUnavailableError):
            initial.process_attempt(context, key)
        staged = worker.process_attempt(context, key)
        assert staged.owned_indexing_lease_id and active() == run
        with sessions() as db:
            assert tuple(MixedRetrievalProbe(db).search(context, query)) == (legacy,)
        assert not parser.mock_calls and not original.mock_calls
        if outcome == "expired":
            from datetime import timedelta

            with sessions.begin() as db:
                candidate_run = db.get(ProcessingRunRow, key)
                assert candidate_run is not None
                candidate_run.lease_expires_at = datetime.now(UTC) + timedelta(seconds=1)
            future = IndexProcessingRunService(
                unit_of_work_factory=create_processing_unit_of_work_factory(sessions),
                indexing_service=Mock(),
                clock=lambda: datetime.now(UTC) + timedelta(minutes=10),
            )
            assert future.index(context, key).state == ProcessingState.FAILED
            assert active() == run and service.preview_pdf(context, version, run, budget).can_submit
        elif outcome == "failure":
            embeddings.embed.side_effect = OpenAIEmbeddingProviderConfigurationError(
                http_status=401
            )
            with pytest.raises(OpenAIEmbeddingProviderConfigurationError):
                index.index(context, key, owned_lease_id=staged.owned_indexing_lease_id)
            assert active() == run and service.preview_pdf(context, version, run, budget).can_submit
        else:
            embeddings.embed.side_effect = RecordingEmbeddingProvider().embed
            result = index.index(context, key, owned_lease_id=staged.owned_indexing_lease_id)
            assert result.state == ProcessingState.SEARCHABLE and active() == key
            with pytest.raises(ProcessingRunConflictError):
                service.queue_pdf(context, version, budget, confirm)
            assert service.queue_pdf(context, version, budget, command) == key
            with sessions() as db:
                block = StructureBlockRow
                before = db.execute(
                    select(
                        block.text, block.page_number, block.start_character, block.end_character
                    )
                    .where(block.processing_run_id == run)
                    .order_by(block.ordinal)
                ).all()
                after = db.execute(
                    select(
                        block.text, block.page_number, block.start_character, block.end_character
                    )
                    .where(block.processing_run_id == key)
                    .order_by(block.ordinal)
                ).all()
                assert before == after and len(before) == preview.current_chunks
                assert len(
                    db.scalars(
                        select(ChunkSourceRangeRow).where(
                            ChunkSourceRangeRow.processing_run_id == key
                        )
                    ).all()
                ) == len(before)

                (hit,) = MixedRetrievalProbe(db).search(context, query)
                assert hit.text == "\n".join(texts)
                candidate = CanonicalCandidateSource(
                    retrieval_candidate_id=uuid4(), **hit.model_dump(exclude={"raw_score"})
                )
                (binding,) = _members(db, context, (candidate,))
                quote = UnvalidatedEvidenceReference(
                    retrieval_candidate_id=candidate.retrieval_candidate_id,
                    start_character=hit.text.index("Margins"),
                    end_character=len(hit.text),
                    exact_text=texts[1],
                )
                ref = binding.replay(quote)
                assert ref.page_number == 1 and ref.start_character == 0
                assert ref.structure_block_id == binding.members[1].block.id
                with pytest.raises(CitableUnitError):
                    binding.replay(
                        quote.model_copy(update={"start_character": 0, "exact_text": hit.text})
                    )


def _fake_pdf_index(engine: Engine) -> tuple[IndexProcessingRunService, Mock]:
    sessions = create_session_factory(engine)
    operations = create_provider_operation_unit_of_work_factory(sessions)
    embeddings = Mock()
    embeddings.embed.side_effect = RecordingEmbeddingProvider().embed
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

    return index, embeddings


def test_pdf_batch_atomic_confirmation_and_independent_progress(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from functools import partial

    from sqlalchemy.orm import Session

    from investment_research.infrastructure.database import pdf_batch, pdf_upgrade
    from investment_research.infrastructure.database.document_deletion import (
        create_document_deletion_unit_of_work_factory,
    )
    from investment_research.modules.documents.deletion import RequestDocumentDeletionService
    from investment_research.modules.documents.deletion_contracts import DeleteDocumentsCommand
    from investment_research.modules.identity.domain import WorkspaceContext
    from investment_research.modules.processing.application import ProcessDocumentService
    from investment_research.modules.processing.pdf_batch import (
        ConfirmPdfBatch,
        PdfSelection,
        PdfTarget,
    )
    from investment_research.modules.processing.pdf_preview import PdfLayoutPreview
    from investment_research.modules.processing.persistence import ChunkRow, PdfBatchMemberRow

    engine = integration_database_engine
    sessions = create_session_factory(engine)
    context, foreign = workspace(engine), workspace(engine)
    storage = LocalObjectStorage(tmp_path / "objects")
    limits = ParserLimits(max_pages=10, max_extracted_characters=100000)
    budget = ProviderBudgetPolicy(1000000)
    index, embeddings = _fake_pdf_index(engine)
    items = []
    document_ids = []
    for _ in range(2):
        capture = capture_fixture(engine, context, storage, profile=M1_PROCESSING_PROFILE)
        document_ids.append(capture.document_id)
        run = capture.processing_run_id
        initial = make_processing_service(
            engine,
            storage,
            limits=limits,
            parser=MediaAwareDocumentParser(),
            timestamps=iter((datetime.now(UTC), datetime.now(UTC))),
            profile=M1_PROCESSING_PROFILE,
        )
        attempt = initial.process_attempt(context, run)
        index.index(context, run, owned_lease_id=attempt.owned_indexing_lease_id)
        items.append(PdfTarget(document_version_id=capture.document_version_id, expected_run=run))
    selection = PdfSelection(items=tuple(items))
    spaces = frozenset({("synthetic-v0", "synthetic-index-v0")})
    disabled = PostgresProcessingRecovery(sessions, True, False)
    service = PostgresProcessingRecovery(
        sessions, True, False, enable_pdf_upgrade=True, previous_pdf_spaces=spaces
    )
    assert not disabled.preview_pdf_batch(context, selection, budget).can_submit
    preview = service.preview_pdf_batch(context, selection, budget)
    assert preview.can_submit and preview.with_retries_micro_usd == sum(
        i.with_retries_micro_usd for i in preview.items
    )
    assert preview.single_pass_micro_usd == sum(i.single_pass_micro_usd for i in preview.items)
    lower = ProviderBudgetPolicy(preview.with_retries_micro_usd - 1)
    limited = service.preview_pdf_batch(context, selection, lower)
    assert not limited.can_submit and all(item.can_submit for item in limited.items)
    command = ConfirmPdfBatch(
        items=selection.items,
        confirmed=True,
        request_id=uuid4(),
        with_retries_micro_usd=preview.with_retries_micro_usd,
        quote_digest=preview.quote_digest,
    )
    with pytest.raises(ProcessingRunUnavailableError):
        disabled.queue_pdf_batch(context, command, budget)
    with pytest.raises(ProcessingRunUnavailableError):
        service.queue_pdf_batch(foreign, command, budget)
    with pytest.raises(ProcessingRunConflictError):
        service.queue_pdf_batch(context, command, lower)
    with pytest.raises(ProcessingRunConflictError):
        service.queue_pdf_batch(
            context, command.model_copy(update={"quote_digest": "a" * 64}), budget
        )
    with monkeypatch.context() as patch:
        enqueue = pdf_upgrade.enqueue_pdf

        def fail_after_one(
            db: Session,
            ctx: WorkspaceContext,
            old: ProcessingRunRow,
            quote: PdfLayoutPreview,
            key: UUID,
            reread: ProcessingProfile | None = None,
        ) -> UUID:
            if old.id == items[1].expected_run:
                raise ProcessingRunConflictError
            return enqueue(db, ctx, old, quote, key, reread)

        patch.setattr(pdf_batch, "enqueue_pdf", fail_after_one)
        with pytest.raises(ProcessingRunConflictError):
            service.queue_pdf_batch(context, command, budget)
    assert service.preview_pdf_batch(context, selection, budget) == preview
    with sessions() as db:
        assert (
            db.scalar(
                select(PdfBatchMemberRow).where(
                    PdfBatchMemberRow.workspace_id == context.workspace_id
                )
            )
            is None
        )
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = [
            pool.submit(service.queue_pdf_batch, context, command, budget) for _ in range(2)
        ]
        result = first.result(timeout=10)
        assert second.result(timeout=10) == result
    assert [i.document_version_id for i in result.items] == [i.document_version_id for i in items]
    assert all(i.state == ProcessingState.CAPTURED for i in result.items)
    with pytest.raises(ProcessingRunConflictError):
        service.queue_pdf_batch(
            context, command.model_copy(update={"items": tuple(reversed(items))}), budget
        )
    with pytest.raises(ProcessingRunConflictError):
        service.queue_pdf_batch(context, command.model_copy(update={"request_id": uuid4()}), budget)
    with pytest.raises(ProcessingRunUnavailableError):
        service.pdf_batch_status(foreign, command.request_id)
    assert not service.preview_pdf_batch(context, selection, budget).can_submit
    worker = ProcessDocumentService(
        parser=Mock(),
        original_provider=Mock(),
        unit_of_work_factory=create_processing_unit_of_work_factory(sessions),
        parser_limits=limits,
        pdf_processor=partial(pdf_upgrade.process_claimed_pdf, sessions, previous_spaces=spaces),
        profile=M1_PROCESSING_PROFILE,
    )
    success, failed = result.items
    staged = worker.process_attempt(context, success.processing_run_id)
    index.index(context, success.processing_run_id, owned_lease_id=staged.owned_indexing_lease_id)
    assert [i.state for i in service.pdf_batch_status(context, command.request_id).items] == [
        ProcessingState.SEARCHABLE,
        ProcessingState.CAPTURED,
    ]
    staged = worker.process_attempt(context, failed.processing_run_id)
    embeddings.embed.side_effect = OpenAIEmbeddingProviderConfigurationError(http_status=401)
    with pytest.raises(OpenAIEmbeddingProviderConfigurationError):
        index.index(
            context, failed.processing_run_id, owned_lease_id=staged.owned_indexing_lease_id
        )
    replay = service.queue_pdf_batch(context, command, budget)
    assert [i.state for i in replay.items] == [ProcessingState.SEARCHABLE, ProcessingState.FAILED]
    with sessions.begin() as db:
        assert set(
            db.scalars(
                select(ChunkSetRow.processing_run_id).where(
                    ChunkSetRow.workspace_id == context.workspace_id,
                    ChunkSetRow.is_active.is_(True),
                )
            )
        ) == {success.processing_run_id, items[1].expected_run}
        assert (
            len(
                db.scalars(
                    select(OutboxEventRow).where(
                        OutboxEventRow.processing_run_id.in_(
                            [success.processing_run_id, failed.processing_run_id]
                        )
                    )
                ).all()
            )
            == 2
        )
        # Simulate a known retired model on a previously packed PDF.
        prior = db.get(ProcessingRunRow, success.processing_run_id)
        assert prior
        prior.embedding_config_version = "synthetic-v0"
    one = PdfSelection(
        items=(
            PdfTarget(
                document_version_id=success.document_version_id,
                expected_run=success.processing_run_id,
            ),
        )
    )
    with pytest.raises(ProcessingRunUnavailableError):
        service.preview_pdf_batch(context, one, budget)
    with sessions.begin() as db:
        prior = db.get(ProcessingRunRow, success.processing_run_id)
        assert prior
        prior.dense_index_config_version = "synthetic-index-v0"
        texts = list(
            db.scalars(
                select(ChunkRow.text)
                .where(ChunkRow.processing_run_id == prior.id)
                .order_by(ChunkRow.ordinal)
            )
        )
    with pytest.raises(ProcessingRunUnavailableError):
        disabled.preview_pdf_batch(context, one, budget)
    monkeypatch.setattr(pdf_upgrade, "build_preview_layout", Mock(side_effect=AssertionError))
    reprice = service.preview_pdf_batch(context, one, budget)
    assert reprice.items[0].action == "embedding" and reprice.items[0].projected_chunks == len(
        texts
    )
    update = ConfirmPdfBatch(
        items=one.items,
        confirmed=True,
        request_id=uuid4(),
        quote_digest=reprice.quote_digest,
        with_retries_micro_usd=reprice.with_retries_micro_usd,
    )
    (new,) = service.queue_pdf_batch(context, update, budget).items
    staged = worker.process_attempt(context, new.processing_run_id)
    embeddings.embed.reset_mock()
    embeddings.embed.side_effect = RecordingEmbeddingProvider().embed
    indexed = index.index(
        context, new.processing_run_id, owned_lease_id=staged.owned_indexing_lease_id
    )
    assert indexed.embedding_config_version == M1_PROCESSING_PROFILE.embedding_config_version
    assert indexed.dense_index_config_version == M1_PROCESSING_PROFILE.dense_index_config_version
    assert [
        i.text for call in embeddings.embed.call_args_list for i in call.args[0].inputs
    ] == texts
    with pytest.raises(ProcessingRunUnavailableError):
        service.preview_pdf_batch(
            context,
            PdfSelection(
                items=(
                    PdfTarget(
                        document_version_id=new.document_version_id,
                        expected_run=new.processing_run_id,
                    ),
                )
            ),
            budget,
        )

    # Deletion hides the removed member immediately, even before physical purge.
    deletion = RequestDocumentDeletionService(
        create_document_deletion_unit_of_work_factory(sessions)
    )
    deletion.request(context, DeleteDocumentsCommand(document_ids=(document_ids[0],)))
    assert service.pdf_batch_status(context, command.request_id).items == (replay.items[1],)
    with pytest.raises(ProcessingRunUnavailableError):
        service.queue_pdf_batch(context, command, budget)
    with pytest.raises(ProcessingRunUnavailableError):
        service.pdf_batch_status(context, update.request_id)
