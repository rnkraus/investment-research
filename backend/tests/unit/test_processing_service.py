"""Unit tests for the single-document processing application service."""

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from io import BytesIO
from typing import BinaryIO
from uuid import UUID

import pytest

from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.application import (
    M0_0_PROCESSING_PROFILE,
    M1_PROCESSING_PROFILE,
    M1_SOURCE_BLOCK_CONFIG_V3,
    PDFIUM_PROCESSING_PROFILE,
    PdfRereadLimitError,
    ProcessDocumentService,
    ProcessingParserVersionError,
    ProcessingProfile,
    ProcessingRetryableError,
    ProcessingRunAlreadyActiveError,
    ProcessingRunUnavailableError,
)
from investment_research.modules.processing.contracts import (
    ParsedDocument,
    ParsedPage,
    ParserLimits,
    ParserMediaType,
)
from investment_research.modules.processing.domain import (
    Chunk,
    ChunkSet,
    ProcessingRun,
    ProcessingState,
    StructureBlock,
)
from investment_research.modules.processing.pdf_reread import RereadAllowance
from investment_research.modules.processing.ports import (
    DocumentParserError,
    ParserTransportError,
    ProcessingOriginal,
    ProcessingRepository,
    ProcessingUnitOfWork,
)

USER_ID = UUID("00000000-0000-4000-8000-000000000001")
WORKSPACE_ID = UUID("00000000-0000-4000-8000-000000000002")
DOCUMENT_VERSION_ID = UUID("10000000-0000-4000-8000-000000000001")
PROCESSING_RUN_ID = UUID("20000000-0000-4000-8000-000000000001")
CHUNK_SET_ID = UUID("30000000-0000-4000-8000-000000000001")
BLOCK_ID = UUID("30000000-0000-4000-8000-000000000002")
CHUNK_ID = UUID("30000000-0000-4000-8000-000000000003")
LEASE_ID = UUID("40000000-0000-4000-8000-000000000001")
OTHER_LEASE_ID = UUID("40000000-0000-4000-8000-000000000002")
CREATED_AT = datetime(2026, 2, 20, 12, tzinfo=UTC)
STARTED_AT = CREATED_AT + timedelta(seconds=1)
COMPLETED_AT = CREATED_AT + timedelta(seconds=2)
LEASE_EXPIRES_AT = STARTED_AT + timedelta(seconds=45)
PARSER_LIMITS = ParserLimits(max_pages=10, max_extracted_characters=10_000)


def make_context() -> WorkspaceContext:
    """Build the trusted workspace context used by the service tests."""

    return WorkspaceContext(user_id=USER_ID, workspace_id=WORKSPACE_ID)


def make_run() -> ProcessingRun:
    """Build one captured run compatible with the recording parser."""

    return ProcessingRun(
        id=PROCESSING_RUN_ID,
        workspace_id=WORKSPACE_ID,
        document_version_id=DOCUMENT_VERSION_ID,
        state=ProcessingState.CAPTURED,
        parser_version="synthetic-parser-1",
        parser_config_version="parser-m0.0-v1",
        chunker_version="structure-block-1",
        chunking_config_version="chunking-m0.0-v1",
        lexical_config_version="english-lexical-v1",
        embedding_config_version="m0.0-embedding-disabled-v1",
        dense_index_config_version="m0.0-dense-index-disabled-v1",
        created_at=CREATED_AT,
    )


def make_m1_run() -> ProcessingRun:
    """Build one captured run carrying the complete M1 processing profile."""

    return ProcessingRun.model_validate(
        {
            **make_run().model_dump(),
            "parser_version": M1_PROCESSING_PROFILE.parser_version,
            "parser_config_version": M1_PROCESSING_PROFILE.parser_config_version,
            "chunker_version": M1_PROCESSING_PROFILE.chunker_version,
            "chunking_config_version": M1_PROCESSING_PROFILE.chunking_config_version,
            "lexical_config_version": M1_PROCESSING_PROFILE.lexical_config_version,
            "embedding_config_version": M1_PROCESSING_PROFILE.embedding_config_version,
            "dense_index_config_version": M1_PROCESSING_PROFILE.dense_index_config_version,
        }
    )


