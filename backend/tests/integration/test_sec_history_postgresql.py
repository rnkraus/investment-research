"""Private HTML citation lifecycle with synthetic answer records and no providers."""

from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, update

from investment_research.api.contracts import AnswerCitationEvent
from investment_research.api.conversation_contracts import to_conversation_detail
from investment_research.api.dependencies import get_workspace_context
from investment_research.api.routes.research import build_research_stream_events
from investment_research.api.routes.sec_evidence import SecSourceResult, create_sec_evidence_router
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
from investment_research.main import create_app
from investment_research.modules.documents.deletion import (
    PurgeDocumentService,
    RequestDocumentDeletionService,
)
from investment_research.modules.documents.deletion_contracts import (
    DeleteDocumentsCommand,
    DocumentDeletionState,
)
from investment_research.modules.documents.domain import SourceLocatorKind, StorageKey
from investment_research.modules.documents.persistence import (
    DocumentRow,
    DocumentVersionRow,
    OriginalArtifactRow,
)
from investment_research.modules.documents.ports import ObjectNotFoundError
from investment_research.modules.evidence.application import (
    EvidenceSpanUnavailableError,
    ResolveEvidenceSpanService,
)
from investment_research.modules.evidence.contracts import (
    StatementSupportDecision,
    StatementSupportResult,
)
from investment_research.modules.evidence.domain import (
    AnswerValidation,
    EvidenceRelationship,
    EvidenceSpan,
    StatementEvidence,
    ValidationRule,
)
from investment_research.modules.evidence.persistence import (
    EvidenceSpanRow,
    SqlAlchemyEvidenceRepository,
    StatementEvidenceRow,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.processing.application import M1_PROCESSING_PROFILE
from investment_research.modules.processing.domain import ProcessingRun, StructureBlock
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ChunkSourceRangeRow,
    ProcessingRunRow,
    StructureBlockRow,
)
from investment_research.modules.research.citable_unit_contracts import CitableUnitError
from investment_research.modules.research.contracts import (
    ResearchRetrievalInput,
    ValidatedAnswerResult,
)
from investment_research.modules.research.conversation_history import ConversationTurnOutcome
from investment_research.modules.research.conversation_persistence import ConversationTurnRow
from investment_research.modules.research.persistence import AnswerRow, ResearchRequestRow
from investment_research.modules.search.application import dense_vector_id
from investment_research.modules.search.contracts import DenseRetrievalHit
from investment_research.modules.search.persistence import RetrievalRunRow
from investment_research.modules.sec.persistence import (
    SecDocumentSourceRow,
    SecHtmlExtractionRow,
    SecSourceIssuerRow,
)
from investment_research.settings import ApiSettings
from tests.integration.factories import (
    RetrievalResultFixture,
    make_answer_result,
    make_research_source,
    persist_answer_result,
)
from tests.integration.test_conversation_history_postgresql import reader
from tests.integration.test_conversations_postgresql import admission, finish
from tests.integration.test_document_deletion_postgresql import RecordingVectorPurger
from tests.integration.test_rrf_retrieval_postgresql import RecordingReranker, make_service
from tests.integration.test_sec_confirmation_postgresql import workspace
from tests.integration.test_sec_html_extraction_postgresql import RestrictedParser, _capture
from tests.integration.test_sec_hybrid_postgresql import mixed_repositories
from tests.integration.test_sec_indexing_postgresql import index_synthetic_html


