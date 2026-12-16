"""Offline checks for independent archive and focus retrieval under one request."""

from unittest.mock import Mock, create_autospec
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from investment_research.modules.research.contracts import ResearchRetrievalInput
from investment_research.modules.research.errors import (
    ResearchProviderUnavailableError,
    ResearchSourceIneligibleError,
)
from investment_research.modules.research.query_planning import AccountedQueryPlanner
from investment_research.modules.search.domain import FocusVersion
from investment_research.modules.search.fusion_contracts import RrfSelectionProfile
from investment_research.modules.search.persistence import (
    RetrievalRunRow,
    SqlAlchemyRetrievalRepository,
)
from investment_research.modules.search.ports import SearchProviderContractError
from tests.unit import test_dual_lane_research_retrieval as hybrid
from tests.unit import test_research_retrieval as lexical

PIN = FocusVersion(document_id=hybrid.DOCUMENT_ID, document_version_id=hybrid.VERSION_ID)
QUESTION = "What was revenue, and why did it grow?"
FOCUS = (PIN.document_id,)
EXTERNAL_ID = UUID(int=801)
EXTERNAL_VERSION = UUID(int=802)
IDS = tuple(UUID(int=i) for i in range(1000, 1010))


def test_hybrid_reuses_plan_and_vector_and_roundtrips_both_rankings() -> None:
    uow = hybrid.RecordingUnitOfWork()
    uow.lexical_search_mock.eligible_focus_versions.return_value = (PIN,)
    shared = hybrid.make_qualified_dense_hit(
        chunk_id=hybrid.FIRST_CHUNK_ID, page_number=1, text="Revenue", raw_score=0.95
    )
    other = shared.model_copy(
        update={
            "chunk_id": hybrid.SECOND_CHUNK_ID,
            "document_id": EXTERNAL_ID,
            "document_version_id": EXTERNAL_VERSION,
        }
    )
    uow.dense_qualifier_mock.qualify.side_effect = [(other, shared), (shared,)]
    embedding, dense = hybrid.make_provider_mocks()
    planner = create_autospec(AccountedQueryPlanner, instance=True)
    planner.plan.return_value = ("growth",)
    service = hybrid.make_service(
        uow,
        embedding_provider=embedding,
        dense_retriever=dense,
        identifiers=IDS,
        selection_profile=RrfSelectionProfile(),
        query_planner=planner,
    )
    stages: list[str] = []
    context = hybrid.make_context()
    result = service.retrieve(
        context,
        ResearchRetrievalInput(
            question=QUESTION,
            focus_document_ids=FOCUS,
            decompose_query=True,
            company_id=EXTERNAL_ID,
        ),
        progress=lambda _, stage: stages.append(stage),
    )
    planner.plan.assert_called_once()
    embedding.embed.assert_called_once()
    archive, focus = [call.args[1] for call in dense.retrieve.call_args_list]
    assert archive.query_vector == focus.query_vector
    assert archive.document_version_ids is None
    assert focus.document_version_ids == (PIN.document_version_id,)
    assert focus.filters.company_id == archive.filters.company_id == EXTERNAL_ID
    assert focus.filters.document_ids == FOCUS
    assert archive.filters.document_ids == ()
    assert [call.args[1].filters for call in uow.dense_qualifier_mock.qualify.call_args_list] == [
        archive.filters,
        focus.filters,
    ]
    queries = [call.args[1] for call in uow.lexical_search_mock.search.call_args_list]
    assert [q.filters for q in queries] == [archive.filters] * 2 + [focus.filters] * 2
    assert [q.normalized_query for q in queries[:2]] == [q.normalized_query for q in queries[2:]]
    assert stages == ["EMBEDDING_QUESTION", "SEARCHING_SOURCES", "SELECTING_PASSAGES"]
    assert [c.chunk_id for c in result.candidates] == [shared.chunk_id, other.chunk_id]
    assert [c.rank for c in result.candidates] == [1, 2]
    uow.research_mock.add_request.assert_called_once()
    uow.retrieval_mock.add_result.assert_called_once()
    run = result.retrieval_run
    ranks = run.scope_ranks
    assert ranks is not None
    assert ranks.archive_dense == (other.chunk_id, shared.chunk_id)
    assert ranks.focus_dense == (shared.chunk_id,)
    SqlAlchemyRetrievalRepository(Mock(spec=Session)).add_result(context, run, result.candidates)
    row = RetrievalRunRow.from_domain(run)
    assert row.to_domain() == run
    assert row.to_domain() == run


