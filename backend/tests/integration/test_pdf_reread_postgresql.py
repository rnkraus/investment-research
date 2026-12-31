"""Read stored PDFs again with the other parser. Real originals, synthetic providers."""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.exc import IntegrityError

from investment_research.infrastructure.database.document_catalog import (
    PostgresDocumentCatalogReader,
)
from investment_research.infrastructure.database.document_deletion import (
    create_document_deletion_unit_of_work_factory,
)
from investment_research.infrastructure.database.processing_retry import PostgresProcessingRecovery
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.infrastructure.object_storage.local import LocalObjectStorage
from investment_research.infrastructure.parsing.media import parser_for_profile
from investment_research.infrastructure.search.openai import (
    OpenAIEmbeddingProviderConfigurationError,
)
from investment_research.modules.documents.contracts import DocumentListQuery
from investment_research.modules.documents.deletion import RequestDocumentDeletionService
from investment_research.modules.documents.deletion_contracts import DeleteDocumentsCommand
from investment_research.modules.documents.deletion_ports import DocumentDeletionBusyError
from investment_research.modules.operations.application import ProviderBudgetPolicy
from investment_research.modules.processing import persistence
from investment_research.modules.processing.application import (
    M1_PROCESSING_PROFILE,
    PDF_SEARCH_CONTEXT_PROFILE,
    PdfRereadLimitError,
    ProcessingAttemptResult,
    ProcessingProfile,
    ProcessingRunConflictError,
    ProcessingRunUnavailableError,
)
from investment_research.modules.processing.contracts import ParserLimits
from investment_research.modules.processing.domain import ProcessingState
from investment_research.modules.processing.pdf_batch import (
    ConfirmPdfBatch,
    PdfSelection,
    PdfTarget,
)
from investment_research.modules.processing.pdf_preview import ConfirmPdfUpgrade
from investment_research.modules.processing.pdf_reread import RereadAllowance
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ProcessingRunRow,
    StructureBlockRow,
)
from tests.integration.test_processing_retry_postgresql import _fake_pdf_index
from tests.integration.test_processing_service_postgresql import (
    RecordingEmbeddingProvider,
    capture_fixture,
    make_processing_service,
)
from tests.integration.test_sec_confirmation_postgresql import workspace

NEW = PDF_SEARCH_CONTEXT_PROFILE
BUDGET = ProviderBudgetPolicy(1_000_000)


class Archive:
    """One searchable PDF that was read with pypdf."""

    def __init__(self, engine: Engine, root: Path) -> None:
        self.engine = engine
        self.sessions = create_session_factory(engine)
        self.context = workspace(engine)
        self.storage = LocalObjectStorage(root / "objects")
        self.index, self.embeddings = _fake_pdf_index(engine)
        capture = capture_fixture(engine, self.context, self.storage, profile=M1_PROCESSING_PROFILE)
        self.document, self.version = capture.document_id, capture.document_version_id
        self.first = capture.processing_run_id
        self.finish(self.first, self.read(self.first, M1_PROCESSING_PROFILE))

    def read(self, run: UUID, profile: ProcessingProfile) -> ProcessingAttemptResult:
        def clock() -> Iterator[datetime]:
            while True:
                yield datetime.now(UTC)

        return make_processing_service(
            self.engine,
            self.storage,
            limits=ParserLimits(max_pages=10, max_extracted_characters=100_000),
            parser=parser_for_profile(profile.parser_version, profile.parser_config_version),
            timestamps=clock(),
            profile=profile,
        ).process_attempt(self.context, run)

    def finish(self, run: UUID, staged: ProcessingAttemptResult) -> ProcessingState:
        assert staged.owned_indexing_lease_id
        return self.index.index(
            self.context, run, owned_lease_id=staged.owned_indexing_lease_id
        ).state

    def recovery(self, profile: ProcessingProfile | None = NEW) -> PostgresProcessingRecovery:
        return PostgresProcessingRecovery(self.sessions, True, False, pdf_profile=profile)

    def selection(self, run: UUID) -> PdfSelection:
        return PdfSelection(items=(PdfTarget(document_version_id=self.version, expected_run=run),))

    def confirm(self, run: UUID, profile: ProcessingProfile = NEW) -> ConfirmPdfBatch:
        quote = self.recovery(profile).preview_pdf_batch(self.context, self.selection(run), BUDGET)
        assert quote.can_submit
        return ConfirmPdfBatch(
            items=self.selection(run).items,
            request_id=uuid4(),
            confirmed=True,
            quote_digest=quote.quote_digest,
            with_retries_micro_usd=quote.with_retries_micro_usd,
        )

    def queue(self, run: UUID, profile: ProcessingProfile = NEW) -> UUID:
        command = self.confirm(run, profile)
        (item,) = self.recovery(profile).queue_pdf_batch(self.context, command, BUDGET).items
        return item.processing_run_id

    def active(self) -> UUID:
        with self.sessions() as db:
            return db.scalars(
                select(ChunkSetRow.processing_run_id).where(
                    ChunkSetRow.document_version_id == self.version, ChunkSetRow.is_active.is_(True)
                )
            ).one()

    def blocks(self, run: UUID) -> list[tuple[UUID, str]]:
        with self.sessions() as db:
            rows = db.execute(
                select(StructureBlockRow.id, StructureBlockRow.text)
                .where(StructureBlockRow.processing_run_id == run)
                .order_by(StructureBlockRow.ordinal)
            )
            return [(key, text) for key, text in rows]

    def status(self, profile: ProcessingProfile) -> str:
        page = PostgresDocumentCatalogReader(
            self.sessions, pdf_profile=profile
        ).list_current_documents(self.context, DocumentListQuery(include_processing_versions=True))
        (entry,) = page.items
        assert entry.processing_versions
        return entry.processing_versions.status


