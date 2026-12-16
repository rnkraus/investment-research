"""Focus eligibility precedes ranking and provider work in both retrieval paths."""

from uuid import UUID

import pytest
from pydantic import ValidationError

from investment_research.modules.research.contracts import ResearchRetrievalInput
from investment_research.modules.research.errors import ResearchSourceIneligibleError
from investment_research.modules.search.domain import FocusVersion, RetrievalFilters
from tests.unit import test_dual_lane_research_retrieval as hybrid
from tests.unit import test_research_retrieval as lexical

IDS = tuple(UUID(int=i) for i in range(1, 5))


@pytest.mark.parametrize("ids", [IDS, IDS[:1] * 2, ["invalid"], None])
def test_invalid_focus(ids: object) -> None:
    with pytest.raises(ValidationError):
        ResearchRetrievalInput.model_validate({"question": "Revenue?", "focus_document_ids": ids})


def test_focus_cannot_widen_exclusive_scope() -> None:
    with pytest.raises(ValidationError, match="within"):
        ResearchRetrievalInput(
            question="Revenue?", document_ids=IDS[:1], focus_document_ids=IDS[:2]
        )


@pytest.mark.parametrize("count", range(4))
def test_focus_snapshot_without_matching_passages(count: int) -> None:
    uow = lexical.RecordingUnitOfWork()
    ids = IDS[:count]
    pins = tuple(FocusVersion(document_id=i, document_version_id=UUID(int=i.int + 10)) for i in ids)
    lookup = uow.lexical_search_mock.eligible_focus_versions
    lookup.return_value = pins
    request = ResearchRetrievalInput(question="Revenue?", focus_document_ids=ids[::-1])
    result = lexical.make_service(uow).retrieve(lexical.make_context(), request)
    assert result.sources == ()
    assert request.focus_document_ids == ids
    filters = result.retrieval_run.filters
    assert filters.document_ids == ()
    assert filters.focus_versions == pins
    assert RetrievalFilters.model_validate_json(filters.model_dump_json()) == filters
    if not ids:
        lookup.assert_not_called()
        assert "focus_versions" not in filters.model_dump()
        assert request == ResearchRetrievalInput(question="Revenue?")


def test_partial_focus_is_rejected_before_hybrid_provider_calls() -> None:
    uow = hybrid.RecordingUnitOfWork()
    embedding, dense = hybrid.make_provider_mocks()
    service = hybrid.make_service(uow, embedding_provider=embedding, dense_retriever=dense)
    uow.lexical_search_mock.eligible_focus_versions.return_value = (
        FocusVersion(document_id=IDS[0], document_version_id=IDS[2]),
    )
    with pytest.raises(ResearchSourceIneligibleError, match=r"^focus documents unavailable$"):
        service.retrieve(
            hybrid.make_context(),
            ResearchRetrievalInput(question="Revenue?", focus_document_ids=IDS[:2]),
        )
    embedding.embed.assert_not_called()
    dense.retrieve.assert_not_called()
    uow.research_mock.add_request.assert_not_called()


@pytest.mark.parametrize("hybrid_mode", [False, True])
def test_replaced_version_aborts_before_result_commit(hybrid_mode: bool) -> None:
    if hybrid_mode:
        dual = hybrid.RecordingUnitOfWork()
        embedding, dense = hybrid.make_provider_mocks()
        service = hybrid.make_service(dual, embedding_provider=embedding, dense_retriever=dense)
        lookup = dual.lexical_search_mock.eligible_focus_versions
        repository = dual.retrieval_mock
    else:
        single = lexical.RecordingUnitOfWork()
        service = lexical.make_service(single)
        lookup = single.lexical_search_mock.eligible_focus_versions
        repository = single.retrieval_mock
    lookup.side_effect = [
        (FocusVersion(document_id=IDS[0], document_version_id=version),) for version in IDS[1:3]
    ]
    with pytest.raises(ResearchSourceIneligibleError):
        service.retrieve(
            lexical.make_context(),
            ResearchRetrievalInput(question="Revenue?", focus_document_ids=IDS[:1]),
        )
    repository.add_result.assert_not_called()
