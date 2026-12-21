"""Run simulated mixed research through the normal answer and citation transactions."""

from collections.abc import Sequence
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import Engine, select, update

from investment_research.answer_composition import M1_EVIDENCE_VALIDATION_PROFILE
from investment_research.infrastructure.acceptance import M1_ACCEPTANCE_GENERATION_PROFILE
from investment_research.infrastructure.database.document_catalog import (
    PostgresDocumentCatalogReader,
)
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.infrastructure.database.unit_of_work import (
    create_answer_validation_unit_of_work_factory,
    create_evidence_read_unit_of_work_factory,
    create_research_retrieval_unit_of_work_factory,
)
from investment_research.infrastructure.evidence.deterministic import (
    DeterministicFixtureStatementSupportEvaluator,
    FixtureStatementSupportRule,
)
from investment_research.infrastructure.evidence.sec_history import SecCitationHistory
from investment_research.infrastructure.evidence.sec_members import MemberCitationProbe
from investment_research.infrastructure.generation.deterministic import (
    DeterministicFixtureAnswerGenerator,
    FixtureAnswerCase,
)
from investment_research.infrastructure.object_storage.local import LocalObjectStorage
from investment_research.infrastructure.search.sec_lexical import MixedArchiveSearchReader
from investment_research.modules.documents.contracts import DocumentListQuery
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.evidence.application import (
    EvidenceSpanUnavailableError,
    ResolveEvidenceSpanService,
)
from investment_research.modules.evidence.contracts import StatementSupportResult
from investment_research.modules.processing.persistence import ChunkSetRow
from investment_research.modules.research.answer_validation import GenerateValidatedAnswerService
from investment_research.modules.research.contracts import ResearchRetrievalInput
from investment_research.modules.research.domain import AnswerState
from investment_research.modules.research.persistence import AnswerRow
from investment_research.modules.search.contracts import DenseRetrievalHit, LexicalSearchQuery
from tests.integration.test_rrf_retrieval_postgresql import make_service
from tests.integration.test_sec_hybrid_postgresql import _legacy
from tests.integration.test_sec_indexing_postgresql import index_synthetic_html


@pytest.mark.parametrize(("private", "stale"), [(False, False), (True, False), (False, True)])
def test_mixed_answer_transaction(
    integration_database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    private: bool,
    stale: bool,
) -> None:
    engine = integration_database_engine
    indexed = index_synthetic_html(engine, tmp_path, monkeypatch)
    assert indexed
    context, (prose, cell) = indexed
    sessions = create_session_factory(engine)
    _, pdf = _legacy(engine, context, pasted=False)
    _, note = _legacy(engine, context, pasted=True)
    service = make_service(
        engine,
        tuple(
            DenseRetrievalHit(chunk_id=key, raw_score=0.8) for key in (prose.id, cell.id, pdf, note)
        ),
        repositories=create_research_retrieval_unit_of_work_factory(
            sessions, include_sec_html=True
        ),
    )
    result = service.retrieve(
        context, ResearchRetrievalInput(question="revenue", incognito=private)
    )
    assert {s.source_locator_kind for s in result.sources} == set(SourceLocatorKind)
    catalog = PostgresDocumentCatalogReader(sessions, include_sec_html=True)
    html_query = DocumentListQuery(media_type="text/html")
    html_page = catalog.list_current_documents(context, html_query)
    assert html_page.items and all(item.media_type == "text/html" for item in html_page.items)
    assert (
        not PostgresDocumentCatalogReader(sessions)
        .list_current_documents(context, html_query)
        .items
    )
    assert any(
        item.media_type == "text/html"
        for item in catalog.list_current_documents(context, DocumentListQuery()).items
    )
    assert all(
        item.media_type != "text/html"
        for item in PostgresDocumentCatalogReader(sessions)
        .list_current_documents(context, DocumentListQuery())
        .items
    )
    archive = MixedArchiveSearchReader(sessions).read(
        context,
        query=LexicalSearchQuery(
            normalized_query="revenue",
            filters=result.retrieval_run.filters,
            lexical_config_version=result.retrieval_run.lexical_config_version,
            candidate_limit=10,
        ),
        request=None,
        metadata_term=html_page.items[0].title,
    )
    assert any(
        hit.document_version_id == html_page.items[0].document_version_id
        and not hit.original_available
        for hit in archive.documents
    )
    assert prose.id in {entry.hit.chunk_id for entry in archive.lexical}

    quote = "📊 Operating margins grew."
    support = DeterministicFixtureStatementSupportEvaluator(
        [FixtureStatementSupportRule(statement=quote, evidence_text=quote)]
    )
    if stale:
        evaluate = support.evaluate

        def invalidate(statement: str, evidence_texts: Sequence[str]) -> StatementSupportResult:
            with sessions.begin() as db:
                db.execute(
                    update(ChunkSetRow)
                    .where(ChunkSetRow.id == prose.chunk_set_id)
                    .values(is_active=False)
                )
            return evaluate(statement, evidence_texts)

        monkeypatch.setattr(support, "evaluate", invalidate)

    generator = GenerateValidatedAnswerService(
        generation_input_builder=MemberCitationProbe(sessions),
        unit_of_work_factory=create_answer_validation_unit_of_work_factory(
            sessions, include_sec_html=True
        ),
        answer_generator=DeterministicFixtureAnswerGenerator(
            answerable_case=FixtureAnswerCase(
                question="revenue", statement=quote, evidence_text=quote
            ),
            insufficient_message="Insufficient evidence.",
        ),
        support_evaluator=support,
        generation_profile=M1_ACCEPTANCE_GENERATION_PROFILE,
        validation_profile=M1_EVIDENCE_VALIDATION_PROFILE,
        insufficient_message="Insufficient evidence.",
    )
    answer = generator.generate(context, result)
    if stale:
        assert answer.answer.state == AnswerState.REJECTED
        assert not answer.evidence_spans
        with sessions() as db:
            assert (
                db.scalar(select(ChunkSetRow.is_active).where(ChunkSetRow.id == prose.chunk_set_id))
                is False
            )
        return
    (span,) = answer.evidence_spans
    assert span.structure_block_id != prose.structure_block_id
    assert span.start_character == 0 and span.exact_text == quote
    tokens = ResolveEvidenceSpanService(create_evidence_read_unit_of_work_factory(sessions))
    history = SecCitationHistory(sessions, LocalObjectStorage(tmp_path / "objects"), tokens)
    with sessions() as db:
        assert (
            db.scalar(select(AnswerRow).where(AnswerRow.id == answer.answer.id)) is None
        ) == private
    if private:
        token = tokens.issue_incognito_reference(context, span.id)
        assert history.incognito(context, token).span == span
        monkeypatch.setattr(
            "investment_research.modules.evidence.application.monotonic", lambda: float("inf")
        )
        with pytest.raises(EvidenceSpanUnavailableError):
            history.incognito(context, token)
    else:
        assert history.saved(context, answer.answer.id, span.id).span == span
        with pytest.raises(EvidenceSpanUnavailableError):
            history.saved(context, uuid4(), span.id)