class InMemoryProcessingRepository:
    """Record service interactions while keeping one current run snapshot."""

    def __init__(self, run: ProcessingRun | None) -> None:
        self.run = run
        self.reread_allowance: RereadAllowance | None = None
        self.updates: list[ProcessingRun] = []
        self.lexical_outputs: list[
            tuple[tuple[StructureBlock, ...], ChunkSet, tuple[Chunk, ...]]
        ] = []

    def add_run(self, context: WorkspaceContext, run: ProcessingRun) -> None:
        raise AssertionError("processing service must not create capture runs")

    def get_run_by_id(
        self,
        context: WorkspaceContext,
        processing_run_id: UUID,
    ) -> ProcessingRun | None:
        return self._scoped_run(context, processing_run_id)

    def get_run_by_id_for_update(
        self,
        context: WorkspaceContext,
        processing_run_id: UUID,
    ) -> ProcessingRun | None:
        return self._scoped_run(context, processing_run_id)

    def update_run(self, context: WorkspaceContext, run: ProcessingRun) -> bool:
        if self._scoped_run(context, run.id) is None:
            return False
        self.run = run
        self.updates.append(run)
        return True

    def list_indexing_chunks(
        self,
        context: WorkspaceContext,
        processing_run_id: UUID,
    ) -> Sequence[Chunk]:
        if self._scoped_run(context, processing_run_id) is None:
            return ()
        for _, chunk_set, chunks in reversed(self.lexical_outputs):
            if chunk_set.processing_run_id == processing_run_id and chunk_set.is_active:
                return tuple(sorted(chunks, key=lambda chunk: (chunk.ordinal, chunk.id)))
        return ()

    def get_reread_allowance(
        self, context: WorkspaceContext, processing_run_id: UUID
    ) -> RereadAllowance | None:
        return self.reread_allowance if self._scoped_run(context, processing_run_id) else None

    def add_lexical_output(
        self,
        context: WorkspaceContext,
        blocks: Sequence[StructureBlock],
        chunk_set: ChunkSet,
        chunks: Sequence[Chunk],
    ) -> None:
        assert context.workspace_id == chunk_set.workspace_id
        self.lexical_outputs.append((tuple(blocks), chunk_set, tuple(chunks)))

    def _scoped_run(
        self,
        context: WorkspaceContext,
        processing_run_id: UUID,
    ) -> ProcessingRun | None:
        if (
            self.run is None
            or self.run.workspace_id != context.workspace_id
            or self.run.id != processing_run_id
        ):
            return None
        return self.run


@dataclass(frozen=True, slots=True)
class RecordingProcessingUnitOfWork:
    """Expose the in-memory repository through the application-owned contract."""

    processing: ProcessingRepository


class RecordingUnitOfWorkFactory:
    """Count the short transactions opened by one processing attempt."""

    def __init__(self, repository: ProcessingRepository) -> None:
        self._repository = repository
        self.transaction_count = 0

    @contextmanager
    def open(self) -> Iterator[ProcessingUnitOfWork]:
        self.transaction_count += 1
        yield RecordingProcessingUnitOfWork(processing=self._repository)


class RecordingOriginalProvider:
    """Provide deterministic bytes and record the requested document version."""

    def __init__(self, title: str | None = None) -> None:
        self.title = title
        self.calls: list[tuple[WorkspaceContext, UUID]] = []

    @contextmanager
    def open_for_processing(
        self,
        context: WorkspaceContext,
        document_version_id: UUID,
    ) -> Iterator[ProcessingOriginal]:
        self.calls.append((context, document_version_id))
        with BytesIO(b"synthetic PDF bytes") as content:
            yield ProcessingOriginal(
                content=content, media_type="application/pdf", title=self.title
            )


