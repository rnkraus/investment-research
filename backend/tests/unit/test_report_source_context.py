"""Exercise source-period resolution and bounded follow-up selection."""

from datetime import UTC, date, datetime
from uuid import UUID

import pytest

from investment_research.modules.documents.domain import DocumentCategory, SourceLocatorKind
from investment_research.modules.search.company_metric_context import published_release_comparison
from investment_research.modules.search.contracts import LexicalSearchHit
from investment_research.modules.search.quarter_context import (
    QuarterPassage,
    QuarterReport,
    ReportingQuarter,
)
from investment_research.modules.search.report_source_context import (
    report_source_passages,
    requested_citation_report,
    requested_report_period,
    requested_report_source,
)


def test_dated_release_request_restricts_citations_without_changing_forecast_search() -> None:
    question = "What interim dividend did Cedar announce in its Q3 2026 earnings release?"
    report = requested_citation_report(question)
    assert report is not None
    assert requested_report_period("Cedar-2026-Q3-Earnings-Release", report) == report.quarters[0]
    assert requested_report_period("Cedar-2026-Q3-Earnings-Presentation", report) is None
    assert requested_report_period("Cedar-2026-Q2-Earnings-Release", report) is None
    assert requested_report_source(question) is None


def test_explicit_report_owner_is_separate_from_other_companies_in_the_question() -> None:
    question = "According to Cedar's Q3 2026 earnings release, what did it say about Birch?"
    report = requested_citation_report(question)
    assert report is not None and report.issuer == "Cedar"


def test_ordinal_fiscal_release_can_match_a_shorthand_earnings_title() -> None:
    report = requested_citation_report(
        "Which facilities did Cedar describe in its FY2026 fourth-quarter release?"
    )
    assert report is not None and report.ordinal_release
    for category in DocumentCategory:
        period = requested_report_period("Cedar FY26/ Q4", report, category=category)
        matches = category in (DocumentCategory.EARNINGS_BRIEF, DocumentCategory.OTHER)
        assert period == (ReportingQuarter(4, 2026, True) if matches else None)
    category = DocumentCategory.EARNINGS_BRIEF
    assert requested_report_period("Cedar FY26/ Q4", report) is None
    assert requested_report_period("Cedar presentation FY26/ Q4", report, category=category) is None


def test_release_comparison_uses_publication_month_and_separate_report_years() -> None:
    request = published_release_comparison(
        "Cedar and Birch both published a third-quarter earnings release in November 2026. "
        "What quarter label and total revenue belong to each release?"
    )
    assert request is not None and request.companies == ("Cedar", "Birch")
    assert request.publication_month == date(2026, 11, 1)
    stamp = datetime(2026, 11, 17, tzinfo=UTC)
    category = DocumentCategory.EARNINGS_BRIEF
    assert request.matches(QuarterReport("Cedar 2026-Q3 Earnings Release", category, stamp))
    assert request.matches(QuarterReport("Birch FY2027-Q3 Earnings Release", category, stamp))
    assert not request.matches(QuarterReport("Birch FY2027-Q3 Earnings Call", category, stamp))
    assert not request.matches(
        QuarterReport("Birch FY2027-Q3 Earnings Release", category, stamp.replace(month=10))
    )
    assert not request.matches(QuarterReport("Birch FY2027-Q2 Earnings Release", category, stamp))


@pytest.mark.parametrize(
    "requested_format", ["remarks", "prepared remarks", "earnings call prepared remarks"]
)
def test_dated_remarks_request_matches_the_prepared_remarks_only(requested_format: str) -> None:
    report = requested_citation_report(f"What did Cedar say in its Q4 FY2026 {requested_format}?")
    assert report is not None and report.format == "remarks"
    assert requested_report_period(
        "Cedar-FY2026-Q4-Earnings-Call-Prepared-Remarks", report
    ) == ReportingQuarter(4, 2026, True)
    assert requested_report_period("Cedar-FY2026-Q4-Earnings-Presentation", report) is None
    assert requested_report_period("Cedar-FY2026-Q4-Earnings-Call-Transcript", report) is None
    assert requested_report_period("Cedar-FY2026-Q3-Prepared-Remarks", report) is None


@pytest.mark.parametrize(
    "question",
    [
        "What dividend did Cedar announce in its Q3 earnings release?",
        "What was Cedar's Q3 2026 dividend?",
        "How did Cedar's outlook change from its Q2 2026 presentation to its Q3 release?",
        "How did Cedar describe demand in its Q4 FY2026 remarks and its presentation?",
        "What did Cedar say in its prepared remarks?",
    ],
)
def test_undated_and_multiple_sources_keep_the_ordinary_citation_catalog(question: str) -> None:
    assert requested_citation_report(question) is None


