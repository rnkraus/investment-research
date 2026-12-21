"""Private HTML citation lifecycle with synthetic answer records and no providers."""

from dataclasses import replace
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import Engine, select, update

from investment_research.infrastructure.database.document_deletion import (
    create_document_deletion_unit_of_work_factory,
)
from investment_research.infrastructure.database.sec_chunks import _publish
from investment_research.infrastructure.database.sec_extraction import SecHtmlExtractionService
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.infrastructure.database.unit_of_work import (
    create_evidence_read_unit_of_work_factory,
)
from investment_research.infrastructure.evidence.sec_history import SecCitationHistory
from investment_research.infrastructure.evidence.sec_members import MemberCitationProbe
from investment_research.infrastructure.object_storage.local import LocalObjectStorage
from investment_research.modules.documents.deletion import (
    PurgeDocumentService,
    RequestDocumentDeletionService,
)
from investment_research.modules.documents.deletion_contracts import DeleteDocumentsCommand
from investment_research.modules.documents.domain import StorageKey
from investment_research.modules.documents.persistence import DocumentRow, DocumentVersionRow
from investment_research.modules.evidence.application import (
    EvidenceSpanUnavailableError,
    ResolveEvidenceSpanService,
)
from investment_research.modules.evidence.contracts import (
    StatementSupportDecision,
    StatementSupportResult,
)
from investment_research.modules.evidence.domain import (
    EvidenceRelationship,
    EvidenceSpan,
    StatementEvidence,
)
from investment_research.modules.evidence.persistence import (
    EvidenceSpanRow,
    SqlAlchemyEvidenceRepository,
    StatementEvidenceRow,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.processing.domain import ProcessingRun, StructureBlock
from investment_research.modules.processing.persistence import (
    ChunkSourceRangeRow,
    ProcessingRunRow,
    StructureBlockRow,
)
from investment_research.modules.research.citable_unit_contracts import CitableUnitError
from investment_research.modules.research.contracts import ResearchRetrievalInput
from investment_research.modules.research.conversation_history import ConversationTurnOutcome
from investment_research.modules.research.conversation_persistence import ConversationTurnRow
from investment_research.modules.research.persistence import AnswerRow, ResearchRequestRow
from investment_research.modules.search.contracts import DenseRetrievalHit
from investment_research.modules.search.persistence import RetrievalRunRow
from investment_research.modules.sec.persistence import SecHtmlExtractionRow
from tests.integration.factories import (
    RetrievalResultFixture,
    make_answer_result,
    make_research_source,
    persist_answer_result,
)
from tests.integration.test_conversation_history_postgresql import reader
from tests.integration.test_conversations_postgresql import admission, finish
from tests.integration.test_document_deletion_postgresql import RecordingVectorPurger
from tests.integration.test_rrf_retrieval_postgresql import make_service
from tests.integration.test_sec_confirmation_postgresql import workspace
from tests.integration.test_sec_html_extraction_postgresql import RestrictedParser
from tests.integration.test_sec_hybrid_postgresql import mixed_repositories
from tests.integration.test_sec_indexing_postgresql import index_synthetic_html


@pytest.mark.parametrize("case", ["reprocess", "purge", "incognito"])
def test_sec_history(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    engine = integration_database_engine
    indexed = index_synthetic_html(engine, tmp_path, monkeypatch)
    assert indexed
    context, (prose, cell) = indexed
    sessions = create_session_factory(engine)
    storage = LocalObjectStorage(tmp_path / "objects")
    tokens = ResolveEvidenceSpanService(create_evidence_read_unit_of_work_factory(sessions))
    history = SecCitationHistory(sessions, storage, tokens)
    service = make_service(
        engine,
        tuple(DenseRetrievalHit(chunk_id=x.id, raw_score=0.8) for x in (prose, cell)),
        repositories=mixed_repositories(engine),
    )
    turn = admission(uuid4(), 0)
    private = case == "incognito"
    result = service.retrieve(
        context,
        ResearchRetrievalInput(
            question="revenue", incognito=private, conversation_turn=None if private else turn
        ),
    )
    probe = MemberCitationProbe(sessions)
    catalog = probe.load(context, result)
    handle = next(u.id for u in catalog.units if u.proposal.exact_text.startswith("📊"))
    evaluator = Mock()
    evaluator.evaluate.return_value = StatementSupportResult(
        decision=StatementSupportDecision(supported=True),
        usage=ProviderUsage(input_units=0, output_units=0),
    )
    (ref,), judgment = probe.check_statement(
        context, result, catalog, "📊 Operating margins grew.", (handle,), evaluator
    )
    assert judgment.decision.supported and ref.structure_block_id != prose.structure_block_id
    now = datetime.now(UTC)
    with sessions.begin() as db:
        span = SqlAlchemyEvidenceRepository(db).get_or_add_span(
            context,
            EvidenceSpan(
                id=uuid4(),
                workspace_id=context.workspace_id,
                created_at=now,
                **ref.model_dump(exclude={"document_id", "retrieval_candidate_id"}),
            ),
        )
        block = StructureBlock.model_validate(
            db.get(StructureBlockRow, span.structure_block_id), from_attributes=True
        )
    reference = tokens.issue_incognito_reference(context, span.id)
    assert history.incognito(context, reference).span == span
    with pytest.raises(EvidenceSpanUnavailableError):
        history.incognito(context, span.id)
    with pytest.raises(EvidenceSpanUnavailableError):
        history.incognito(context.model_copy(update={"user_id": uuid4()}), reference)
    with pytest.raises(EvidenceSpanUnavailableError):
        tokens.resolve(context, reference)
    if private:
        with sessions() as db:
            request = db.get(ResearchRequestRow, result.request.id)
            run = db.get(RetrievalRunRow, result.retrieval_run.id)
            assert request and run
            assert request.question == run.query_text == run.normalized_query == "[incognito]"
            for model in (AnswerRow, ConversationTurnRow, StatementEvidenceRow):
                assert (
                    db.scalar(select(model).where(model.workspace_id == context.workspace_id))
                    is None
                )
        monkeypatch.setattr(
            "investment_research.modules.evidence.application.monotonic", lambda: float("inf")
        )
        with pytest.raises(EvidenceSpanUnavailableError):
            history.incognito(context, reference)
        return

    # Only the test fixture simulates a saved terminal answer for this private probe.
    source = replace(
        make_research_source(), context=context, request=result.request, blocks=(block,)
    )
    saved = make_answer_result(
        source, RetrievalResultFixture(result.retrieval_run, result.candidates)
    )
    persist_answer_result(engine, source, saved)
    answer = saved.answer.id
    with pytest.raises(EvidenceSpanUnavailableError):
        history.saved(context, answer, span.id)
    statement = saved.statements[0].id
    with sessions.begin() as db:
        SqlAlchemyEvidenceRepository(db).add_statement_evidence(
            context,
            statement,
            (
                StatementEvidence(
                    id=uuid4(),
                    workspace_id=context.workspace_id,
                    answer_statement_id=statement,
                    evidence_span_id=span.id,
                    relationship=EvidenceRelationship.SUPPORTS,
                    display_order=0,
                    created_at=now,
                ),
            ),
        )
    finish(engine, source, turn.turn_id, now)
    restored = reader(engine).read(context, turn.conversation_id).turns[0]
    assert (
        restored.answer and restored.answer.statements[0].citations[0].evidence_span_id == span.id
    )
    first = history.saved(context, answer, span.id)
    assert first.span == span and first.is_current_version
    with pytest.raises(EvidenceSpanUnavailableError):
        history.saved(workspace(engine), answer, span.id)
    with pytest.raises(EvidenceSpanUnavailableError):
        history.saved(context, uuid4(), span.id)
    damaged = Mock()

    def corrupt(owner: WorkspaceContext, key: StorageKey) -> BytesIO:
        with storage.open(owner, key) as stream:
            body = stream.read()
        return BytesIO(bytes([body[0] ^ 1]) + body[1:])

    damaged.open.side_effect = corrupt
    with pytest.raises(EvidenceSpanUnavailableError):
        replace(history, storage=damaged).saved(context, answer, span.id)

    if case == "reprocess":
        successor = uuid4()
        with sessions.begin() as db:
            previous = db.get(ProcessingRunRow, block.processing_run_id)
            assert previous
            data = previous.to_domain().model_dump()
            data.update(
                id=successor,
                created_at=datetime.now(UTC),
                state="CAPTURED",
                started_at=None,
                completed_at=None,
                attempt_count=0,
            )
            db.add(ProcessingRunRow.from_domain(ProcessingRun.model_validate(data)))
        extraction = SecHtmlExtractionService(sessions, storage, RestrictedParser())
        extraction.extract(context, successor)
        assert _publish(extraction, context, successor, indexing_lease=uuid4())
        with pytest.raises(CitableUnitError):
            probe.load(context, result)
        assert history.saved(context, answer, span.id) == first
        with sessions.begin() as db:
            version = db.get(DocumentVersionRow, span.document_version_id)
            assert version
            newer = DocumentVersionRow.from_domain(
                version.to_domain().model_copy(update={"id": uuid4(), "version_number": 2})
            )
            db.add(newer)
            db.flush()
            db.execute(
                update(DocumentRow)
                .where(DocumentRow.id == ref.document_id)
                .values(current_version_id=newer.id)
            )
        assert history.saved(context, answer, span.id) == replace(first, is_current_version=False)
        assert reader(engine).read(context, turn.conversation_id).turns[0].answer == restored.answer
        with pytest.raises(EvidenceSpanUnavailableError):
            history.incognito(context, reference)
        return

    uow = create_document_deletion_unit_of_work_factory(sessions)

    def delete_during_read(owner: WorkspaceContext, key: StorageKey) -> BytesIO:
        with storage.open(owner, key) as stream:
            body = stream.read()
        RequestDocumentDeletionService(uow).request(
            context, DeleteDocumentsCommand(document_ids=(ref.document_id,))
        )
        return BytesIO(body)

    racing = Mock()
    racing.open.side_effect = delete_during_read
    with pytest.raises(EvidenceSpanUnavailableError):
        replace(history, storage=racing).saved(context, answer, span.id)
    racing.open.assert_called_once()
    for expected in (ConversationTurnOutcome.ANSWER_UNAVAILABLE, ConversationTurnOutcome.REMOVED):
        if expected == ConversationTurnOutcome.REMOVED:
            PurgeDocumentService(uow, storage, RecordingVectorPurger()).purge(
                context, ref.document_id
            )
        deleted = reader(engine).read(context, turn.conversation_id).turns[0]
        assert deleted.outcome == expected and deleted.answer is None
        with pytest.raises(EvidenceSpanUnavailableError):
            history.saved(context, answer, span.id)
        with pytest.raises(EvidenceSpanUnavailableError):
            history.incognito(context, reference)
        with pytest.raises(CitableUnitError):
            probe.load(context, result)
    with sessions() as db:
        for record in (
            EvidenceSpanRow,
            StructureBlockRow,
            ChunkSourceRangeRow,
            SecHtmlExtractionRow,
        ):
            assert (
                db.scalar(select(record).where(record.workspace_id == context.workspace_id)) is None
            )
