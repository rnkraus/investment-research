"""Remove the vectors of replaced and failed runs. Real database, synthetic index."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID

import pytest
from sqlalchemy import Engine, select, update
from sqlalchemy.exc import IntegrityError

from investment_research.infrastructure.database.document_deletion import (
    create_document_deletion_unit_of_work_factory,
)
from investment_research.infrastructure.database.vector_cleanup import PostgresUnusedVectorStore
from investment_research.infrastructure.search.openai import (
    OpenAIEmbeddingProviderConfigurationError,
)
from investment_research.modules.documents.deletion import (
    PurgeDocumentService,
    RequestDocumentDeletionService,
)
from investment_research.modules.documents.deletion_contracts import (
    DeleteDocumentsCommand,
    DocumentDeletionState,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.application import (
    M1_PROCESSING_PROFILE,
    PDF_SEARCH_CONTEXT_PROFILE,
)
from investment_research.modules.processing.domain import ProcessingState
from investment_research.modules.processing.persistence import ChunkRow, ProcessingRunRow
from investment_research.modules.search.application import dense_vector_id
from investment_research.modules.search.contracts import DenseVectorId
from investment_research.modules.search.ports import SearchProviderTransientError
from investment_research.modules.search.vector_cleanup import (
    CLEANUP_DELAY,
    RemoveUnusedVectorsService,
)
from tests.integration.test_pdf_reread_postgresql import Archive
from tests.integration.test_sec_confirmation_postgresql import workspace

NEW = PDF_SEARCH_CONTEXT_PROFILE


class Index:
    """Record the removed identities of each workspace and act during a request on demand."""

    def __init__(self) -> None:
        self.removed: list[tuple[UUID, DenseVectorId]] = []
        self.during: Callable[[], None] = lambda: None

    def delete_vectors(
        self, context: WorkspaceContext, vector_ids: tuple[DenseVectorId, ...]
    ) -> None:
        self.during()
        self.removed += [(context.workspace_id, each) for each in vector_ids]


class Setup:
    def __init__(self, engine: Engine, root: Path) -> None:
        self.archive = Archive(engine, root)
        self.index = Index()
        self.store = PostgresUnusedVectorStore(self.archive.sessions)

    def clean(
        self, context: WorkspaceContext | None = None, *, after: timedelta = 2 * CLEANUP_DELAY
    ) -> list[tuple[UUID, DenseVectorId]]:
        """Run one pass and return what it removed."""
        self.index.removed = []
        RemoveUnusedVectorsService(
            identity_context_provider=Mock(
                resolve=Mock(return_value=context or self.archive.context)
            ),
            store=self.store,
            vectors=self.index,
            clock=lambda: datetime.now(UTC) + after,
        ).remove()
        return self.index.removed

    def vectors(self, run: UUID) -> list[tuple[UUID, DenseVectorId]]:
        context = self.archive.context
        with self.archive.sessions() as db:
            chunks = db.scalars(
                select(ChunkRow.id).where(ChunkRow.processing_run_id == run).order_by(ChunkRow.id)
            ).all()
        assert chunks
        return [
            (
                context.workspace_id,
                dense_vector_id(
                    context,
                    chunk_id=chunk,
                    embedding_config_version=NEW.embedding_config_version,
                ),
            )
            for chunk in chunks
        ]

    def receipt(self, run: UUID) -> datetime | None:
        with self.archive.sessions() as db:
            return db.scalar(
                select(ProcessingRunRow.vectors_removed_at).where(ProcessingRunRow.id == run)
            )

    def replace(self) -> UUID:
        archive = self.archive
        second = archive.queue(archive.first)
        assert archive.finish(second, archive.read(second, NEW)) == ProcessingState.SEARCHABLE
        return second

    def request_deletion(self) -> None:
        RequestDocumentDeletionService(
            create_document_deletion_unit_of_work_factory(self.archive.sessions)
        ).request(
            self.archive.context, DeleteDocumentsCommand(document_ids=(self.archive.document,))
        )

    def purge(self) -> DocumentDeletionState:
        return (
            PurgeDocumentService(
                create_document_deletion_unit_of_work_factory(self.archive.sessions),
                originals=self.archive.storage,
                vectors=self.index,
            )
            .purge(self.archive.context, self.archive.document)
            .state
        )


@pytest.fixture
def setup(integration_database_engine: Engine, tmp_path: Path) -> Setup:
    return Setup(integration_database_engine, tmp_path)


def test_a_replaced_run_loses_only_its_vectors(setup: Setup) -> None:
    archive = setup.archive
    assert not setup.clean()
    before, old = archive.blocks(archive.first), setup.vectors(archive.first)
    second = setup.replace()
    # A worker without a lease could still be writing.
    assert not setup.clean(after=timedelta(0))
    assert setup.clean() == old
    assert setup.receipt(archive.first) and not setup.receipt(second)
    # Text, chunks and with them every saved citation stay.
    assert archive.blocks(archive.first) == before and setup.vectors(archive.first) == old
    assert archive.active() == second
    assert not setup.clean()

    third = archive.queue(second, M1_PROCESSING_PROFILE)
    archive.finish(third, archive.read(third, M1_PROCESSING_PROFILE))
    assert setup.clean() == setup.vectors(second)
    assert archive.active() == third and not setup.receipt(third)


def test_only_a_failed_replacement_is_cleaned(setup: Setup) -> None:
    archive = setup.archive
    replacement = archive.queue(archive.first)
    assert not setup.clean()
    staged = archive.read(replacement, NEW)
    assert setup.vectors(replacement) and not setup.clean()
    with pytest.raises(IntegrityError), archive.sessions.begin() as db:
        db.execute(
            update(ProcessingRunRow)
            .where(ProcessingRunRow.id == replacement)
            .values(vectors_removed_at=datetime.now(UTC))
        )
    archive.embeddings.embed.side_effect = OpenAIEmbeddingProviderConfigurationError(
        http_status=401
    )
    with pytest.raises(OpenAIEmbeddingProviderConfigurationError):
        archive.finish(replacement, staged)
    assert setup.clean() == setup.vectors(replacement)
    assert setup.receipt(replacement) and not setup.receipt(archive.first)
    assert archive.active() == archive.first


def test_an_interrupted_cleanup_is_repeated(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    first = setup.archive.first
    old = setup.vectors(first)
    setup.replace()

    def outage() -> None:
        raise SearchProviderTransientError("outage")

    setup.index.during = outage
    assert not setup.clean() and not setup.receipt(first)
    setup.index.during = lambda: None

    # The process ends after the provider confirmed, but before the receipt.
    with monkeypatch.context() as patch:
        patch.setattr(
            PostgresUnusedVectorStore, "record_removed", Mock(side_effect=KeyboardInterrupt)
        )
        with pytest.raises(KeyboardInterrupt):
            setup.clean()
    assert setup.index.removed == old and not setup.receipt(first)
    assert setup.clean() == old
    receipt = setup.receipt(first)
    assert receipt
    assert not setup.store.record_removed(setup.archive.context, first, datetime.now(UTC))
    assert setup.receipt(first) == receipt


@pytest.mark.parametrize("completed", [False, True])
def test_a_deletion_during_the_cleanup_wins(setup: Setup, completed: bool) -> None:
    first = setup.archive.first
    old = setup.vectors(first)
    new = setup.vectors(setup.replace())

    def delete() -> None:
        setup.index.during = lambda: None
        setup.request_deletion()
        if completed:
            assert setup.purge() is DocumentDeletionState.COMPLETED

    setup.index.during = delete
    setup.clean()
    assert not setup.receipt(first)
    if not completed:
        assert not setup.clean()
        assert setup.purge() is DocumentDeletionState.COMPLETED
    # The purge does not rely on the cleanup and removes the vectors of every run.
    assert {*old, *new} <= {*setup.index.removed}
    assert not setup.clean()


def test_a_foreign_workspace_changes_nothing(setup: Setup) -> None:
    first = setup.archive.first
    setup.replace()
    foreign = workspace(setup.archive.engine)
    assert not setup.clean(foreign)
    assert not setup.store.record_removed(foreign, first, datetime.now(UTC))
    assert not setup.receipt(first)
    assert setup.clean() and setup.receipt(first)
