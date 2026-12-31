"""Check which rows from images reach an answer and what they may displace."""

from uuid import UUID

import pytest

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.search.contracts import (
    LexicalSearchHit,
    SelectedRetrievalCandidate,
)
from investment_research.modules.search.domain import RetrievalOrigin
from investment_research.modules.search.image_evidence import (
    IMAGE_EVIDENCE_LIMIT,
    IMAGE_EVIDENCE_SEARCH_LIMIT,
    ImageRowWords,
    add_image_evidence,
    rank_image_rows,
)
from investment_research.modules.search.page_context import STRUCTURED_CONTEXT_LIMIT
from tests.unit.test_table_headings import candidate

ROW = "Services margin | March 2026: 75.4%"
STRUCTURED = RetrievalOrigin.STRUCTURED


def words(rows: str, page: str = "") -> ImageRowWords:
    return ImageRowWords(frozenset(rows.split()), frozenset(f"{rows} {page}".split()))


def hit(number: int, text: str = ROW) -> LexicalSearchHit:
    return LexicalSearchHit(
        chunk_id=UUID(int=number),
        document_id=UUID(int=100),
        document_version_id=UUID(int=200),
        structure_block_id=UUID(int=300 + number),
        source_locator_kind=SourceLocatorKind.PDF_IMAGE_REGION,
        page_number=14,
        text=text,
        raw_score=1.0,
    )


def add(
    selected: tuple[SelectedRetrievalCandidate, ...],
    *hits: LexicalSearchHit,
    chunk_limit: int = 4,
    character_limit: int = 10_000,
    may_replace: bool = True,
    keep: frozenset[UUID] = frozenset(),
) -> list[int]:
    result = add_image_evidence(
        selected,
        hits,
        chunk_limit=chunk_limit,
        character_limit=character_limit,
        may_replace=may_replace,
        keep=keep,
    )
    assert [item.selection_rank for item in result] == list(range(1, len(result) + 1))
    return [item.chunk_id.int for item in result]


def test_a_row_needs_its_own_word_and_a_page_with_half_of_the_question() -> None:
    weights = {"services": 2.0, "margin": 1.0, "northstar": 1.0}
    title_only, weak, best, other = (UUID(int=number) for number in range(1, 5))
    ranked = rank_image_rows(
        {
            # The title of the page has every word, but no citable row has one.
            title_only: words("", "services margin northstar"),
            weak: words("margin"),
            other: words("margin", "northstar"),
            best: words("services margin"),
        },
        weights,
    )
    assert ranked == {best: 6.0, other: 3.0}
    assert list(ranked) == [best, other]


def test_ranking_is_bounded_and_stable() -> None:
    found = {UUID(int=number): words("margin") for number in range(20, 0, -1)}
    ranked = list(rank_image_rows(found, {"margin": 1.0}))
    assert ranked == [UUID(int=number) for number in range(1, IMAGE_EVIDENCE_SEARCH_LIMIT + 1)]
    assert rank_image_rows({}, {}) == {}


def test_rows_use_free_space_at_the_end_and_stop_at_their_limit() -> None:
    hits = [hit(number) for number in range(50, 54)]
    result = add((candidate(1), candidate(2)), *hits, chunk_limit=9)
    assert result == [1, 2, *range(50, 50 + IMAGE_EVIDENCE_LIMIT)]
    assert add((candidate(1),)) == [1]
    # Without any text hit, a row may still answer the question.
    assert add((), hit(50)) == [50]


def test_rows_displace_only_the_last_passages_of_the_lower_half() -> None:
    selected = tuple(candidate(number) for number in range(1, 5))
    assert add(selected, hit(50)) == [1, 2, 3, 50]
    assert add(selected, hit(50), hit(51)) == [1, 2, 50, 51]
    assert add(selected, hit(50), may_replace=False) == [1, 2, 3, 4]
    # The first passage always stays.
    assert add((candidate(1),), hit(50), chunk_limit=1) == [1]


def test_rows_displace_passages_that_the_page_search_added() -> None:
    # The page search fills the lower half of a normal selection.
    selected = (
        *(candidate(number) for number in range(1, 5)),
        *(candidate(number, origin=STRUCTURED) for number in range(5, 9)),
    )
    assert add(selected, hit(50), hit(51), chunk_limit=8) == [1, 2, 3, 4, 5, 6, 50, 51]


def test_rows_keep_a_heading_and_its_table() -> None:
    pair = (candidate(1), candidate(2), candidate(3, origin=STRUCTURED), candidate(4))
    kept = frozenset({UUID(int=3), UUID(int=4)})
    assert add(pair, hit(50), keep=kept) == [1, 2, 3, 4]
    assert add((*pair, candidate(5)), hit(50), chunk_limit=5, keep=kept) == [1, 2, 3, 4, 50]


def test_rows_respect_the_limit_for_added_passages() -> None:
    full = tuple(
        candidate(number, origin=STRUCTURED) for number in range(1, STRUCTURED_CONTEXT_LIMIT + 1)
    )
    numbers = list(range(1, STRUCTURED_CONTEXT_LIMIT + 1))
    assert add(full, hit(50), chunk_limit=32) == [*numbers[:-1], 50]
    assert add(full, hit(50), chunk_limit=32, may_replace=False) == numbers


@pytest.mark.parametrize(
    ("size", "expected"), [(30, [1, 2, 3, 50]), (60, [1, 2, 50]), (61, [1, 2, 3, 4])]
)
def test_rows_respect_the_character_limit(size: int, expected: list[int]) -> None:
    selected = tuple(candidate(number, "x" * 30) for number in range(1, 5))
    assert add(selected, hit(50, "y" * size), chunk_limit=5, character_limit=120) == expected
