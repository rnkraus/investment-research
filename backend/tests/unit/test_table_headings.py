"""Check which earlier passages complete a selection and what they may displace."""

from uuid import UUID

import pytest

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.search.contracts import (
    LexicalSearchHit,
    SelectedRetrievalCandidate,
    report_selector_version,
    selector_variants,
    table_heading_selector_version,
)
from investment_research.modules.search.domain import RetrievalOrigin
from investment_research.modules.search.fusion_contracts import (
    COMPANY_PAGE_RRF_SELECTOR_VERSION,
    COMPANY_PAGE_RRF_SELECTOR_VERSIONS,
    CURRENT_LUNA_SELECTORS,
    LUNA_SELECTOR_VERSIONS,
)
from investment_research.modules.search.page_context import (
    PAGE_SELECTOR_VERSION,
    PAGE_SELECTOR_VERSIONS,
    STRUCTURED_CONTEXT_LIMIT,
)
from investment_research.modules.search.table_headings import (
    TABLE_HEADING_LIMIT,
    EarlierPdfChunk,
    add_table_headings,
    added_headings,
)

HEADING = "Three Months Ended June 30,\n2031 2030\nGross sales 910 820"
ROWS = "Net other items (12) 35"
PROSE = "Orders grew."


def candidate(
    index: int,
    text: str = PROSE,
    *,
    page: int = 5,
    origin: RetrievalOrigin = RetrievalOrigin.LEXICAL,
) -> SelectedRetrievalCandidate:
    return SelectedRetrievalCandidate(
        chunk_id=UUID(int=index),
        document_id=UUID(int=100),
        document_version_id=UUID(int=200),
        structure_block_id=UUID(int=300 + index),
        source_locator_kind=SourceLocatorKind.PDF_PAGE,
        page_number=page,
        text=text,
        raw_score=1.0,
        origin=origin,
        rank=min(index, 32),
        selection_rank=min(index, 32),
    )


def earlier(
    row: SelectedRetrievalCandidate, distance: int = 1, *, index: int, text: str = HEADING
) -> EarlierPdfChunk:
    hit = candidate(index, text, page=(row.page_number or 1) - 1)
    return EarlierPdfChunk(
        anchor_id=row.chunk_id,
        distance=distance,
        hit=LexicalSearchHit(**hit.model_dump(exclude={"origin", "rank", "selection_rank"})),
    )


def complete(
    selected: tuple[SelectedRetrievalCandidate, ...],
    chunks: tuple[EarlierPdfChunk, ...],
    *,
    chunk_limit: int = 8,
    character_limit: int = 24_000,
    may_replace: bool = True,
) -> tuple[SelectedRetrievalCandidate, ...]:
    return add_table_headings(
        selected,
        chunks,
        chunk_limit=chunk_limit,
        character_limit=character_limit,
        may_replace=may_replace,
    )


def numbers(selected: tuple[SelectedRetrievalCandidate, ...]) -> list[int]:
    assert [item.selection_rank for item in selected] == list(range(1, len(selected) + 1))
    return [item.chunk_id.int for item in selected]


def test_a_heading_stands_before_its_row_and_displaces_the_last_chunk() -> None:
    row = candidate(2, ROWS)
    selected = (candidate(1), row, *(candidate(index) for index in range(3, 9)))

    result = complete(selected, (earlier(row, index=50),))

    assert numbers(result) == [1, 50, 2, 3, 4, 5, 6, 7]
    assert result[1].origin is RetrievalOrigin.STRUCTURED
    assert result[1].text == HEADING


def test_a_heading_uses_free_space_before_it_displaces_anything() -> None:
    row = candidate(2, ROWS)

    assert numbers(complete((candidate(1), row), (earlier(row, index=50),))) == [1, 50, 2]


def test_a_heading_that_is_already_selected_is_not_added_or_moved() -> None:
    row = candidate(1, ROWS)
    selected = (row, candidate(2), candidate(3, HEADING, page=4))

    assert complete(selected, (earlier(row, index=3),)) == selected


def test_a_heading_never_displaces_a_better_chunk() -> None:
    row = candidate(8, ROWS)
    selected = (*(candidate(index) for index in range(1, 8)), row)

    assert complete(selected, (earlier(row, index=50),)) == selected


def test_reserved_focus_slots_are_never_displaced() -> None:
    row = candidate(1, ROWS)
    selected = (row, candidate(2))
    chunks = (earlier(row, index=50),)

    assert complete(selected, chunks, chunk_limit=2, may_replace=False) == selected
    assert numbers(complete(selected, chunks, chunk_limit=3, may_replace=False)) == [50, 1, 2]


