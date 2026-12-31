"""A.13 checks a real PDF replacement and retained citations with synthetic providers."""

from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, select

from investment_research.answer_composition import M1_EVIDENCE_VALIDATION_PROFILE
from investment_research.infrastructure.database.document_deletion import (
    create_document_deletion_unit_of_work_factory,
)
from investment_research.infrastructure.database.pdf_upgrade import process_claimed_pdf
from investment_research.infrastructure.database.processing_retry import PostgresProcessingRecovery
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.infrastructure.database.unit_of_work import (
    create_answer_validation_unit_of_work_factory,
    create_citable_source_unit_of_work_factory,
    create_evidence_read_unit_of_work_factory,
    create_processing_unit_of_work_factory,
    create_research_retrieval_unit_of_work_factory,
)
from investment_research.infrastructure.evidence.deterministic import (
    DeterministicFixtureStatementSupportEvaluator,
    FixtureStatementSupportRule,
)
from investment_research.infrastructure.evidence.postgresql import (
    PostgresCanonicalEvidenceSpanReader,
)
from investment_research.infrastructure.generation.openai_citable_units import (
    citable_answer_profile,
)
from investment_research.infrastructure.object_storage.local import LocalObjectStorage
from investment_research.modules.documents.deletion import (
    PurgeDocumentService,
    RequestDocumentDeletionService,
)
from investment_research.modules.documents.deletion_contracts import DeleteDocumentsCommand
from investment_research.modules.documents.domain import DocumentCategory, SourceLocatorKind
from investment_research.modules.documents.persistence import DocumentRow
from investment_research.modules.evidence.application import (
    EvidenceSpanUnavailableError,
    ResolveEvidenceSpanService,
)
from investment_research.modules.evidence.contracts import (
    ContextualStatementSupportInput,
    StatementSupportResult,
)
from investment_research.modules.evidence.support_context import (
    build_document_contextual_support_input,
)
from investment_research.modules.operations.application import ProviderBudgetPolicy
from investment_research.modules.processing.application import (
    M1_PROCESSING_PROFILE,
    PDF_SEARCH_CONTEXT_PROFILE,
    ProcessDocumentService,
)
from investment_research.modules.processing.contracts import (
    ParsedBlockV2,
    ParsedPdfDocument,
    ParserLimits,
)
from investment_research.modules.processing.domain import ProcessingState, StructureBlockType
from investment_research.modules.processing.pdf_batch import (
    ConfirmPdfBatch,
    PdfSelection,
    PdfTarget,
)
from investment_research.modules.processing.persistence import ChunkRow, PdfBatchMemberRow
from investment_research.modules.research.answer_validation import GenerateValidatedAnswerService
from investment_research.modules.research.citable_generation import CitableGenerationInputBuilder
from investment_research.modules.research.citable_unit_contracts import CitableUnitError
from investment_research.modules.research.contracts import (
    ResearchModel,
    ResearchRetrievalInput,
    ResearchRetrievalResult,
    ValidatedAnswerResult,
)
from investment_research.modules.research.domain import AnswerState
from investment_research.modules.search.contracts import DenseRetrievalHit
from tests.integration.test_document_deletion_postgresql import RecordingVectorPurger
from tests.integration.test_processing_retry_postgresql import _fake_pdf_index
from tests.integration.test_processing_service_postgresql import (
    capture_fixture,
    make_processing_service,
)
from tests.integration.test_rrf_retrieval_postgresql import make_service
from tests.integration.test_sec_confirmation_postgresql import workspace
from tests.unit.test_openai_citable_unit_answer_generator import make_generator