class RecordingParser:
    """Return a configured result or raise a configured safe parser error."""

    def __init__(
        self,
        *,
        parsed_document: ParsedDocument | None = None,
        error: Exception | None = None,
        parser_version: str = "synthetic-parser-1",
    ) -> None:
        self._parsed_document = parsed_document
        self._error = error
        self._parser_version = parser_version
        self.calls: list[tuple[ParserLimits, ParserMediaType]] = []

    @property
    def parser_version(self) -> str:
        return self._parser_version

    def parse(
        self,
        content: BinaryIO,
        *,
        limits: ParserLimits,
        media_type: ParserMediaType = "application/pdf",
    ) -> ParsedDocument:
        assert content.read() == b"synthetic PDF bytes"
        self.calls.append((limits, media_type))
        if self._error is not None:
            raise self._error
        assert self._parsed_document is not None
        return self._parsed_document


def deterministic_ids() -> Iterator[UUID]:
    """Yield identifiers for one chunk set, structure block, and chunk."""

    yield from (CHUNK_SET_ID, BLOCK_ID, CHUNK_ID)


def make_service(
    repository: InMemoryProcessingRepository,
    parser: RecordingParser,
    original_provider: RecordingOriginalProvider,
    *,
    clock_values: tuple[datetime, ...] = (STARTED_AT, COMPLETED_AT),
    maximum_attempts: int = 3,
    profile: ProcessingProfile = M0_0_PROCESSING_PROFILE,
    parser_for_run: Callable[[ProcessingRun], RecordingParser | None] | None = None,
) -> tuple[ProcessDocumentService, RecordingUnitOfWorkFactory]:
    """Build one deterministic service and expose its transaction recorder."""

    unit_of_work_factory = RecordingUnitOfWorkFactory(repository)
    timestamps = iter(clock_values)
    identifiers = deterministic_ids()
    return (
        ProcessDocumentService(
            parser=parser,
            original_provider=original_provider,
            unit_of_work_factory=unit_of_work_factory.open,
            parser_limits=PARSER_LIMITS,
            parser_for_run=parser_for_run,
            profile=replace(
                profile,
                maximum_attempts=maximum_attempts,
            ),
            clock=lambda: next(timestamps),
            identifier_factory=lambda: next(identifiers),
            lease_identifier_factory=lambda: LEASE_ID,
        ),
        unit_of_work_factory,
    )


def test_process_commits_start_and_lexical_output_in_separate_transactions() -> None:
    context = make_context()
    repository = InMemoryProcessingRepository(make_run())
    parsed_document = ParsedDocument(
        pages=(ParsedPage(page_number=1, text="Revenue grew by 22%."),)
    )
    parser = RecordingParser(parsed_document=parsed_document)
    original_provider = RecordingOriginalProvider()
    service, unit_of_work_factory = make_service(repository, parser, original_provider)

    result = service.process(context, PROCESSING_RUN_ID)

    assert result.state is ProcessingState.LEXICAL_READY
    assert result.started_at == STARTED_AT
    assert result.completed_at == COMPLETED_AT
    assert result.attempt_count == 1
    assert result.lease_id is None
    assert result.lease_expires_at is None
    assert repository.run == result
    assert [run.state for run in repository.updates] == [
        ProcessingState.PARSING,
        ProcessingState.LEXICAL_READY,
    ]
    assert unit_of_work_factory.transaction_count == 2
    assert original_provider.calls == [(context, DOCUMENT_VERSION_ID)]
    assert parser.calls == [(PARSER_LIMITS, "application/pdf")]
    blocks, chunk_set, chunks = repository.lexical_outputs[0]
    assert tuple(block.id for block in blocks) == (BLOCK_ID,)
    assert chunk_set.id == CHUNK_SET_ID
    assert tuple(chunk.id for chunk in chunks) == (CHUNK_ID,)


