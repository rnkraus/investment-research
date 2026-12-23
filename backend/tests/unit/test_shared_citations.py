"""One exact source contract for PDF, pasted text and SEC HTML."""

from dataclasses import replace
from hashlib import sha256
from uuid import uuid4

import pytest

from investment_research.modules.evidence.contracts import BoundCandidate
from investment_research.modules.research.citable_unit_contracts import CitableUnitError
from investment_research.modules.research.member_citations import build_member_catalog
from tests.unit.test_preview_context import document
from tests.unit.test_sec_html_chunking import make
from tests.unit.test_sec_member_citations import candidate

QUOTE = "📈 Revenue rose 12%."


@pytest.fixture(params=["pdf", "text", "html"])
def repeated(request: pytest.FixtureRequest) -> BoundCandidate:
    if request.param == "html":
        return candidate(make(0, QUOTE), make(1, QUOTE))
    return document(QUOTE, QUOTE, pages=(3, 3) if request.param == "pdf" else ()).candidates[0]


def test_second_occurrence_and_stale_handle(repeated: BoundCandidate) -> None:
    block = repeated.members[1].block
    catalog = build_member_catalog(block.workspace_id, uuid4(), uuid4(), (repeated,))
    first, second = catalog.units
    assert first.id != second.id
    (quote,) = catalog.resolve((second.id,))
    assert quote.structure_block_id == block.id
    assert quote.document_version_id == block.document_version_id
    assert quote.page_number == block.page_number
    assert (quote.start_character, quote.end_character) == (0, len(QUOTE))
    assert quote.exact_text == QUOTE
    assert quote.text_sha256 == sha256(QUOTE.encode()).hexdigest()
    if block.source_locator_kind == "TEXT_PASSAGE":
        assert (quote.source_start_character, quote.source_end_character) == (
            block.start_character,
            block.end_character,
        )
    else:
        assert quote.source_start_character is quote.source_end_character is None
    other = build_member_catalog(block.workspace_id, catalog.request_id, uuid4(), (repeated,))
    with pytest.raises(CitableUnitError):
        other.resolve((second.id,))
    with pytest.raises(CitableUnitError):
        build_member_catalog(uuid4(), catalog.request_id, catalog.run_id, (repeated,))
    with pytest.raises(CitableUnitError):
        repeated.replay(
            second.proposal.model_copy(
                update={"start_character": 0, "exact_text": repeated.source.text}
            )
        )


@pytest.mark.parametrize(
    "damage", ["offset", "run", "order", "page", "anchor", "separator", "suffix", "missing"]
)
def test_corrupt_mappings_fail_before_handles_are_issued(
    repeated: BoundCandidate, damage: str
) -> None:
    a, b = repeated.members
    source = repeated.source
    if damage == "offset":
        b = replace(b, start=0)
    elif damage in ("run", "page", "order"):
        changes: dict[str, dict[str, object]] = {
            "run": {"processing_run_id": uuid4()},
            "page": {"page_number": 42},
            "order": {"ordinal": 7},
        }
        b = replace(b, block=b.block.model_copy(update=changes[damage]))
    elif damage == "anchor":
        source = source.model_copy(update={"structure_block_id": b.block.id})
    elif damage == "separator":
        source = source.model_copy(update={"text": QUOTE + "X" + QUOTE})
    elif damage == "suffix":
        source = source.model_copy(update={"text": source.text + "X"})
    broken = replace(repeated, source=source, members=(a,) if damage == "missing" else (a, b))
    with pytest.raises(CitableUnitError):
        build_member_catalog(a.block.workspace_id, uuid4(), uuid4(), (broken,))


def test_neighbor_cannot_issue_a_handle_or_replace_the_answer() -> None:
    from investment_research.modules.identity.domain import WorkspaceContext

    doc = document("Q: How much capacity?", "A: 500 MW.", pages=(12, 13))
    question, answer = doc.candidates
    context = WorkspaceContext(workspace_id=answer.members[0].block.workspace_id, user_id=uuid4())
    selected = doc.select((answer.source.chunk_id,))
    assert selected.context == (question,)
    catalog = selected.citation_catalog(context, uuid4(), uuid4())
    assert catalog.candidates == (answer,)
    (quote,) = catalog.resolve((catalog.units[0].id,))
    assert quote.page_number == 13
    assert quote.exact_text == "A: 500 MW."
    previous = doc.select((question.source.chunk_id,)).citation_catalog(
        context, catalog.request_id, catalog.run_id
    )
    with pytest.raises(CitableUnitError):
        catalog.resolve((previous.units[0].id,))


def test_duplicate_candidate_ids_cannot_overwrite_a_binding() -> None:
    left, right = document("Same.", "Same.", pages=(1, 2)).candidates
    duplicate = replace(
        right,
        source=right.source.model_copy(
            update={"retrieval_candidate_id": left.source.retrieval_candidate_id}
        ),
    )
    with pytest.raises(CitableUnitError, match="duplicate"):
        build_member_catalog(
            left.members[0].block.workspace_id, uuid4(), uuid4(), (left, duplicate)
        )
