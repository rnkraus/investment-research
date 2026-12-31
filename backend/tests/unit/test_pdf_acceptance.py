"""Small synthetic fixtures for the offline acceptance audit."""

from typing import Any
from uuid import uuid4

import pytest

from scripts.compare_pdf_hybrid import preview_candidates
from scripts.pdf_comparison_corpus import Document
from scripts.verify_pdf_acceptance import check_case, compare_inputs
from tests.unit.test_chunk_layout import item
from tests.unit.test_compare_pdf_chunking import report


def test_archive_audit_separates_competing_text_from_pdf_replacements() -> None:
    note = Document(uuid4(), "earnings_brief", tuple(item(i).block for i in range(2)))
    docs = [report(), note]
    assert len(preview_candidates(docs, pdf_only=False)) == 3
    packed = preview_candidates(docs, pdf_only=True)
    assert len(packed) == 4
    assert [c.source.text for c in packed[2:]] == [b.text for b in note.blocks]
    assert compare_inputs([report(), note]) == dict(
        pasted_documents=1, changed=1, original_chunks=2, preview_chunks=1
    )


def test_quote_must_match_its_own_archived_block_and_position() -> None:
    block = item(0, 1, "A €12.").block
    blocks = {block.id: block}
    key = str(uuid4())
    row: dict[str, Any] = {
        "used": 1,
        "accepted": ["Revenue rose."],
        "locators": [
            dict(candidate=key, block=str(block.id), version=str(block.document_version_id), page=1)
        ],
        "context": dict(sources=[dict(units=[dict(before="A ", text="€12")], after=".")]),
        "proposal": dict(
            coverage_status="COMPLETE",
            rendered_text="Revenue rose.",
            statements=[
                dict(
                    text="Revenue rose.",
                    evidence=[
                        dict(
                            retrieval_candidate_id=key,
                            start_character=2,
                            end_character=5,
                            exact_text="€12",
                        )
                    ],
                )
            ],
        ),
    }
    assert check_case(row, blocks) == 1
    row["locators"][0]["page"] = 2
    with pytest.raises(ValueError, match="source changed"):
        check_case(row, blocks)
    row["locators"][0]["page"] = 1
    row["context"]["sources"][0]["units"][0]["text"] = "€13"
    with pytest.raises(ValueError, match="inexact reference"):
        check_case(row, None)
    row["proposal"]["statements"][0]["evidence"][0]["exact_text"] = "€13"
    with pytest.raises(ValueError, match="source changed"):
        check_case(row, blocks)


def test_transcript_turn_must_stay_inside_one_member() -> None:
    from investment_research.modules.processing.transcript_context import TranscriptSourceContext
    from investment_research.modules.research.citable_unit_contracts import CitableUnitSource

    candidate = preview_candidates([report()], pdf_only=True)[0]
    first, second = candidate.members
    turn = TranscriptSourceContext(
        start_character=second.start - 2, end_character=second.start + 1, role="question"
    )
    with pytest.raises(ValueError, match="complete canonical block"):
        CitableUnitSource(
            source=candidate.source,
            block=first.block,
            html_tail=(second.block,),
            transcript_contexts=(turn,),
        )