@pytest.fixture
def archive(integration_database_engine: Engine, tmp_path: Path) -> Archive:
    return Archive(integration_database_engine, tmp_path)


def test_pdf_is_read_again_and_back(archive: Archive) -> None:
    before = archive.blocks(archive.first)
    assert archive.status(M1_PROCESSING_PROFILE) == "CURRENT"
    assert archive.status(NEW) == "OUTDATED"

    second = archive.queue(archive.first)
    with archive.sessions() as db:
        row = db.get(ProcessingRunRow, second)
        assert row and row.replaces_run_id == archive.first
        assert (row.parser_version, row.chunking_config_version) == (
            NEW.parser_version,
            NEW.chunking_config_version,
        )
    # Neither the new text nor its keywords count before the index is complete.
    staged = archive.read(second, NEW)
    assert archive.active() == archive.first
    assert archive.finish(second, staged) == ProcessingState.SEARCHABLE
    assert archive.active() == second
    assert archive.status(NEW) == "CURRENT"
    with archive.sessions() as db:
        contexts = db.scalars(
            select(ChunkRow.search_context).where(ChunkRow.processing_run_id == second)
        ).all()
    assert any(contexts)
    # Saved citations point to these rows.
    assert archive.blocks(archive.first) == before
    with pytest.raises(ProcessingRunUnavailableError):
        archive.recovery().preview_pdf_batch(archive.context, archive.selection(second), BUDGET)

    third = archive.queue(second, M1_PROCESSING_PROFILE)
    assert (
        archive.finish(third, archive.read(third, M1_PROCESSING_PROFILE))
        == ProcessingState.SEARCHABLE
    )
    assert archive.active() == third and archive.status(M1_PROCESSING_PROFILE) == "CURRENT"
    assert [text for _, text in archive.blocks(third)] == [text for _, text in before]


def test_confirmation_is_bound_to_scope_target_and_price(archive: Archive) -> None:
    context, selection = archive.context, archive.selection(archive.first)
    recovery = archive.recovery()
    foreign = workspace(archive.engine)
    # Without a profile the application offers nothing.
    off = archive.recovery(None)
    assert not off.preview_pdf_batch(context, selection, BUDGET).can_submit
    with pytest.raises(ProcessingRunUnavailableError):
        recovery.preview_pdf_batch(foreign, selection, BUDGET)
    with pytest.raises(ProcessingRunUnavailableError):
        recovery.preview_pdf_batch(context, archive.selection(uuid4()), BUDGET)

    quote = recovery.preview_pdf_batch(context, selection, BUDGET)
    (item,) = quote.items
    stored = sum(len(text.encode()) for _, text in archive.blocks(archive.first))
    assert item.action == "reread" and item.projected_chunks is None
    assert item.embedding_bytes == stored * 125 // 100 + 1_000
    low = ProviderBudgetPolicy(quote.with_retries_micro_usd - 1)
    assert not recovery.preview_pdf_batch(context, selection, low).can_submit

    command = archive.confirm(archive.first)
    with pytest.raises(ProcessingRunUnavailableError):
        off.queue_pdf_batch(context, command, BUDGET)
    with pytest.raises(ProcessingRunUnavailableError):
        recovery.queue_pdf_batch(foreign, command, BUDGET)
    for changed in (
        {"quote_digest": "a" * 64},
        {"with_retries_micro_usd": command.with_retries_micro_usd + 1},
    ):
        with pytest.raises(ProcessingRunConflictError):
            recovery.queue_pdf_batch(context, command.model_copy(update=changed), BUDGET)
    result = recovery.queue_pdf_batch(context, command, BUDGET)
    assert recovery.queue_pdf_batch(context, command, BUDGET) == result
    assert not recovery.preview_pdf_batch(context, selection, BUDGET).can_submit