def test_at_most_two_headings_are_added_and_pairs_stay_complete() -> None:
    rows = tuple(candidate(index, ROWS) for index in range(1, 5))
    chunks = tuple(earlier(row, index=50 + row.chunk_id.int) for row in rows)

    assert TABLE_HEADING_LIMIT == 2
    assert numbers(complete(rows, chunks)) == [51, 1, 52, 2, 3, 4]
    # The second heading would only fit without the row it belongs to or without the first pair.
    assert numbers(complete(rows[:2], chunks[:2], chunk_limit=3)) == [51, 1, 2]
    # A displaced row gets no heading any more.
    assert numbers(complete(rows[:2], chunks[:2], chunk_limit=2)) == [51, 1]


def test_two_rows_share_one_heading() -> None:
    rows = (candidate(1, ROWS), candidate(2, ROWS))
    chunks = tuple(earlier(row, index=50) for row in rows)

    assert numbers(complete(rows, chunks)) == [50, 1, 2]


def test_the_character_limit_can_displace_several_chunks_or_refuse_the_heading() -> None:
    row = candidate(1, ROWS)
    selected = (row, candidate(2), candidate(3))
    chunks = (earlier(row, index=50),)
    pair = len(HEADING) + len(ROWS)

    assert numbers(complete(selected, chunks, character_limit=pair)) == [50, 1]
    assert complete(selected, chunks, character_limit=pair - 1) == selected


def test_the_limit_for_added_passages_also_covers_headings() -> None:
    row = candidate(1, ROWS)
    added = tuple(
        candidate(index, origin=RetrievalOrigin.STRUCTURED)
        for index in range(2, STRUCTURED_CONTEXT_LIMIT + 2)
    )

    selected = (row, *added)
    assert complete(selected, (earlier(row, index=50),), chunk_limit=16) == selected


@pytest.mark.parametrize("change", ["gap", "version", "locator", "row", "no-heading", "text-row"])
def test_an_uncertain_heading_is_not_added(change: str) -> None:
    row = candidate(1, ROWS)
    chunk = earlier(row, index=50)
    if change == "gap":
        chunk = earlier(row, 2, index=50)
    elif change == "version":
        hit = chunk.hit.model_copy(update={"document_version_id": UUID(int=201)})
        chunk = EarlierPdfChunk(row.chunk_id, 1, hit)
    elif change == "locator":
        hit = chunk.hit.model_copy(
            update={"source_locator_kind": SourceLocatorKind.TEXT_PASSAGE, "page_number": None}
        )
        chunk = EarlierPdfChunk(row.chunk_id, 1, hit)
    elif change == "row":
        chunk = EarlierPdfChunk(UUID(int=99), 1, chunk.hit)
    elif change == "no-heading":
        chunk = earlier(row, index=50, text=PROSE)
    else:
        row = row.model_copy(
            update={"source_locator_kind": SourceLocatorKind.TEXT_PASSAGE, "page_number": None}
        )

    assert complete((row,), (chunk,)) == (row,)


def test_chunks_are_ordered_by_distance_before_the_rule_reads_them() -> None:
    row = candidate(1, ROWS)
    near = earlier(row, 1, index=51, text=HEADING.replace("June", "September"))
    far = earlier(row, 2, index=52)

    assert numbers(complete((row,), (near, far))) == [51, 1]
    assert numbers(complete((row,), (far, near))) == [51, 1]


def test_every_current_selector_accepts_the_table_heading_step() -> None:
    base = "selector-v1"
    steps = {
        base,
        "selector-v1:pdf-report-v1",
        "selector-v1:pdf-table-heading-v1",
        "selector-v1:pdf-table-heading-v1:pdf-report-v1",
        "selector-v1:pdf-image-evidence-v1",
        "selector-v1:pdf-image-evidence-v1:pdf-report-v1",
        "selector-v1:pdf-table-heading-v1:pdf-image-evidence-v1",
        "selector-v1:pdf-table-heading-v1:pdf-image-evidence-v1:pdf-report-v1",
    }
    assert selector_variants(base) == steps | {f"{step}:company-search-v1" for step in steps}
    for current, known in (
        (COMPANY_PAGE_RRF_SELECTOR_VERSION, COMPANY_PAGE_RRF_SELECTOR_VERSIONS),
        (PAGE_SELECTOR_VERSION, PAGE_SELECTOR_VERSIONS),
        *((version, LUNA_SELECTOR_VERSIONS) for version in CURRENT_LUNA_SELECTORS),
    ):
        assert table_heading_selector_version(current) in known
        assert report_selector_version(table_heading_selector_version(current)) in known


def test_every_selector_fits_the_column_of_the_retrieval_run() -> None:
    known = COMPANY_PAGE_RRF_SELECTOR_VERSIONS | PAGE_SELECTOR_VERSIONS | LUNA_SELECTOR_VERSIONS
    assert max(map(len, known)) <= 128


def test_an_added_heading_is_named_with_its_table() -> None:
    row = candidate(2, ROWS)
    before = (candidate(1), row, candidate(3))
    after = complete(before, (earlier(row, index=50),))
    assert [item.chunk_id.int for item in after] == [1, 50, 2, 3]
    assert added_headings(before, after) == {UUID(int=50), UUID(int=2)}
    assert added_headings(before, before) == frozenset()
