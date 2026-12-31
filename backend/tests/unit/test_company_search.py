"""Company search adds candidates without losing or widening the archive search."""

from datetime import UTC, datetime
from uuid import UUID

import pytest
from pydantic import ValidationError

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.research.company_search import (
    allows_company_search,
    company_queries,
    merge_company_hits,
    short_name_keys,
)
from investment_research.modules.search.contracts import (
    COMPANY_LANE_CANDIDATE_LIMIT,
    M1_LANE_CANDIDATE_LIMIT,
    LexicalSearchHit,
    LexicalSearchQuery,
    company_search_selector_version,
    lane_limit,
)
from investment_research.modules.search.domain import FocusVersion, RetrievalFilters
from investment_research.settings import load_api_settings

COMPANY = UUID(int=900)
CUTOFF = datetime(2031, 5, 1, tzinfo=UTC)


def hit(number: int, score: float = 1.0) -> LexicalSearchHit:
    return LexicalSearchHit(
        chunk_id=UUID(int=number),
        document_id=UUID(int=1),
        document_version_id=UUID(int=2),
        structure_block_id=UUID(int=3),
        source_locator_kind=SourceLocatorKind.PDF_PAGE,
        page_number=1,
        text=f"Passage {number}",
        raw_score=score,
    )


def numbers(hits: tuple[LexicalSearchHit, ...]) -> list[int]:
    return [each.chunk_id.int for each in hits]


def test_each_search_gives_its_best_hit_in_turn() -> None:
    archive = (hit(10), hit(11), hit(12))
    merged = merge_company_hits(archive, [(hit(20), hit(21)), (hit(30),)], 40)
    assert numbers(merged) == [10, 20, 30, 11, 21, 12]


def test_archive_hits_survive_a_full_company_budget() -> None:
    archive = tuple(hit(number) for number in range(10, 30))
    company = tuple(hit(number) for number in range(100, 140))
    merged = merge_company_hits(archive, [company, tuple(hit(n) for n in range(200, 240))], 5)
    assert len(merged) == 25
    assert {each.chunk_id for each in archive} <= {each.chunk_id for each in merged}
    # Both companies share the budget instead of the first one taking all of it.
    assert [n for n in numbers(merged) if n >= 100] == [100, 200, 101, 201, 102]


def test_a_shared_hit_moves_up_keeps_its_archive_score_and_costs_no_budget() -> None:
    merged = merge_company_hits((hit(10), hit(11, 0.5)), [(hit(11, 9.0), hit(20))], 1)
    assert numbers(merged) == [10, 11, 20]
    assert merged[1].raw_score == 0.5


def test_no_company_hits_leave_the_archive_order() -> None:
    archive = (hit(10), hit(11))
    assert merge_company_hits(archive, [], 0) == archive


@pytest.mark.parametrize(
    ("question", "found", "absent"),
    [
        ("Why did Halden raise prices?", "halden", "raise"),
        ("How did Northern Copper Works do?", "northern copper works", "do"),
        ("What does Orvo say?", "orvo", "say"),
        ("Did AB grow?", "did ab grow", "ab"),
        ("how did halden do?", None, "halden"),
    ],
)
def test_short_names_need_a_capital_letter(question: str, found: str | None, absent: str) -> None:
    keys = short_name_keys(question)
    assert found is None or found in keys
    assert absent not in keys


def test_company_query_keeps_every_other_filter() -> None:
    filters = RetrievalFilters(document_ids=(UUID(int=5),), available_at_cutoff=CUTOFF)
    query = LexicalSearchQuery(
        normalized_query="margin",
        filters=filters,
        lexical_config_version="lexical-v1",
        candidate_limit=20,
        report_question="Margin?",
    )
    (scoped,) = company_queries(query, (COMPANY,), 40)
    assert scoped.filters == filters.model_copy(update={"company_id": COMPANY})
    assert scoped.candidate_limit == 40
    assert scoped.report_question is None
    assert query.filters.company_id is None


@pytest.mark.parametrize(
    ("filters", "allowed"),
    [
        (RetrievalFilters(), True),
        (RetrievalFilters(document_ids=(UUID(int=5),), available_at_cutoff=CUTOFF), True),
        (RetrievalFilters(company_id=COMPANY), False),
        (RetrievalFilters(company_ids=(COMPANY,)), False),
        # A company would widen this filter, because either one may match.
        (RetrievalFilters(source_authors=("Ada Example",)), False),
        (
            RetrievalFilters(
                focus_versions=(
                    FocusVersion(document_id=UUID(int=5), document_version_id=UUID(int=6)),
                )
            ),
            False,
        ),
    ],
)
def test_the_users_own_scope_takes_precedence(filters: RetrievalFilters, allowed: bool) -> None:
    assert allows_company_search(filters) is allowed


def test_only_a_company_search_run_may_hold_longer_lanes() -> None:
    assert lane_limit("selector-v1") == M1_LANE_CANDIDATE_LIMIT
    assert lane_limit(company_search_selector_version("selector-v1")) == (
        COMPANY_LANE_CANDIDATE_LIMIT
    )


def test_the_setting_is_off_until_the_owner_turns_it_on(monkeypatch: pytest.MonkeyPatch) -> None:
    name = "INVESTMENT_RESEARCH_COMPANY_SEARCH"
    monkeypatch.delenv(name, raising=False)
    assert not load_api_settings(env_file=None).company_search
    monkeypatch.setenv(name, "true")
    assert load_api_settings(env_file=None).company_search
    monkeypatch.setenv(name, "maybe")
    with pytest.raises(ValidationError):
        load_api_settings(env_file=None)
