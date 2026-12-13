"""Deterministic spelling proposals respect financial terms and workspace data."""

from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import UUID

import pytest

from investment_research.modules.companies.application import CompanyService
from investment_research.modules.companies.contracts import (
    CompanyListPage,
    CompanyListQuery,
    CompanySummary,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.research.spelling import suggest_question_spelling

CONTEXT = WorkspaceContext(workspace_id=UUID(int=1), user_id=UUID(int=2))


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        (
            "How did Amazons opertaing incom develop in the last quater?",
            "How did Amazon's operating income develop in the last quarter?",
        ),
        ("Which costumers does Iren have?", "Which customers does Iren have?"),
        ("Who are the costumers on the film?", None),
        ("Which costumers does the film studio have?", None),
        ("What is the revenue of quater in Q1 2025?", None),
        ("Was ROIC not below 15% for BRK.B in FY2025?", None),
        (
            "📈 Did revnue rise by $3 in Q1 2025? Keep \u2018opertaing\u2019 and $INCOM.",
            "📈 Did revenue rise by $3 in Q1 2025? Keep \u2018opertaing\u2019 and $INCOM.",
        ),
        ("Compare FCF to the number in https://example.test/revnue.", None),
        ('Search for "Which costumers does IREN have?".', None),
        ("Which customers does IREN have?", None),
        ("reveneu " * 9, None),
    ],
)
def test_spelling_suggestions(question: str, expected: str | None) -> None:
    companies = Mock(spec=CompanyService)
    known_companies = {"amazon": ("Amazon.com, Inc.", "AMZN"), "iren": ("IREN Limited", "IREN")}
    if question == "What is the revenue of quater in Q1 2025?":
        known_companies["quater"] = ("Quater Energy", "QTR")

    def list_companies(context: WorkspaceContext, query: CompanyListQuery) -> CompanyListPage:
        assert context == CONTEXT
        entry = known_companies.get(query.normalized_query or "")
        return CompanyListPage(
            items=(
                CompanySummary(
                    company_id=UUID(int=3),
                    name=entry[0],
                    ticker=entry[1],
                    created_at=datetime(2026, 12, 13, tzinfo=UTC),
                ),
            )
            if entry
            else (),
            next_cursor=None,
        )

    companies.list_companies.side_effect = list_companies
    edits = suggest_question_spelling(question, context=CONTEXT, companies=companies)
    if expected is None:
        assert edits == ()
    else:
        corrected = question
        for edit in reversed(edits):
            assert 0 <= edit.start < edit.end <= len(question)
            corrected = corrected[: edit.start] + edit.replacement + corrected[edit.end :]
        assert corrected == expected


def test_clean_question_does_not_need_a_company_lookup() -> None:
    companies = Mock(spec=CompanyService)
    assert (
        suggest_question_spelling("What was free cash flow?", context=CONTEXT, companies=companies)
        == ()
    )
    companies.list_companies.assert_not_called()
