"""Ranking and excerpts of the search in PDF images. PostgreSQL tests cover the statements."""

from uuid import uuid4

import pytest

from investment_research.modules.identity.application import FixedLocalIdentityContextProvider
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.search.domain import RetrievalFilters
from investment_research.modules.search.image_text import (
    IMAGE_TEXT_EXCERPT_LIMIT,
    IMAGE_TEXT_HIT_LIMIT,
    ImageTextHit,
    SearchImageTextService,
    make_excerpt,
    rank_pages,
)
from investment_research.modules.search.page_context import term_weights


def words(text: str) -> frozenset[str]:
    return frozenset(text.split())


def ranked(pages: dict[tuple[int], frozenset[str]], limit: int = 10) -> tuple[tuple[int], ...]:
    question = words("operating margin 2026 unknown")
    return rank_pages(pages, term_weights(question, pages.values()), limit)


def test_rare_words_decide_and_weak_matches_are_left_out() -> None:
    pages = {
        (1,): words("2026"),
        (2,): words("operating margin"),
        (3,): words("operating margin 2026"),
        (4,): words("2026"),
        (5,): frozenset[str](),
    }
    # A word that no image holds does not count against the others.
    assert ranked(pages) == ((3,), (2,))
    assert ranked(pages, limit=1) == ((3,),)


def test_equal_pages_keep_a_stable_order() -> None:
    pages = {(number,): words("margin") for number in (3, 1, 2)}
    assert ranked(pages) == ((1,), (2,), (3,))


def test_nothing_is_found_without_a_match() -> None:
    assert ranked({}) == ranked({(1,): frozenset()}) == ()


def test_excerpt_shows_whole_matching_lines_in_reading_order() -> None:
    lines = [
        ("Three Months Ended 2026", words("three month end 2026")),
        ("Revenue 1,200 [?]", words("revenu 1 200")),
        ("Operating margin 21.4%", words("oper margin 21.4")),
    ]
    weights = {"oper": 2.0, "margin": 2.0, "2026": 0.5}
    assert make_excerpt(lines, weights) == "Three Months Ended 2026\nOperating margin 21.4%"


def test_excerpt_never_cuts_a_number() -> None:
    # Twelve lines match, but the excerpt has room for a few of them only.
    long = "margin " + "1,234,567 " * 35
    lines = [(long.strip(), words("margin"))] * 12
    excerpt = make_excerpt(lines, {"margin": 1.0})
    assert excerpt.splitlines() == [long.strip()] * 2

    single = ("margin " + "1,234,567 " * 200).strip()
    excerpt = make_excerpt([(single, words("margin"))], {"margin": 1.0})
    assert len(excerpt) <= IMAGE_TEXT_EXCERPT_LIMIT
    assert excerpt.endswith("1,234,567 …")


def test_service_normalizes_the_question_and_limits_the_result() -> None:
    context = FixedLocalIdentityContextProvider().resolve()
    filters = RetrievalFilters(document_ids=(uuid4(),))
    calls = []

    class Reader:
        def search(
            self,
            context: WorkspaceContext,
            *,
            normalized_query: str,
            filters: RetrievalFilters,
            limit: int,
        ) -> tuple[ImageTextHit, ...]:
            calls.append((context, normalized_query, filters, limit))
            return ()

    service = SearchImageTextService(Reader())
    assert service.search(context, query="  Operating   MARGIN ", filters=filters) == ()
    assert calls == [(context, "operating margin", filters, IMAGE_TEXT_HIT_LIMIT)]
    with pytest.raises(ValueError):
        service.search(context, query=" ", filters=filters)


def test_hit_has_no_handle_that_an_answer_could_use() -> None:
    assert not {"chunk_id", "structure_block_id", "evidence_span_id"} & set(
        ImageTextHit.model_fields
    )