def test_m1_process_hands_lease_to_dense_indexing_without_completing_run() -> None:
    context = make_context()
    run = make_m1_run()
    repository = InMemoryProcessingRepository(run)
    parsed_document = ParsedDocument(
        pages=(ParsedPage(page_number=1, text="Revenue grew by 22%."),)
    )
    parser = RecordingParser(
        parsed_document=parsed_document,
        parser_version=M1_PROCESSING_PROFILE.parser_version,
    )
    original_provider = RecordingOriginalProvider()
    service, unit_of_work_factory = make_service(
        repository,
        parser,
        original_provider,
        profile=M1_PROCESSING_PROFILE,
    )

    attempt = service.process_attempt(context, PROCESSING_RUN_ID)
    result = attempt.run

    assert result.state is ProcessingState.LEXICAL_READY
    assert result.started_at == STARTED_AT
    assert result.completed_at is None
    assert result.attempt_count == 1
    assert result.lease_id == LEASE_ID
    assert result.lease_expires_at == STARTED_AT + M1_PROCESSING_PROFILE.lease_duration
    assert attempt.owned_indexing_lease_id == LEASE_ID
    assert repository.run == result
    assert [run.state for run in repository.updates] == [
        ProcessingState.PARSING,
        ProcessingState.LEXICAL_READY,
    ]
    assert unit_of_work_factory.transaction_count == 2
    assert original_provider.calls == [(context, DOCUMENT_VERSION_ID)]
    assert parser.calls == [(PARSER_LIMITS, "application/pdf")]


def test_search_context_profile_gets_the_title_of_the_original() -> None:
    run = make_m1_run().model_copy(update={"chunking_config_version": M1_SOURCE_BLOCK_CONFIG_V3})
    repository = InMemoryProcessingRepository(run)
    parser = RecordingParser(
        parsed_document=ParsedDocument(pages=(ParsedPage(page_number=1, text="Revenue rose."),)),
        parser_version=run.parser_version,
    )
    service, _ = make_service(
        repository,
        parser,
        RecordingOriginalProvider("Halden-Q2-Release"),
        profile=M1_PROCESSING_PROFILE,
    )

    service.process(make_context(), run.id)

    ((_, _, (chunk,)),) = repository.lexical_outputs
    assert (chunk.text, chunk.search_context) == ("Revenue rose.", "Halden Q2 Release")


def test_waiting_run_is_read_with_the_parser_it_recorded() -> None:
    run = make_m1_run().model_copy(
        update={
            "parser_version": PDFIUM_PROCESSING_PROFILE.parser_version,
            "parser_config_version": PDFIUM_PROCESSING_PROFILE.parser_config_version,
        }
    )
    document = ParsedDocument(pages=(ParsedPage(page_number=1, text="Revenue rose."),))
    configured = RecordingParser(
        parsed_document=document, parser_version=M1_PROCESSING_PROFILE.parser_version
    )
    recorded = RecordingParser(parsed_document=document, parser_version=run.parser_version)
    choices: list[RecordingParser | None] = [recorded, configured, None]
    for choice in choices:
        repository = InMemoryProcessingRepository(run)
        service, _ = make_service(
            repository,
            configured,
            RecordingOriginalProvider(),
            profile=M1_PROCESSING_PROFILE,
            parser_for_run=lambda _, choice=choice: choice,  # type: ignore[misc]
        )
        if choice is recorded:
            assert service.process(make_context(), run.id).state is ProcessingState.LEXICAL_READY
            continue
        with pytest.raises(ProcessingParserVersionError):
            service.process(make_context(), run.id)
        assert repository.run and repository.run.state is ProcessingState.FAILED
        assert not repository.lexical_outputs
    assert len(recorded.calls) == 1 and not configured.calls


