"""Cross-chunk context stays separate from scored hits and their original quotes."""

from uuid import uuid4

import pytest

from investment_research.modules.evidence.contracts import BoundCandidate, BoundMember
from investment_research.modules.processing.preview_layout import plan_preview
from investment_research.modules.research.contracts import (
    CanonicalCandidateSource,
    UnvalidatedEvidenceReference,
)
from scripts.shared_chunk_preview import PreviewDocument
from tests.unit.test_chunk_layout import PDF, TEXT, item


def document(
    *texts: str, pages: tuple[int, ...] = (), category: str = "transcript"
) -> PreviewDocument:
    blocks = tuple(item(i, pages[i] if pages else None, t).block for i, t in enumerate(texts))
    locator = PDF if pages else TEXT
    layout = plan_preview(blocks, locator=locator, document_type=category)
    by_id = {b.id: b for b in blocks}
    doc_id = uuid4()
    rows = []
    for chunk in layout.chunks:
        members = tuple(
            BoundMember(i, m.start, by_id[m.block_id]) for i, m in enumerate(chunk.members)
        )
        block = members[0].block
        source = CanonicalCandidateSource(
            retrieval_candidate_id=uuid4(),
            chunk_id=uuid4(),
            document_id=doc_id,
            document_version_id=block.document_version_id,
            structure_block_id=block.id,
            source_locator_kind=locator,
            page_number=block.page_number,
            text=chunk.text,
        )
        rows.append(BoundCandidate(source, members))
    return PreviewDocument(tuple(rows), layout.neighbors)


def test_next_page_question_and_reply_are_bidirectional_but_cited_separately() -> None:
    doc = document("Q: How much capacity?", "A: 500 MW.", pages=(12, 13))
    q, a = doc.candidates
    selected = doc.select((a.source.chunk_id,))
    assert selected.direct == (a,)
    assert selected.context == (q,)
    assert doc.select((q.source.chunk_id,)).context == (a,)
    assert doc.select((a.source.chunk_id, q.source.chunk_id)).context == ()
    quote = a.replay(
        UnvalidatedEvidenceReference(
            retrieval_candidate_id=a.source.retrieval_candidate_id,
            start_character=3,
            end_character=9,
            exact_text="500 MW",
        )
    )
    assert quote.page_number == 13 and quote.structure_block_id == a.members[0].block.id


@pytest.mark.parametrize(
    ("texts", "pages", "category"),
    [
        (("Q: When?", "A: June."), (1, 3), "transcript"),
        (("Q: When?", "A: June."), (1, 2), "earnings_brief"),
        (("Q: When?", "Operator: Next.", "A: June."), (1, 2, 2), "transcript"),
        (("Q: When?", "Guidance", "A: June."), (1, 2, 2), "transcript"),
        (("Q: When?", "A: June.\nQ: Why?"), (1, 2), "transcript"),
        (("Prior", "Guidance"), (), "earnings_brief"),
        (("Prior", "Sales  10  12"), (1, 1), "earnings_brief"),
    ],
)
def test_no_expansion_past_barriers(
    texts: tuple[str, ...], pages: tuple[int, ...], category: str
) -> None:
    doc = document(*texts, pages=pages, category=category)
    assert not doc.select((doc.candidates[0].source.chunk_id,)).context


def test_long_text_neighbors_are_one_hop_and_respect_rank_and_count() -> None:
    doc = document(*("x" * 1500 for _ in range(10)))
    ids = tuple(c.source.chunk_id for c in doc.candidates)
    assert doc.select((ids[0],)).context == (doc.candidates[1],)
    assert len(doc.select((ids[2], ids[6])).context) == 2
    assert not doc.select(ids[:8]).context
    assert doc.select(ids[1:8]).context == (doc.candidates[0],)
    assert not doc.select(()).context
    for invalid in (ids[:9], (ids[0], ids[0]), (uuid4(),)):
        with pytest.raises(ValueError):
            doc.select(invalid)


def test_character_budget_and_size_split_question() -> None:
    doc = document("Q: Where?", "A: " + "x" * 2100)
    assert doc.select((doc.candidates[1].source.chunk_id,)).context == (doc.candidates[0],)
    doc = document(*("x" * 4000 for _ in range(8)))
    ids = tuple(c.source.chunk_id for c in doc.candidates)
    assert not doc.select(ids[1:7]).context
    with pytest.raises(ValueError, match="budget"):
        doc.select(ids[:7])


def test_named_turns_across_pages_exclude_operator() -> None:
    doc = document(
        "Operator: I will turn the call over to María Díaz.",
        "María Díaz: Thank you.",
        "Operator: Our next question comes from Riley Stone.",
        "Riley Stone: When?",
        "María Díaz: June.",
        pages=(11, 11, 12, 12, 13),
    )
    question, answer = doc.candidates[-2:]
    assert doc.select((answer.source.chunk_id,)).context == (question,)
    assert question.source.text == "Riley Stone: When?"