@pytest.mark.parametrize("case", ["reprocess", "purge", "incognito", "quarterly"])
def test_sec_history(
    integration_api_settings: ApiSettings,
    integration_database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    engine = integration_database_engine
    quarterly = case == "quarterly"
    indexed = index_synthetic_html(engine, tmp_path, monkeypatch, quarterly=quarterly)
    assert indexed
    context, (prose, cell) = indexed
    sessions = create_session_factory(engine)
    storage = LocalObjectStorage(tmp_path / "objects")
    tokens = ResolveEvidenceSpanService(create_evidence_read_unit_of_work_factory(sessions))
    history = SecCitationHistory(sessions, storage, tokens)
    from investment_research.infrastructure.evidence.sec_reading import current_page
    from investment_research.modules.sec.sources import SecSourceUnavailableError

    version_id = prose.document_version_id
    original_run = prose.processing_run_id
    monkeypatch.setattr("investment_research.infrastructure.evidence.sec_reading.PAGE_SIZE", 2)
    first_page = current_page(sessions, storage, context, version_id, original_run, 0)
    assert first_page.pages == 2 and first_page.previous_ordinal == -1
    assert [b.text for b in first_page.blocks] == ["Revenue & profit", "📊 Operating margins grew."]
    last = current_page(sessions, storage, context, version_id, original_run, 1)
    assert last.previous_ordinal == 1 and last.blocks[0].cell and last.blocks[0].text == "12%"
    with pytest.raises(SecSourceUnavailableError):
        current_page(sessions, storage, workspace(engine), version_id, original_run, 0)
    with pytest.raises(SecSourceUnavailableError):
        current_page(sessions, storage, context, version_id, original_run, 2)
    reranker = RecordingReranker() if case == "purge" else None
    service = make_service(
        engine,
        tuple(DenseRetrievalHit(chunk_id=x.id, raw_score=0.8) for x in (prose, cell)),
        repositories=mixed_repositories(engine),
        reranker=reranker,
    )
    turn = admission(uuid4(), 0)
    private = case == "incognito"
    result = service.retrieve(
        context,
        ResearchRetrievalInput(
            question="revenue", incognito=private, conversation_turn=None if private else turn
        ),
    )
    if reranker:
        assert len(reranker.requests) == 1
        assert [s.chunk_id for s in result.sources] == [cell.id, prose.id]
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
    evaluator.evaluate.assert_called_once_with(
        "📊 Operating margins grew.", ("📊 Operating margins grew.",)
    )
    if quarterly:
        # A nearby physical cell has no inferred period, metric or currency.
        literal = next(u for u in catalog.units if u.proposal.exact_text == "12%")
        (cell_ref,) = catalog.resolve((literal.id,))
        assert cell_ref.structure_block_id == cell.structure_block_id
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
    link = StatementEvidence(
        id=uuid4(),
        workspace_id=context.workspace_id,
        answer_statement_id=statement,
        evidence_span_id=span.id,
        relationship=EvidenceRelationship.SUPPORTS,
        display_order=0,
        created_at=now,
    )
    with sessions.begin() as db:
        SqlAlchemyEvidenceRepository(db).add_statement_evidence(context, statement, (link,))
    aggregate = ValidatedAnswerResult(
        answer=saved.answer,
        statements=saved.statements,
        evidence_spans=(span,),
        statement_evidence=(link,),
        validations=(
            AnswerValidation(
                id=uuid4(),
                workspace_id=context.workspace_id,
                answer_id=answer,
                rule=ValidationRule.EXACT_SOURCE_SPAN,
                passed=True,
                validation_config_version="synthetic-v1",
                validated_at=now,
            ),
        ),
    )
    for ids in (None, {span.id: reference}):
        events = build_research_stream_events(aggregate, citation_ids=ids)
        (event,) = [item for item in events if isinstance(item, AnswerCitationEvent)]
        assert event.sec_source == ("incognito" if ids else answer)
        assert event.evidence_span_id == (reference if ids else span.id)
    finish(engine, source, turn.turn_id, now)
    conversation = reader(engine).read(context, turn.conversation_id)
    public = to_conversation_detail(conversation).turns[0].answer
    assert public and public.statements[0].citations[0].sec_source == answer
    restored = conversation.turns[0]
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
            replacement = ProcessingRunRow.from_domain(ProcessingRun.model_validate(data))
            replacement.replaces_run_id = previous.id
            db.add(replacement)
        extraction = SecHtmlExtractionService(sessions, storage, RestrictedParser())
        extraction.extract(context, successor)
        lease = uuid4()
        assert _publish(extraction, context, successor, indexing_lease=lease)
        assert probe.load(context, result) == catalog
        # Simulate the visibility receipt. The indexing test covers provider delivery.
        from investment_research.infrastructure.database.unit_of_work import (
            sqlalchemy_processing_unit_of_work,
        )

        with sqlalchemy_processing_unit_of_work(sessions) as work:
            pending = work.processing.get_run_by_id_for_update(context, successor)
            assert pending
            indexing = pending.begin_indexing(lease_id=lease)
            assert work.processing.update_run(context, indexing)
            assert work.processing.update_run(
                context, indexing.mark_searchable(lease_id=lease, completed_at=datetime.now(UTC))
            )
        with pytest.raises(CitableUnitError):
            probe.load(context, result)
        assert history.saved(context, answer, span.id) == first
        with pytest.raises(SecSourceUnavailableError):
            current_page(sessions, storage, context, version_id, original_run, 0)
        assert current_page(sessions, storage, context, version_id, successor, 0).run == successor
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
        app = create_app(
            integration_api_settings.model_copy(
                update={"object_storage_root": tmp_path / "objects"}
            )
        )
        app.dependency_overrides[get_workspace_context] = lambda: context
        app.include_router(create_sec_evidence_router(history))
        with TestClient(app) as client:
            path = f"/api/v1/answers/{answer}/evidence-spans/{span.id}"
            response = client.get(path)
            assert response.status_code == 200
            assert response.headers["cache-control"] == "private, no-store"
            view = SecSourceResult.model_validate(response.json())
            assert view.answer_id == answer and not view.is_current_version
            assert view.version_number == 1 and view.citation.evidence_span_id == span.id
            assert view.citation.document_version_id == span.document_version_id
            assert view.before and view.before.text == "Revenue & profit"
            assert view.block.text == "📊 Operating margins grew."
            assert view.after and view.after.kind == "TABLE" and view.after.text == "12%"
            retained = client.get(path + "/reading")
            assert retained.status_code == 200 and retained.json()["processing_run_id"] == str(
                original_run
            )
            assert client.get(path + "/reading?page=1").json()["blocks"][0]["text"] == "12%"
            assert client.get(path + "/reading?page=2").status_code == 404
            assert (
                client.get(path.replace(str(answer), str(uuid4())) + "/reading").status_code == 404
            )
            assert client.get(path + "/original").status_code == 404
            assert client.get(path.replace(str(answer), str(uuid4()))).status_code == 404
            assert client.get(f"/api/v1/incognito/evidence-spans/{reference}").status_code == 404
        with pytest.raises(EvidenceSpanUnavailableError):
            history.incognito(context, reference)
        return

    assert block.text[span.start_character : span.end_character] == span.exact_text
    assert span.exact_text == "📊 Operating margins grew."
    # Follow the same imported artifact and both citation URLs through deletion.
    with sessions() as db:
        original = (
            db.scalars(
                select(OriginalArtifactRow).where(
                    OriginalArtifactRow.workspace_id == context.workspace_id,
                    OriginalArtifactRow.document_version_id == span.document_version_id,
                )
            )
            .one()
            .to_domain()
        )
        source_row = db.scalars(
            select(SecDocumentSourceRow).where(
                SecDocumentSourceRow.workspace_id == context.workspace_id
            )
        ).one()
        issuer = db.scalars(
            select(SecSourceIssuerRow).where(
                SecSourceIssuerRow.workspace_id == context.workspace_id
            )
        ).one()
        assert source_row.document_version_id == issuer.document_version_id == version_id
        assert issuer.form == ("10-Q" if quarterly else "6-K")
        assert (source_row.filename, source_row.document_type, source_row.sequence) == (
            ("quarter.htm", "10-Q", 1) if quarterly else ("letter.htm", "EX-99.2", 3)
        )
        with storage.open(context, original.storage_key) as stream:
            assert (
                sha256(stream.read()).hexdigest()
                == original.checksum_sha256
                == source_row.original_sha256
            )
    app = create_app(
        integration_api_settings.model_copy(update={"object_storage_root": tmp_path / "objects"})
    )
    app.dependency_overrides[get_workspace_context] = lambda: context
    app.include_router(create_sec_evidence_router(history))
    from investment_research.api.dependencies import get_container
    from investment_research.api.routes.sec_evidence import archive_reader

    app.include_router(archive_reader)
    app.dependency_overrides[get_container] = lambda: Mock(
        session_factory=sessions, object_storage=storage
    )
    archive_url = f"/api/v1/document-versions/{version_id}/reading/{original_run}"
    saved_url = f"/api/v1/answers/{answer}/evidence-spans/{span.id}"
    temporary_url = f"/api/v1/incognito/evidence-spans/{reference}"
    with TestClient(app) as client:
        for address in (archive_url, saved_url + "/reading", temporary_url + "/reading"):
            page = client.get(address)
            assert page.status_code == 200 and "no-store" in page.headers["cache-control"]
            assert page.json()["blocks"][1]["text"] == span.exact_text
            assert client.get(address + "?page=-1").status_code == 422
        for url in (saved_url, temporary_url):
            response = client.get(url)
            assert response.status_code == 200
            view = SecSourceResult.model_validate(response.json())
            assert view.citation.document_version_id == original.document_version_id
            assert view.citation.locator.kind == "HTML_BLOCK"
            assert view.citation.locator.structure_block_id == block.id
            assert (
                view.citation.exact_text == saved.statements[0].text == "📊 Operating margins grew."
            )
            assert view.before and view.before.text == "Revenue & profit"
            assert view.after and view.after.text == "12%"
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
            vectors = RecordingVectorPurger()
            purge = PurgeDocumentService(uow, storage, vectors)
            receipt = purge.purge(context, ref.document_id)
            assert receipt.state == DocumentDeletionState.COMPLETED
            assert purge.purge(context, ref.document_id) == receipt
            ((scope, deleted_ids),) = vectors.calls
            assert scope == context.workspace_id and len(deleted_ids) == 2
            assert set(deleted_ids) == {
                dense_vector_id(
                    context,
                    chunk_id=item.id,
                    embedding_config_version=M1_PROCESSING_PROFILE.embedding_config_version,
                )
                for item in (prose, cell)
            }
            with pytest.raises(ObjectNotFoundError), storage.open(context, original.storage_key):
                pytest.fail("purged SEC original is still readable")
        with TestClient(app) as client:
            for url in (
                saved_url,
                temporary_url,
                archive_url,
                saved_url + "/reading",
                temporary_url + "/reading",
            ):
                denied = client.get(url)
                assert denied.status_code == 404
                assert denied.json()["error"]["code"] == "NOT_FOUND"
                assert span.exact_text not in denied.text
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
            SecDocumentSourceRow,
            OriginalArtifactRow,
            DocumentVersionRow,
            ProcessingRunRow,
            ChunkSetRow,
            ChunkRow,
            AnswerRow,
            StatementEvidenceRow,
            EvidenceSpanRow,
            StructureBlockRow,
            ChunkSourceRangeRow,
            SecHtmlExtractionRow,
        ):
            assert (
                db.scalar(select(record).where(record.workspace_id == context.workspace_id)) is None
            )