@pytest.mark.parametrize(
    ("allowance", "is_covered"),
    [
        (RereadAllowance(14, 1), True),
        (RereadAllowance(13, 1), False),
        (RereadAllowance(14, 0), False),
    ],
)
def test_pdf_read_again_stays_inactive_and_within_the_confirmed_cost(
    allowance: RereadAllowance, is_covered: bool
) -> None:
    run = make_m1_run()
    repository = InMemoryProcessingRepository(run)
    repository.reread_allowance = allowance
    parser = RecordingParser(
        # 14 bytes of UTF-8, but only 12 characters.
        parsed_document=ParsedDocument(pages=(ParsedPage(page_number=1, text="Revenue €12."),)),
        parser_version=run.parser_version,
    )
    service, _ = make_service(
        repository,
        parser,
        RecordingOriginalProvider(),
        clock_values=(STARTED_AT, COMPLETED_AT, COMPLETED_AT),
        profile=M1_PROCESSING_PROFILE,
    )

    if is_covered:
        assert service.process(make_context(), run.id).state is ProcessingState.LEXICAL_READY
        ((_, chunk_set, _),) = repository.lexical_outputs
        assert not chunk_set.is_active
        return
    with pytest.raises(PdfRereadLimitError):
        service.process(make_context(), run.id)
    assert repository.run and repository.run.state is ProcessingState.FAILED
    assert repository.run.error_summary == "PDF contains more text than the confirmed cost covers"
    assert not repository.lexical_outputs


def test_preexisting_m1_dense_stage_does_not_grant_lease_ownership() -> None:
    parsing_run = make_m1_run().claim_for_processing(
        lease_id=OTHER_LEASE_ID,
        claimed_at=STARTED_AT,
        lease_expires_at=LEASE_EXPIRES_AT,
        maximum_attempts=3,
    )
    ready_run = parsing_run.mark_lexical_ready_for_indexing(lease_id=OTHER_LEASE_ID)
    repository = InMemoryProcessingRepository(ready_run)
    parser = RecordingParser(
        parsed_document=ParsedDocument(pages=(ParsedPage(page_number=1, text="Text"),)),
        parser_version=M1_PROCESSING_PROFILE.parser_version,
    )
    original_provider = RecordingOriginalProvider()
    service, unit_of_work_factory = make_service(
        repository,
        parser,
        original_provider,
        profile=M1_PROCESSING_PROFILE,
    )

    attempt = service.process_attempt(make_context(), PROCESSING_RUN_ID)

    assert attempt.run == ready_run
    assert attempt.owned_indexing_lease_id is None
    assert repository.updates == []
    assert parser.calls == []
    assert original_provider.calls == []
    assert unit_of_work_factory.transaction_count == 1


def test_parser_failure_is_recorded_safely_in_a_new_transaction() -> None:
    repository = InMemoryProcessingRepository(make_run())
    parser_error = DocumentParserError("sensitive parser detail must not be persisted")
    parser = RecordingParser(error=parser_error)
    service, unit_of_work_factory = make_service(
        repository,
        parser,
        RecordingOriginalProvider(),
    )

    with pytest.raises(DocumentParserError) as raised:
        service.process(make_context(), PROCESSING_RUN_ID)

    assert raised.value is parser_error
    assert repository.run is not None
    assert repository.run.state is ProcessingState.FAILED
    assert repository.run.error_summary == "Document parsing failed safely"
    assert "sensitive" not in repository.run.error_summary
    assert [run.state for run in repository.updates] == [
        ProcessingState.PARSING,
        ProcessingState.FAILED,
    ]
    assert repository.lexical_outputs == []
    assert unit_of_work_factory.transaction_count == 2


def test_parser_transport_failure_expires_lease_and_requests_bounded_retry() -> None:
    repository = InMemoryProcessingRepository(make_run())
    parser = RecordingParser(error=ParserTransportError("sensitive transport detail"))
    service, unit_of_work_factory = make_service(
        repository,
        parser,
        RecordingOriginalProvider(),
    )

    with pytest.raises(
        ProcessingRetryableError,
        match="processing dependency is temporarily unavailable",
    ) as raised:
        service.process(make_context(), PROCESSING_RUN_ID)

    assert raised.value.__cause__ is None
    assert "sensitive" not in str(raised.value)
    assert repository.run is not None
    assert repository.run.state is ProcessingState.PARSING
    assert repository.run.attempt_count == 1
    assert repository.run.lease_id == LEASE_ID
    assert repository.run.lease_expires_at == COMPLETED_AT
    assert repository.run.completed_at is None
    assert repository.run.error_summary is None
    assert [run.state for run in repository.updates] == [
        ProcessingState.PARSING,
        ProcessingState.PARSING,
    ]
    assert repository.lexical_outputs == []
    assert unit_of_work_factory.transaction_count == 2


