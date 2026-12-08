"""Verify when report evidence can earn a context slot from the fused pool."""

from uuid import UUID

import pytest

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.search.contracts import (
    LexicalSearchHit,
    SelectedRetrievalCandidate,
)
from investment_research.modules.search.domain import RetrievalOrigin
from investment_research.modules.search.ranked_report_evidence import (
    ranked_financing_terms,
    ranked_report_passage,
    requested_ranked_report,
)


def _hit(number: int, body: str) -> LexicalSearchHit:
    return LexicalSearchHit(
        chunk_id=UUID(int=number),
        document_id=UUID(int=number),
        document_version_id=UUID(int=100 + number),
        structure_block_id=UUID(int=200 + number),
        source_locator_kind=SourceLocatorKind.PDF_PAGE,
        page_number=1,
        text=body,
        raw_score=1.0,
    )


@pytest.mark.parametrize(
    ("question", "title", "body", "unqualified"),
    [
        (
            "What cash dividend per common share did Cedar announce in its Q2 2026 results?",
            "Cedar Q2 2026 Earnings Release",
            "A quarterly cash dividend of $0.30 per share on our Class A stock.",
            "A quarterly cash dividend of $2.50 per share on our preferred stock.",
        ),
        (
            "What were Cedar's reported and adjusted diluted EPS in Q2 2026?",
            "Cedar Q2 2026 Earnings Release",
            "Diluted earnings per share were $0.70. On a non-GAAP(*) basis, "
            "operating margin was 25% and diluted earnings per share were $1.20.",
            "GAAP diluted EPS was $0.70. We expect non-GAAP diluted EPS of $1.20.",
        ),
        (
            "What non-GAAP operating expenses did Cedar report in Q2 2026, "
            "and how much did they rise sequentially?",
            "Cedar Q2 2026 Earnings Release",
            "Non-GAAP(*) Quarterly Financial Results Q2'26 Q2'25 Y/Y Q1'26 Q/Q "
            "Operating expenses ($M) $120 $90 Up 33% $100 Up 20%",
            "GAAP Quarterly Financial Results Q2'26 Q2'25 Y/Y Q1'26 Q/Q "
            "Operating expenses ($M) $130 $95 Up 37% $103 Up 26%",
        ),
        (
            "When did Cedar aim to bring M25X to full capacity in its Q2 2026 presentation?",
            "Cedar FY2026 Q2 Earnings Presentation",
            "Accelerating M25X commissioning to reach full capacity by end-2026.",
            "Accelerating M25X commissioning to reach full capacity.",
        ),
    ],
)
def test_ranked_report_nomination_requires_matching_period_and_complete_evidence(
    question: str, title: str, body: str, unqualified: str
) -> None:
    request = requested_ranked_report(question)
    assert request is not None
    wrong_period = _hit(1, body)
    weak_hit = _hit(2, unqualified)
    qualified = _hit(3, body)
    ranks = {wrong_period.chunk_id: 1, weak_hit.chunk_id: 2, qualified.chunk_id: 9}
    titles = {
        wrong_period.document_id: title.replace("Q2", "Q1"),
        weak_hit.document_id: title,
        qualified.document_id: title,
    }
    scope = (wrong_period, weak_hit, qualified)
    assert ranked_report_passage(request, titles, scope, ranks, ()) == qualified
    assert (
        ranked_report_passage(request, titles, scope, {**ranks, qualified.chunk_id: 21}, ()) is None
    )
    selected = SelectedRetrievalCandidate(
        **qualified.model_dump(), origin=RetrievalOrigin.LEXICAL, rank=7, selection_rank=3
    )
    assert ranked_report_passage(request, titles, scope, ranks, (selected,)) is None


def test_capacity_milestone_requires_the_requested_presentation() -> None:
    request = requested_ranked_report(
        "When did Cedar aim to bring M25X to full capacity in its Q2 2026 presentation?"
    )
    assert request is not None
    hit = _hit(1, "M25X should reach full capacity by end-2026.")
    assert (
        ranked_report_passage(
            request,
            {hit.document_id: "Cedar Q2 2026 Earnings Release"},
            (hit,),
            {hit.chunk_id: 1},
            (),
        )
        is None
    )


@pytest.mark.parametrize(
    "scenario", ["qualified", "already_selected", "wrong_version", "low_rank", "interest_only"]
)
def test_financing_terms_require_both_facts_from_the_selected_document_version(
    scenario: str,
) -> None:
    anchor = _hit(1, "Cedar secured a $500 million financing facility from its lender.")
    body = "The facility has a 180-day maturity and bears interest at a spread of 150 bps."
    terms = _hit(2, body).model_copy(
        update={
            "document_id": anchor.document_id,
            "document_version_id": UUID(int=801)
            if scenario == "wrong_version"
            else anchor.document_version_id,
            "text": "The facility bears interest at a spread of 150 bps."
            if scenario == "interest_only"
            else body,
        }
    )
    ranks = {
        anchor.chunk_id: 1,
        terms.chunk_id: 21 if scenario == "low_rank" else 11,
    }
    existing = (anchor, terms) if scenario == "already_selected" else (anchor,)
    selected = tuple(
        SelectedRetrievalCandidate(
            **hit.model_dump(), origin=RetrievalOrigin.LEXICAL, rank=rank, selection_rank=rank
        )
        for rank, hit in enumerate(existing, 1)
    )
    assert ranked_financing_terms(
        "What maturity and initial interest spread did Cedar disclose for the facility?",
        (terms,),
        ranks,
        selected,
    ) == (terms if scenario == "qualified" else None)
