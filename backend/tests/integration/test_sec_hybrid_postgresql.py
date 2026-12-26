"""Private, provider-free mixed retrieval through the existing research service."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, delete, select, update
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.session import (
    create_session_factory,
    transactional_session,
)
from investment_research.infrastructure.database.unit_of_work import (
    SqlAlchemyResearchRetrievalRepositories,
)
from investment_research.infrastructure.search.sec_lexical import MixedRetrievalProbe
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.documents.persistence import SqlAlchemyDocumentRepository
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import ProviderCostPolicy
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.processing.persistence import (
    ChunkSetRow,
    ChunkSourceRangeRow,
    SqlAlchemyProcessingRepository,
)
from investment_research.modules.research.contracts import ResearchRetrievalInput
from investment_research.modules.research.conversation_history import ConversationTurnOutcome
from investment_research.modules.research.errors import ResearchProviderUnavailableError
from investment_research.modules.research.follow_up import (
    FollowUpInput,
    PriorTurn,
    ResearchScope,
    ScopeField,
    resolve_follow_up,
)
from investment_research.modules.research.luna_reranking import (
    AccountedLunaReranker,
    PointwiseGrades,
)
from investment_research.modules.research.persistence import SqlAlchemyResearchRepository
from investment_research.modules.research.ports import (
    ResearchRetrievalUnitOfWork,
    ResearchRetrievalUnitOfWorkFactory,
)
from investment_research.modules.search.contracts import DenseRetrievalHit
from investment_research.modules.search.domain import RetrievalOrigin
from investment_research.modules.search.persistence import (
    RetrievalRunRow,
    SqlAlchemyRetrievalRepository,
)
from investment_research.modules.sec.sources import SecSourceUnavailableError
from tests.integration.test_m1_dual_retrieval_api_postgresql import make_searchable_source
from tests.integration.test_rrf_retrieval_postgresql import RecordingReranker, make_service
from tests.integration.test_sec_indexing_postgresql import index_synthetic_html


def _legacy(engine: Engine, context: WorkspaceContext, *, pasted: bool) -> tuple[UUID, UUID]:
    """Place an existing M1 fixture in the same workspace as the captured HTML."""
    source = make_searchable_source(
        label="Legacy",
        primary_text="Revenue from operations." if pasted else "Revenue increased.",
        pasted_text=pasted,
    )
    scope = {"workspace_id": context.workspace_id}
    storage_key = f"workspaces/{context.workspace_id}/originals/{source.original.id}"
    with Session(engine) as db, db.begin():
        SqlAlchemyDocumentRepository(db).add_capture(
            context,
            source.document.model_copy(update=scope),
            source.version.model_copy(update=scope),
            source.original.model_copy(
                update={**scope, "storage_key": storage_key + (".txt" if pasted else ".pdf")}
            ),
        )
        db.flush()
        processing = SqlAlchemyProcessingRepository(db)
        processing.add_run(context, source.processing_run.model_copy(update=scope))
        db.flush()
        processing.add_lexical_output(
            context,
            tuple(b.model_copy(update=scope) for b in source.blocks),
            source.chunk_set.model_copy(update=scope),
            tuple(c.model_copy(update=scope) for c in source.chunks),
        )
    return source.document.id, source.chunks[0].id


def mixed_repositories(engine: Engine) -> ResearchRetrievalUnitOfWorkFactory:
    """Install both private readers only for the lifetime of a test transaction."""
    sessions = create_session_factory(engine)

    @contextmanager
    def repositories() -> Iterator[ResearchRetrievalUnitOfWork]:
        with transactional_session(sessions) as db:
            probe = MixedRetrievalProbe(db)
            yield SqlAlchemyResearchRetrievalRepositories(
                research=SqlAlchemyResearchRepository(db),
                lexical_search=probe,
                dense_qualifier=probe,
                retrieval=SqlAlchemyRetrievalRepository(db),
            )

    return repositories


@pytest.mark.parametrize("case", ["mixed", "changed", "missing", "pointwise"])
def test_sec_hybrid_retrieval(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    engine = integration_database_engine
    indexed = index_synthetic_html(engine, tmp_path, monkeypatch)
    assert indexed
    context, (prose, cell) = indexed
    pdf_doc, pdf = _legacy(engine, context, pasted=False)
    _, note = _legacy(engine, context, pasted=True)
    sessions = create_session_factory(engine)

    repositories = mixed_repositories(engine)

    def change_during_rerank() -> None:
        if case == "changed":
            with sessions.begin() as db:
                db.execute(
                    update(ChunkSetRow)
                    .where(ChunkSetRow.id == prose.chunk_set_id)
                    .values(is_active=False)
                )

    reranker = RecordingReranker(change_during_rerank)
    hits = tuple(
        DenseRetrievalHit(chunk_id=key, raw_score=score)
        for key, score in (
            (uuid4(), 0.99),
            (cell.id, 0.8),
            (prose.id, 0.7),
            (pdf, 0.5),
            (note, -0.1),
        )
    )
    query = ResearchRetrievalInput(question="revenue", lexical_strategy="weighted_or")
    if case == "pointwise":
        seen: list[str] = []

        def grade(payload: str, count: int) -> PointwiseGrades:
            data = json.loads(payload)
            assert data["question"] == query.question
            passages = data["passages"]
            assert len(passages) == count
            seen.extend(item["text"] for item in passages)
            return PointwiseGrades(
                tuple(3 if item["text"] == prose.text else 0 for item in passages),
                ProviderUsage(input_units=10, output_units=1),
            )

        pointwise = make_service(
            engine,
            hits,
            repositories=repositories,
            luna_factory=lambda executor: AccountedLunaReranker(
                Mock(side_effect=AssertionError("unexpected listwise call")),
                executor,
                "gpt-6-luna",
                ProviderCostPolicy(1, 1),
                grade,
            ),
        )
        ranked = pointwise.retrieve(
            context,
            ResearchRetrievalInput(
                question=query.question,
                lexical_strategy="weighted_or",
                rerank_with_luna=True,
                luna_strategy="pointwise",
            ),
        )
        assert seen.count(prose.text) == seen.count("12%") == 1
        assert {"Revenue increased.", "Revenue from operations."} <= set(seen)
        assert (
            ranked.retrieval_run.selector_config_version == "m1-5-rrf-page-luna-pointwise-min1-v2"
        )
        assert [source.chunk_id for source in ranked.sources] == [prose.id]
        return

    service = make_service(
        engine, hits, reranker=reranker, quota_limit=10, repositories=repositories
    )
    if case == "missing":
        # A dense-only hit loses its range before it can leave PostgreSQL.
        with sessions.begin() as db:
            db.execute(delete(ChunkSourceRangeRow).where(ChunkSourceRangeRow.chunk_id == cell.id))
        with pytest.raises(SecSourceUnavailableError):
            service.retrieve(context, query)
        assert not reranker.requests
        return
    if case == "changed":
        with pytest.raises(ResearchProviderUnavailableError):
            service.retrieve(context, query)
        assert len(reranker.requests) == 1
        with Session(engine) as db:
            assert (
                db.scalar(
                    select(RetrievalRunRow).where(
                        RetrievalRunRow.workspace_id == context.workspace_id
                    )
                )
                is None
            )
        return

    result = service.retrieve(context, query)
    (request,) = reranker.requests
    sent = {item.retrieval_candidate_id: item.text for item in request.candidates}
    assert len(request.candidates) == len(sent) == 4
    assert sent == {
        prose.id: prose.text,
        cell.id: "12%",
        pdf: "Revenue increased.",
        note: "Revenue from operations.",
    }
    assert [s.chunk_id for s in result.sources] == list(reversed(sent))
    assert {s.source_locator_kind for s in result.sources} == {
        SourceLocatorKind.HTML_BLOCK,
        SourceLocatorKind.PDF_PAGE,
        SourceLocatorKind.TEXT_PASSAGE,
    }
    assert {c.chunk_id for c in result.candidates if c.origin == RetrievalOrigin.LEXICAL} == {
        pdf,
        note,
        prose.id,
    }
    dense = sorted(
        (c for c in result.candidates if c.origin == RetrievalOrigin.DENSE), key=lambda c: c.rank
    )
    assert [c.chunk_id for c in dense] == [cell.id, prose.id, pdf, note]
    assert dense[-1].raw_score == -0.1
    assert all(c.reranker_score is not None for c in result.candidates)

    # Inherit the SEC scope, then explicitly replace it. The provider keeps returning old IDs.
    html_doc = next(s.document_id for s in result.sources if s.chunk_id == prose.id)
    prior = PriorTurn(
        uuid4(),
        0,
        ConversationTurnOutcome.ANSWERED,
        "What was revenue growth in 2026?",
        scope=ResearchScope(document_ids=(html_doc,), focus_document_ids=(html_doc,)),
    )
    for switch in (False, True):
        resolved = resolve_follow_up(
            FollowUpInput(
                "And in 2027?",
                prior_turns=(prior,),
                scope=ResearchScope(document_ids=(pdf_doc,)) if switch else ResearchScope(),
                supplied=frozenset({ScopeField.DOCUMENTS}) if switch else frozenset(),
            )
        )
        assert resolved.scope and resolved.search_question == "What was revenue growth in 2027?"
        assert resolved.scope.focus_document_ids == (() if switch else (html_doc,))
        answer = service.retrieve(
            context,
            ResearchRetrievalInput(
                question=resolved.search_question,
                document_ids=resolved.scope.document_ids,
                focus_document_ids=resolved.scope.focus_document_ids,
            ),
        )
        assert {s.chunk_id for s in answer.sources} == ({pdf} if switch else {prose.id, cell.id})
        assert all(
            c.chunk_id in ({pdf} if switch else {prose.id, cell.id}) for c in answer.candidates
        )
        if not switch:
            assert {s.document_version_id for s in answer.sources} == {prose.document_version_id}