def test_single_confirmation_names_the_complete_target(archive: Archive) -> None:
    context, version, run = archive.context, archive.version, archive.first
    recovery = archive.recovery()
    quote = recovery.preview_pdf(context, version, run, BUDGET)
    command = ConfirmPdfUpgrade(
        request_id=uuid4(),
        expected_run=run,
        preview_config=quote.preview_config,
        embedding_config_version=quote.embedding_config_version,
        with_retries_micro_usd=quote.with_retries_micro_usd,
        confirmed=True,
    )
    other = command.model_copy(update={"preview_config": NEW.chunking_config_version})
    with pytest.raises(ProcessingRunConflictError):
        recovery.queue_pdf(context, version, BUDGET, other)
    key = recovery.queue_pdf(context, version, BUDGET, command)
    assert recovery.queue_pdf(context, version, BUDGET, command) == key
    with pytest.raises(ProcessingRunConflictError):
        recovery.queue_pdf(context, version, BUDGET, other)


def test_failure_keeps_the_old_text_and_needs_a_new_confirmation(archive: Archive) -> None:
    failed = archive.queue(archive.first)
    staged = archive.read(failed, NEW)
    archive.embeddings.embed.side_effect = OpenAIEmbeddingProviderConfigurationError(
        http_status=401
    )
    with pytest.raises(OpenAIEmbeddingProviderConfigurationError):
        archive.finish(failed, staged)
    assert archive.active() == archive.first
    archive.embeddings.embed.reset_mock()
    # A repeated delivery neither parses nor pays again.
    assert archive.read(failed, NEW).run.state == ProcessingState.FAILED
    assert archive.index.index(archive.context, failed).state == ProcessingState.FAILED
    archive.embeddings.embed.assert_not_called()

    archive.embeddings.embed.side_effect = RecordingEmbeddingProvider().embed
    again = archive.queue(archive.first)
    assert again != failed
    assert archive.finish(again, archive.read(again, NEW)) == ProcessingState.SEARCHABLE
    assert archive.active() == again


@pytest.mark.parametrize("limit", [RereadAllowance(10, 99), RereadAllowance(1_000_000, 0)])
def test_more_than_confirmed_stops_before_any_payment(
    archive: Archive, monkeypatch: pytest.MonkeyPatch, limit: RereadAllowance
) -> None:
    key = archive.queue(archive.first)
    archive.embeddings.embed.reset_mock()
    monkeypatch.setattr(persistence, "reread_allowance", lambda *_: limit)
    with pytest.raises(PdfRereadLimitError):
        archive.read(key, NEW)
    with archive.sessions() as db:
        row = db.get(ProcessingRunRow, key)
        assert row and row.state == ProcessingState.FAILED
        assert row.error_summary == "PDF contains more text than the confirmed cost covers"
    assert not archive.blocks(key) and archive.active() == archive.first
    archive.embeddings.embed.assert_not_called()


def test_deletion_waits_for_a_started_run_and_stops_a_waiting_one(archive: Archive) -> None:
    deletion = RequestDocumentDeletionService(
        create_document_deletion_unit_of_work_factory(archive.sessions)
    )
    command = DeleteDocumentsCommand(document_ids=(archive.document,))
    started = archive.queue(archive.first)
    staged = archive.read(started, NEW)
    with pytest.raises(DocumentDeletionBusyError):
        deletion.request(archive.context, command)
    assert archive.finish(started, staged) == ProcessingState.SEARCHABLE

    waiting = archive.queue(started, M1_PROCESSING_PROFILE)
    deletion.request(archive.context, command)
    with pytest.raises(IntegrityError, match="source is unavailable"):
        archive.read(waiting, M1_PROCESSING_PROFILE)
    assert not archive.blocks(waiting)
    with pytest.raises(ProcessingRunUnavailableError):
        archive.recovery(M1_PROCESSING_PROFILE).preview_pdf_batch(
            archive.context, archive.selection(started), BUDGET
        )