def test_sec_source_window(
    integration_api_settings: ApiSettings,
    integration_database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = integration_database_engine
    context, capture, _, storage, _ = _capture(engine, tmp_path, monkeypatch, "source_view")
    sessions = create_session_factory(engine)
    SecHtmlExtractionService(sessions, storage, RestrictedParser()).extract(
        context, capture.processing_run_id
    )
    tokens = ResolveEvidenceSpanService(create_evidence_read_unit_of_work_factory(sessions))
    history = SecCitationHistory(sessions, storage, tokens)
    quote = "Revenue"
    with sessions.begin() as db:
        block = db.scalar(
            select(StructureBlockRow).where(
                StructureBlockRow.processing_run_id == capture.processing_run_id,
                StructureBlockRow.ordinal == 2,
            )
        )
        assert block and block.text == "📊 <b>Revenue</b> & profit"
        start = block.text.index(quote)
        span = SqlAlchemyEvidenceRepository(db).get_or_add_span(
            context,
            EvidenceSpan(
                id=uuid4(),
                workspace_id=context.workspace_id,
                created_at=datetime.now(UTC),
                document_version_id=capture.document_version_id,
                structure_block_id=block.id,
                source_locator_kind=SourceLocatorKind.HTML_BLOCK,
                page_number=None,
                source_start_character=None,
                source_end_character=None,
                start_character=start,
                end_character=start + len(quote),
                exact_text=quote,
                text_sha256=sha256(quote.encode()).hexdigest(),
            ),
        )
    reference = tokens.issue_incognito_reference(context, span.id)
    path = f"/api/v1/incognito/evidence-spans/{reference}"
    original = (
        f"/api/v1/documents/{capture.document_id}/versions/{capture.document_version_id}/original"
    )
    app = create_app(
        integration_api_settings.model_copy(update={"object_storage_root": tmp_path / "objects"})
    )
    app.dependency_overrides[get_workspace_context] = lambda: context
    assert "/api/v1/incognito/evidence-spans/{reference}" not in app.openapi()["paths"]
    app.include_router(create_sec_evidence_router(history))
    with TestClient(app) as client:
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/json"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["cache-control"] == "private, no-store"
        view = SecSourceResult.model_validate(response.json())
        assert view.answer_id is None and view.is_current_version
        citation = view.citation
        assert (
            citation.evidence_span_id == reference
            and citation.viewer_url == f"/sources/{reference}"
        )
        assert citation.locator.kind == "HTML_BLOCK"
        assert (
            view.block.text[citation.start_character : citation.end_character]
            == quote
            == citation.exact_text
        )
        assert view.block.text == "📊 <b>Revenue</b> & profit"
        assert view.before is None and view.gap_before and not view.gap_after
        assert view.after and view.after.text == "Next paragraph"
        assert view.omitted_images == view.withheld_blocks == 1
        monkeypatch.setattr("investment_research.infrastructure.evidence.sec_reading.PAGE_SIZE", 1)
        reading = client.get(path + "/reading")
        assert reading.status_code == 200
        assert reading.json()["blocks"][0]["ordinal"] == 2
        assert reading.json()["page"] == 1 and reading.json()["previous_ordinal"] == 0
        assert "withheld value" not in reading.text and str(span.id) not in reading.text
        for forbidden in (
            str(span.id),
            "withheld value",
            "Revenue & profit",
            "Outside the window",
            "chart.jpg",
            "image-only fact",
            "<html",
            "storage_key",
            "original_url",
        ):
            assert forbidden not in response.text
        assert client.get(original).status_code == 404
        assert client.get(f"/api/v1/evidence-spans/{span.id}").status_code == 404
        unknown = client.get(f"/api/v1/incognito/evidence-spans/{span.id}")
        other = workspace(engine)
        app.dependency_overrides[get_workspace_context] = lambda: other
        foreign = client.get(path)
        assert foreign.status_code == unknown.status_code == 404
        assert foreign.json()["error"]["message"] == unknown.json()["error"]["message"]
        assert foreign.headers["cache-control"] == "private, no-store"