def test_parser_transport_failure_at_attempt_limit_becomes_terminal() -> None:
    repository = InMemoryProcessingRepository(make_run())
    parser_error = ParserTransportError("safe adapter detail")
    parser = RecordingParser(error=parser_error)
    service, unit_of_work_factory = make_service(
        repository,
        parser,
        RecordingOriginalProvider(),
        maximum_attempts=1,
    )

    with pytest.raises(ParserTransportError) as raised:
        service.process(make_context(), PROCESSING_RUN_ID)

    assert raised.value is parser_error
    assert repository.run is not None
    assert repository.run.state is ProcessingState.FAILED
    assert repository.run.attempt_count == 1
    assert repository.run.lease_id is None
    assert repository.run.lease_expires_at is None
    assert repository.run.error_summary == "Processing attempt limit exceeded"
    assert repository.lexical_outputs == []
    assert unit_of_work_factory.transaction_count == 2


def test_memory_failure_is_recorded_without_exception_details() -> None:
    repository = InMemoryProcessingRepository(make_run())
    parser = RecordingParser(error=MemoryError("sensitive allocation detail"))
    service, unit_of_work_factory = make_service(
        repository,
        parser,
        RecordingOriginalProvider(),
    )

    with pytest.raises(MemoryError):
        service.process(make_context(), PROCESSING_RUN_ID)

    assert repository.run is not None
    assert repository.run.state is ProcessingState.FAILED
    assert repository.run.error_summary == "Processing memory limit exceeded"
    assert "sensitive" not in repository.run.error_summary
    assert unit_of_work_factory.transaction_count == 2


def test_process_hides_unknown_and_cross_workspace_run_identifiers() -> None:
    repository = InMemoryProcessingRepository(None)
    parser = RecordingParser(
        parsed_document=ParsedDocument(pages=(ParsedPage(page_number=1, text="Text"),))
    )
    original_provider = RecordingOriginalProvider()
    service, unit_of_work_factory = make_service(repository, parser, original_provider)

    with pytest.raises(ProcessingRunUnavailableError, match="unavailable"):
        service.process(make_context(), PROCESSING_RUN_ID)

    assert parser.calls == []
    assert original_provider.calls == []
    assert unit_of_work_factory.transaction_count == 1


def test_parser_version_mismatch_fails_before_original_access() -> None:
    repository = InMemoryProcessingRepository(make_run())
    parser = RecordingParser(
        parsed_document=ParsedDocument(pages=(ParsedPage(page_number=1, text="Text"),)),
        parser_version="synthetic-parser-2",
    )
    original_provider = RecordingOriginalProvider()
    service, unit_of_work_factory = make_service(repository, parser, original_provider)

    with pytest.raises(ProcessingParserVersionError, match="does not match"):
        service.process(make_context(), PROCESSING_RUN_ID)

    assert repository.run is not None
    assert repository.run.state is ProcessingState.FAILED
    assert repository.run.error_summary == "Configured parser version is unavailable"
    assert parser.calls == []
    assert original_provider.calls == []
    assert unit_of_work_factory.transaction_count == 2