@pytest.mark.parametrize("kind", ["report", "transcript", "table", "reread"])
def test_retrieve_cite_replace_reopen_and_purge(
    integration_database_engine: Engine, tmp_path: Path, kind: str
) -> None:
    engine = integration_database_engine
    sessions = create_session_factory(engine)
    ctx, foreign = workspace(engine), workspace(engine)
    store = LocalObjectStorage(tmp_path / "objects")
    profile = M1_PROCESSING_PROFILE
    capture = capture_fixture(engine, ctx, store, profile=profile)
    version, old = capture.document_version_id, capture.processing_run_id
    limits = ParserLimits(max_pages=10, max_extracted_characters=100000)
    first, quote = "Operating results.", "Revenue rose €12 million 📈."
    label = "A - Casey Lin {BIO 123 <GO>}"
    question = "What drove growth?"
    prefix = ""
    if kind == "transcript":
        with sessions.begin() as db:
            document = db.get(DocumentRow, capture.document_id)
            assert document is not None
            document.document_type = DocumentCategory.TRANSCRIPT
        first = f"Questions And Answers\nQ - Riley Stone {{BIO 456 <GO>}}\n\n{question}"
        prefix = f"{label}\n\n"
    if kind == "table":
        first, quote = "(Millions)", "Revenue  12  10"
    parser = Mock(parser_version=profile.parser_version)
    parser.parse.return_value = ParsedPdfDocument(
        physical_page_count=1,
        blocks=tuple(
            ParsedBlockV2(
                ordinal=i,
                source_locator_kind=SourceLocatorKind.PDF_PAGE,
                page_number=1,
                block_type=StructureBlockType.PARAGRAPH,
                text=value,
                start_character=start,
                end_character=start + len(value),
            )
            for i, (start, value) in enumerate(((0, first), (len(first) + 1, prefix + quote)))
        ),
    )
    initial = make_processing_service(
        engine,
        store,
        limits=limits,
        parser=parser,
        timestamps=iter((datetime.now(UTC), datetime.now(UTC))),
        profile=profile,
    )
    staged = initial.process_attempt(ctx, old)
    index, _ = _fake_pdf_index(engine)
    index.index(ctx, old, owned_lease_id=staged.owned_indexing_lease_id)
    builder = CitableGenerationInputBuilder(
        create_citable_source_unit_of_work_factory(sessions, include_sec_html=True)
    )
    resolver = ResolveEvidenceSpanService(create_evidence_read_unit_of_work_factory(sessions))

    def chunks(run: UUID) -> tuple[UUID, ...]:
        with sessions() as db:
            return tuple(
                db.scalars(
                    select(ChunkRow.id)
                    .where(ChunkRow.processing_run_id == run)
                    .order_by(ChunkRow.ordinal)
                )
            )

    def retrieve(*keys: UUID) -> ResearchRetrievalResult:
        service = make_service(
            engine,
            tuple(DenseRetrievalHit(chunk_id=k, raw_score=0.9) for k in keys),
            repositories=create_research_retrieval_unit_of_work_factory(
                sessions, include_sec_html=True, lexical_strategy="weighted_or"
            ),
        )
        return service.retrieve(ctx, ResearchRetrievalInput(question="revenue"))

    def answer(
        result: ResearchRetrievalResult, offset: int, start: int = len(prefix)
    ) -> ValidatedAnswerResult:
        request = builder.build(ctx, result)
        (unit,) = [u for u in request.catalog.units if u.text == quote]
        assert unit.member_offset == offset
        (source,) = request.catalog.sources
        if kind == "transcript":
            (turn,) = [
                t
                for t in source.transcript_contexts
                if t.contains(unit.chunk_start, unit.chunk_end)
            ]
            assert (turn.speaker_label, turn.question_excerpt) == (label, question)
        if kind == "table":
            assert source.table_unit_header == first

        class CheckSupport(DeterministicFixtureStatementSupportEvaluator):
            def evaluate_contextual(
                self, request: ContextualStatementSupportInput
            ) -> StatementSupportResult:
                (evidence,) = request.evidence
                assert evidence.reference.exact_text == quote
                if kind == "transcript":
                    t = evidence.transcript_context
                    assert t and (t.speaker_label, t.question_excerpt) == (label, question)
                    assert t.start_character == len(prefix)
                else:
                    assert evidence.transcript_context is None
                assert evidence.table_unit_header == (first if kind == "table" else None)
                return self.evaluate(request.statement, [evidence.reference.exact_text])

        model, client = make_generator(
            request,
            model=ResearchModel.LUNA_6,
            payload={
                "coverage_status": "COMPLETE",
                "rendered_text": quote,
                "missing_information": None,
                "statements": [
                    {
                        "text": quote,
                        "source_unit_ids": [f"u{request.catalog.units.index(unit) + 1}"],
                    }
                ],
            },
        )
        client.responses.overrides["model"] = ResearchModel.LUNA_6.value
        generated = GenerateValidatedAnswerService(
            generation_input_builder=builder,
            unit_of_work_factory=create_answer_validation_unit_of_work_factory(
                sessions, include_sec_html=True, include_document_attribution=True
            ),
            answer_generator=model,
            support_context_builder=build_document_contextual_support_input,
            support_evaluator=CheckSupport(
                [FixtureStatementSupportRule(statement=quote, evidence_text=quote)]
            ),
            generation_profile=citable_answer_profile(ResearchModel.LUNA_6),
            validation_profile=M1_EVIDENCE_VALIDATION_PROFILE,
            insufficient_message="Insufficient evidence.",
        ).generate(ctx, result)
        assert generated.answer.state == AnswerState.STREAMED
        (span,) = generated.evidence_spans
        assert span.exact_text == quote and span.page_number == 1
        assert span.structure_block_id == unit.key.structure_block_id
        assert (span.start_character, span.end_character) == (start, start + len(quote))
        assert resolver.resolve(ctx, span.id).span == span
        return generated

    _, stale = chunks(old)
    original = retrieve(stale)
    before = answer(original, 0)
    reread = PDF_SEARCH_CONTEXT_PROFILE if kind == "reread" else None
    service = PostgresProcessingRecovery(
        sessions, True, False, enable_pdf_upgrade=reread is None, pdf_profile=reread
    )
    budget = ProviderBudgetPolicy(100000)
    selection = PdfSelection(items=(PdfTarget(document_version_id=version, expected_run=old),))
    preview = service.preview_pdf_batch(ctx, selection, budget)
    command = ConfirmPdfBatch(
        items=selection.items,
        request_id=uuid4(),
        confirmed=True,
        quote_digest=preview.quote_digest,
        with_retries_micro_usd=preview.with_retries_micro_usd,
    )
    (candidate,) = service.queue_pdf_batch(ctx, command, budget).items
    key = candidate.processing_run_id
    worker = ProcessDocumentService(
        parser=Mock(),
        original_provider=Mock(),
        unit_of_work_factory=create_processing_unit_of_work_factory(sessions),
        parser_limits=limits,
        pdf_processor=partial(process_claimed_pdf, sessions),
        profile=profile,
    )
    if reread is not None:
        # The new parser returns the same page as one block.
        text = f"{first}\n{quote}"
        parser = Mock(parser_version=reread.parser_version)
        parser.parse.return_value = ParsedPdfDocument(
            physical_page_count=1,
            blocks=(
                ParsedBlockV2(
                    ordinal=0,
                    source_locator_kind=SourceLocatorKind.PDF_PAGE,
                    page_number=1,
                    block_type=StructureBlockType.PARAGRAPH,
                    text=text,
                    start_character=0,
                    end_character=len(text),
                ),
            ),
        )
        worker = make_processing_service(
            engine,
            store,
            limits=limits,
            parser=parser,
            timestamps=iter((datetime.now(UTC), datetime.now(UTC))),
            profile=reread,
        )
    attempt = worker.process_attempt(ctx, key)
    (packed,) = chunks(key)
    assert [s.chunk_id for s in retrieve(packed, stale).sources] == [stale]
    assert (
        index.index(ctx, key, owned_lease_id=attempt.owned_indexing_lease_id).state
        == ProcessingState.SEARCHABLE
    )
    with pytest.raises(CitableUnitError):
        builder.build(ctx, original)
    current = retrieve(stale, packed)
    assert [s.chunk_id for s in current.sources] == [packed]
    after = (
        answer(current, 0, len(first) + 1)
        if reread is not None
        else answer(current, len(first) + 1)
    )
    assert before.evidence_spans[0].structure_block_id != after.evidence_spans[0].structure_block_id
    for saved in (before, after):
        (span,) = saved.evidence_spans
        assert resolver.resolve(ctx, span.id).span == span
        with pytest.raises(EvidenceSpanUnavailableError):
            resolver.resolve(foreign, span.id)
        with sessions() as db:
            reader = PostgresCanonicalEvidenceSpanReader(db)
            linked = reader.get_span_source(ctx, span.id, answer_id=saved.answer.id)
            assert linked and linked.linked_to_streamed_answer and linked.span == span
            unrelated = reader.get_span_source(ctx, span.id, answer_id=uuid4())
            assert unrelated and not unrelated.linked_to_streamed_answer

    deletion = create_document_deletion_unit_of_work_factory(sessions)
    RequestDocumentDeletionService(deletion).request(
        ctx, DeleteDocumentsCommand(document_ids=(capture.document_id,))
    )
    for saved in (before, after):
        with pytest.raises(EvidenceSpanUnavailableError):
            resolver.resolve(ctx, saved.evidence_spans[0].id)
    purger = RecordingVectorPurger()
    purge = PurgeDocumentService(deletion, store, purger)
    receipt = purge.purge(ctx, capture.document_id)
    assert purge.purge(ctx, capture.document_id) == receipt
    assert len(purger.calls) == 1 and len(purger.calls[0][1]) == 3
    with sessions() as db:
        assert (
            db.scalar(
                select(PdfBatchMemberRow).where(PdfBatchMemberRow.request_id == command.request_id)
            )
            is None
        )
        for saved in (before, after):
            assert (
                PostgresCanonicalEvidenceSpanReader(db).get_span_source(
                    ctx, saved.evidence_spans[0].id
                )
                is None
            )