@pytest.mark.parametrize("identical", [True, False])
def test_lexical_focus_is_bounded_and_skips_identical_scope(identical: bool) -> None:
    hit = lexical.make_hit(chunk_id=lexical.FIRST_CHUNK_ID, raw_score=0.7, page_number=1)
    other = hit.model_copy(
        update={
            "document_id": EXTERNAL_ID,
            "document_version_id": EXTERNAL_VERSION,
            "chunk_id": lexical.SECOND_CHUNK_ID,
        }
    )
    uow = lexical.RecordingUnitOfWork()
    reader = uow.lexical_search_mock
    reader.eligible_focus_versions.return_value = (
        FocusVersion(document_id=hit.document_id, document_version_id=hit.document_version_id),
    )
    reader.search.side_effect = [(hit,)] if identical else [(other,), (hit,)]
    result = lexical.make_service(uow, identifiers=IDS).retrieve(
        lexical.make_context(),
        ResearchRetrievalInput(
            question=QUESTION,
            focus_document_ids=(hit.document_id,),
            document_ids=(hit.document_id,) if identical else (),
        ),
    )
    assert reader.search.call_count == (1 if identical else 2)
    assert result.sources[0].chunk_id == hit.chunk_id
    assert len(result.sources) == (1 if identical else 2)
    uow.dense_qualifier_mock.qualify.assert_not_called()


def test_equal_hybrid_scope_queries_once() -> None:
    uow = hybrid.RecordingUnitOfWork()
    uow.lexical_search_mock.eligible_focus_versions.return_value = (PIN,)
    uow.dense_qualifier_mock.current_document_version_ids.return_value = (PIN.document_version_id,)
    embedding, dense = hybrid.make_provider_mocks()
    hybrid.make_service(uow, embedding_provider=embedding, dense_retriever=dense).retrieve(
        hybrid.make_context(),
        ResearchRetrievalInput(question=QUESTION, focus_document_ids=FOCUS, document_ids=FOCUS),
    )
    dense.retrieve.assert_called_once()
    uow.lexical_search_mock.search.assert_called_once()


def test_failed_focus_lookup_never_commits_archive_only() -> None:
    uow = hybrid.RecordingUnitOfWork()
    uow.lexical_search_mock.eligible_focus_versions.return_value = (PIN,)
    embedding, dense = hybrid.make_provider_mocks()
    dense.retrieve.side_effect = [(), SearchProviderContractError()]
    with pytest.raises(ResearchProviderUnavailableError):
        hybrid.make_service(uow, embedding_provider=embedding, dense_retriever=dense).retrieve(
            hybrid.make_context(),
            ResearchRetrievalInput(question=QUESTION, focus_document_ids=FOCUS),
        )
    embedding.embed.assert_called_once()
    assert dense.retrieve.call_count == 2
    uow.retrieval_mock.add_result.assert_not_called()


def test_outdated_focus_hit_rejected_even_when_archive_is_empty() -> None:
    uow = lexical.RecordingUnitOfWork()
    hit = lexical.make_hit(chunk_id=lexical.FIRST_CHUNK_ID, raw_score=0.7, page_number=1)
    uow.lexical_search_mock.eligible_focus_versions.return_value = (
        FocusVersion(document_id=hit.document_id, document_version_id=EXTERNAL_VERSION),
    )
    uow.lexical_search_mock.search.side_effect = [(), (hit,)]
    with pytest.raises(ResearchSourceIneligibleError):
        lexical.make_service(uow).retrieve(
            lexical.make_context(),
            ResearchRetrievalInput(question=QUESTION, focus_document_ids=(hit.document_id,)),
        )
    uow.retrieval_mock.add_result.assert_not_called()


def test_changed_explicit_scope_stops_before_embedding() -> None:
    uow = hybrid.RecordingUnitOfWork()
    uow.lexical_search_mock.eligible_focus_versions.return_value = (PIN,)
    uow.dense_qualifier_mock.current_document_version_ids.return_value = (EXTERNAL_VERSION,)
    embedding, dense = hybrid.make_provider_mocks()
    service = hybrid.make_service(uow, embedding_provider=embedding, dense_retriever=dense)
    with pytest.raises(ResearchSourceIneligibleError):
        service.retrieve(
            hybrid.make_context(),
            ResearchRetrievalInput(question=QUESTION, focus_document_ids=FOCUS, document_ids=FOCUS),
        )
    embedding.embed.assert_not_called()
    dense.retrieve.assert_not_called()


def test_bounded_pool_keeps_local_ranks_even_when_a_hit_is_displaced() -> None:
    uow = hybrid.RecordingUnitOfWork()
    uow.lexical_search_mock.eligible_focus_versions.return_value = (PIN,)
    focus = hybrid.make_qualified_dense_hit(
        chunk_id=IDS[6], page_number=1, text="Revenue", raw_score=0.9
    )
    other = focus.model_copy(
        update={
            "chunk_id": IDS[7],
            "document_id": EXTERNAL_ID,
            "document_version_id": EXTERNAL_VERSION,
        }
    )
    uow.dense_qualifier_mock.qualify.side_effect = [(other,), (focus,)]
    embedding, dense = hybrid.make_provider_mocks()
    service = hybrid.make_service(
        uow, embedding_provider=embedding, dense_retriever=dense, dense_limit=1, identifiers=IDS
    )
    result = service.retrieve(
        hybrid.make_context(), ResearchRetrievalInput(question=QUESTION, focus_document_ids=FOCUS)
    )
    assert [item.chunk_id for item in result.candidates] == [focus.chunk_id]
    ranks = result.retrieval_run.scope_ranks
    assert ranks is not None
    assert ranks.focus_dense == (focus.chunk_id,)
    assert ranks.archive_dense == (other.chunk_id,)