def test_terminal_duplicate_is_a_no_op_without_parser_or_original_access() -> None:
    parsing = make_run().claim_for_processing(
        lease_id=OTHER_LEASE_ID,
        claimed_at=STARTED_AT,
        lease_expires_at=LEASE_EXPIRES_AT,
        maximum_attempts=3,
    )
    ready = parsing.mark_lexical_ready(
        lease_id=OTHER_LEASE_ID,
        completed_at=COMPLETED_AT,
    )
    repository = InMemoryProcessingRepository(ready)
    parser = RecordingParser(
        parsed_document=ParsedDocument(pages=(ParsedPage(page_number=1, text="Text"),))
    )
    original_provider = RecordingOriginalProvider()
    service, unit_of_work_factory = make_service(repository, parser, original_provider)

    result = service.process(make_context(), PROCESSING_RUN_ID)

    assert result == ready
    assert repository.updates == []
    assert parser.calls == []
    assert original_provider.calls == []
    assert unit_of_work_factory.transaction_count == 1


def test_active_duplicate_is_refused_without_parser_or_state_change() -> None:
    parsing = make_run().claim_for_processing(
        lease_id=OTHER_LEASE_ID,
        claimed_at=STARTED_AT,
        lease_expires_at=LEASE_EXPIRES_AT,
        maximum_attempts=3,
    )
    repository = InMemoryProcessingRepository(parsing)
    parser = RecordingParser(
        parsed_document=ParsedDocument(pages=(ParsedPage(page_number=1, text="Text"),))
    )
    original_provider = RecordingOriginalProvider()
    duplicate_at = STARTED_AT + timedelta(seconds=1)
    service, unit_of_work_factory = make_service(
        repository,
        parser,
        original_provider,
        clock_values=(duplicate_at,),
    )

    with pytest.raises(ProcessingRunAlreadyActiveError, match="active attempt") as error:
        service.process(make_context(), PROCESSING_RUN_ID)

    assert error.value.retry_at == LEASE_EXPIRES_AT
    assert repository.run == parsing
    assert repository.updates == []
    assert parser.calls == []
    assert original_provider.calls == []
    assert unit_of_work_factory.transaction_count == 1


def test_expired_lease_is_reclaimed_before_processing() -> None:
    expired_at = STARTED_AT + timedelta(seconds=1)
    parsing = make_run().claim_for_processing(
        lease_id=OTHER_LEASE_ID,
        claimed_at=STARTED_AT,
        lease_expires_at=expired_at,
        maximum_attempts=3,
    )
    repository = InMemoryProcessingRepository(parsing)
    parser = RecordingParser(
        parsed_document=ParsedDocument(pages=(ParsedPage(page_number=1, text="Text"),))
    )
    original_provider = RecordingOriginalProvider()
    completed_at = expired_at + timedelta(seconds=1)
    service, unit_of_work_factory = make_service(
        repository,
        parser,
        original_provider,
        clock_values=(expired_at, completed_at),
    )

    result = service.process(make_context(), PROCESSING_RUN_ID)

    assert result.state is ProcessingState.LEXICAL_READY
    assert result.attempt_count == 2
    assert result.completed_at == completed_at
    assert [run.attempt_count for run in repository.updates] == [2, 2]
    assert unit_of_work_factory.transaction_count == 2


def test_expired_lease_at_attempt_limit_becomes_terminal_failure() -> None:
    expired_at = STARTED_AT + timedelta(seconds=1)
    parsing = make_run().claim_for_processing(
        lease_id=OTHER_LEASE_ID,
        claimed_at=STARTED_AT,
        lease_expires_at=expired_at,
        maximum_attempts=1,
    )
    repository = InMemoryProcessingRepository(parsing)
    parser = RecordingParser(
        parsed_document=ParsedDocument(pages=(ParsedPage(page_number=1, text="Text"),))
    )
    original_provider = RecordingOriginalProvider()
    service, unit_of_work_factory = make_service(
        repository,
        parser,
        original_provider,
        clock_values=(expired_at,),
        maximum_attempts=1,
    )

    result = service.process(make_context(), PROCESSING_RUN_ID)

    assert result.state is ProcessingState.FAILED
    assert result.error_summary == "Processing attempt limit exceeded"
    assert result.attempt_count == 1
    assert result.lease_id is None
    assert parser.calls == []
    assert original_provider.calls == []
    assert unit_of_work_factory.transaction_count == 1