@pytest.mark.parametrize(
    ("question", "title", "expected"),
    [
        (
            "What operating expenses did Cedar forecast for Q3 FY2027 in its Q2 release?",
            "Cedar FY2027 Q2 Earnings Release",
            ReportingQuarter(2, 2027, True),
        ),
        (
            "What operating expenses did Cedar forecast for Q3 FY2027 in its Q2 release?",
            "Cedar FY2027 Q2 Earnings Presentation",
            None,
        ),
        (
            "How did Cedar expect its segments to move sequentially in Q4 2026, "
            "based on the Q3 call?",
            "Cedar_Q3_2026_Earnings_Call",
            ReportingQuarter(3, 2026, None),
        ),
        (
            "In the Q3 2026 results video, what share of Cedar's business came from Asia?",
            "cedar_transcript_q3_2026_financial_results",
            ReportingQuarter(3, 2026, None),
        ),
        (
            "What throughput did Cedar report in the Q1 2026 results video?",
            "Cedar Transcript video Q1 2026",
            ReportingQuarter(1, 2026, None),
        ),
        (
            "How did Cedar update its FY2028 revenue growth expectation between its Q2 "
            "and Q3 FY2027 earnings calls?",
            "CEDR-3Q27-Earnings-Transcript",
            ReportingQuarter(3, 2027, True),
        ),
    ],
)
def test_source_period_and_format_are_resolved_separately(
    question: str, title: str, expected: ReportingQuarter | None
) -> None:
    request = requested_report_source(question)
    assert request is not None
    assert requested_report_period(title, request) == expected


@pytest.mark.parametrize(
    "question",
    [
        "How much capacity did Cedar add in its Q3 2026 call?",
        "What was Cedar's Q3 2026 revenue?",
        "How much power did Cedar report as of June 30, 2026 in its Q3 2026 results video?",
        "What next-year expenses did Cedar forecast for Q1 FY2027 in its Q4 release?",
    ],
)
def test_other_requests_keep_their_existing_retrieval_route(question: str) -> None:
    assert requested_report_source(question) is None


def _passage(number: int, document: int, page: int, body: str, *terms: str) -> QuarterPassage:
    return QuarterPassage(
        hit=LexicalSearchHit(
            chunk_id=UUID(int=number),
            document_id=UUID(int=document),
            document_version_id=UUID(int=100 + document),
            structure_block_id=UUID(int=200 + number),
            source_locator_kind=SourceLocatorKind.PDF_PAGE,
            page_number=page,
            text=body,
            raw_score=1.0,
        ),
        lexemes=frozenset(terms),
    )


@pytest.mark.parametrize("already_on_page", [False, True])
def test_sequential_forecast_uses_immediate_continuation_in_the_same_report(
    already_on_page: bool,
) -> None:
    request = requested_report_source(
        "How did Cedar expect its segments to move sequentially in Q4 2026, based on the Q3 call?"
    )
    assert request is not None
    body = "Sequentially, sales increased 3%. Now turning to our fourth quarter 2026 outlook."
    body += " Sequentially, we expect 25% growth." if already_on_page else " We expect $4 billion."
    anchor = _passage(1, 1, 6, body, "segment")
    continuation = _passage(
        2, 1, 7, "Sequentially, we expect the server segment to rise 25%.", "segment"
    )
    unrelated = _passage(
        3, 2, 7, "Sequentially, we expect the server segment to rise 15%.", "segment", "server"
    )
    reports = {anchor.hit.document_id: request.quarters[0]}
    selected = report_source_passages(
        request, reports, (anchor, continuation, unrelated), frozenset({"segment", "server"})
    )
    assert selected == (anchor.hit if already_on_page else continuation.hit,)


def test_two_reporting_calls_each_supply_a_fiscal_year_forecast() -> None:
    request = requested_report_source(
        "How did Cedar update its FY2028 revenue growth expectation between its Q2 "
        "and Q3 FY2027 earnings calls?"
    )
    assert request is not None
    q2 = _passage(1, 1, 2, "We expect FY2028 revenue growth of 35%.", "revenu", "growth")
    q3 = _passage(2, 2, 2, "We expect fiscal 2028 revenue growth of 40%.", "revenu", "growth")
    wrong_year = _passage(3, 2, 3, "We expect FY2029 revenue growth of 55%.", "revenu", "growth")
    reports = dict(zip((q2.hit.document_id, q3.hit.document_id), request.quarters, strict=True))
    terms = frozenset({"revenu", "growth"})
    assert report_source_passages(request, reports, (q2, wrong_year), terms) == ()
    assert report_source_passages(request, reports, (q2, q3, wrong_year), terms) == (q2.hit, q3.hit)


@pytest.mark.parametrize("basis_order", ["GAAP and adjusted", "Adjusted and GAAP"])
def test_paired_forecast_requires_both_amounts_for_the_requested_metric(basis_order: str) -> None:
    request = requested_report_source(
        f"What {basis_order} operating expense levels did Cedar forecast for Q3 FY2027 "
        "in its Q2 release?"
    )
    assert request is not None
    header = _passage(
        1,
        1,
        9,
        "Previous non-GAAP tax rate was 10%. Outlook for Q3 FY2027. "
        "GAAP and adjusted expense reconciliations (in millions).",
        "gaap",
        "adjust",
        "expens",
        "q3",
        "fy2027",
    )
    one_amount = _passage(
        2,
        1,
        3,
        "Q3 FY2027 outlook. GAAP operating expenses: $200 million. "
        "Non-GAAP research expenses: $120 million.",
        "gaap",
        "oper",
        "expens",
        "q3",
        "fy2027",
    )
    costs = _passage(
        3,
        1,
        1,
        "Q3 FY2027 outlook. GAAP operating expenses are expected to be approximately $200 million. "
        "Non-GAAP operating expenses are expected to be approximately $160 million.",
        "oper",
        "expens",
        "q3",
    )
    reports = {costs.hit.document_id: request.quarters[0]}
    terms = frozenset({"gaap", "adjust", "oper", "expens", "q3", "fy2027"})
    assert report_source_passages(request, reports, (header, one_amount), terms) == ()
    assert report_source_passages(request, reports, (header, one_amount, costs), terms) == (
        costs.hit,
    )
