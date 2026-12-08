"""Quarter inference and evidence selection stay conservative and provider-free."""

from uuid import UUID

import pytest

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.search.contracts import (
    LexicalSearchHit,
    SelectedRetrievalCandidate,
)
from investment_research.modules.search.domain import RetrievalOrigin
from investment_research.modules.search.quarter_context import (
    QuarterPassage,
    ReportingQuarter,
    SingleQuarterRequest,
    add_quarter_context,
    comparison_quarters,
    prefer_quarter_releases,
    report_quarter,
    requested_single_quarter,
    revenue_forecast_actual_passages,
)


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        (
            "Compare Q2 and Q3 FY2027.",
            (ReportingQuarter(2, 2027, True), ReportingQuarter(3, 2027, True)),
        ),
        (
            "Compare Q4 FY26 with Q1 FY27.",
            (ReportingQuarter(4, 2026, True), ReportingQuarter(1, 2027, True)),
        ),
        (
            "Compare Q2 with Q3 in calendar 2026.",
            (ReportingQuarter(2, 2026, False), ReportingQuarter(3, 2026, False)),
        ),
        (
            "What were revenue and annual growth in the first and third quarters of 2026?",
            (ReportingQuarter(1, 2026, None), ReportingQuarter(3, 2026, None)),
        ),
        (
            "Compare adjusted diluted EPS in the second and third quarters of FY2026.",
            (ReportingQuarter(2, 2026, True), ReportingQuarter(3, 2026, True)),
        ),
        ("Compare revenue in the first, second, and third quarters of 2026.", ()),
        ("Compare revenue in the first and third quarters.", ()),
        ("What changed in the first and third months of 2026?", ()),
        ("What was revenue in Q2 and Q3?", ()),
        ("What was revenue in Q3 2026?", ()),
        ("Compare Q1, Q2 and Q3 2026.", ()),
        ("Compare Q2 and Q3 2026 as of February 13, 2027.", ()),
        ("Compare Q4 2026, Q1 2027 and Q2.", ()),
    ],
)
def test_comparison_quarters_requires_two_clear_periods(
    question: str, expected: tuple[ReportingQuarter, ...]
) -> None:
    assert comparison_quarters(question) == expected


def test_report_title_preserves_explicit_fiscal_year_and_rejects_a_comparison() -> None:
    fiscal = report_quarter("Example - FY2027-Q3 earnings release")
    assert fiscal == ReportingQuarter(3, 2027, True)
    assert fiscal is not None and not ReportingQuarter(3, 2027, False).matches(fiscal)
    assert report_quarter("Example announces Fiscal First Quarter 2027 results") == (
        ReportingQuarter(1, 2027, True)
    )
    assert report_quarter("Example announces 3Q26 financial results") == ReportingQuarter(
        3, 2026, None
    )
    assert report_quarter("Example Q2 and Q3 2026 comparison") is None
    assert report_quarter("Example: First and third quarters of 2026") is None


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        (
            "How much capacity did Cedar add in its FY2026 Q3 call?",
            SingleQuarterRequest(ReportingQuarter(3, 2026, True), require_quantity=True),
        ),
        (
            "What were the growth rates in Q3 2026?",
            SingleQuarterRequest(ReportingQuarter(3, 2026, None), require_quantity=True),
        ),
        (
            "What level did profitability reach in Q4 FY2026?",
            SingleQuarterRequest(ReportingQuarter(4, 2026, True), require_quantity=True),
        ),
        (
            "Compare Cedar's reported and adjusted gross margins for Q2 2026.",
            SingleQuarterRequest(ReportingQuarter(2, 2026, None), require_quantity=True),
        ),
        (
            "How did Cedar describe its older systems in the Q3 2026 earnings call?",
            SingleQuarterRequest(ReportingQuarter(3, 2026, None), require_quantity=False),
        ),
        (
            "How did Cedar describe capacity in the Q3 2026 call and how much did it add?",
            SingleQuarterRequest(ReportingQuarter(3, 2026, None), require_quantity=True),
        ),
        ("How did Cedar describe its products in Q3 2026?", None),
        ("How did Cedar describe its products in the Q3 2026 earnings release?", None),
        ("How much capacity did Cedar add in Q3?", None),
        ("How much capacity did Cedar add in Q2 and Q3 2026?", None),
        ("Compare the forecast for reported and adjusted gross margins in Q2 2026.", None),
        ("How much capacity was recorded as of February 13, 2026, during Q1 2026?", None),
    ],
)
def test_single_quarter_followup_requires_one_explicit_period_and_supported_request(
    question: str, expected: SingleQuarterRequest | None
) -> None:
    assert requested_single_quarter(question) == expected


@pytest.mark.parametrize(
    ("wording", "q3_title", "prefer_releases"),
    [
        ("from Q2 to Q3 releases", "Example Q3 2026 earnings release", True),
        ("from Q2 to Q3 using the respective releases", "Example Q3 2026 earnings release", True),
        ("from Q2 to Q3 using the respective releases", "Example Q3 2026 presentation", False),
        ("from Q2 to Q3", "Example Q3 2026 earnings release", False),
        ("from the Q2 release to the Q3 transcript", "Example Q3 2026 earnings release", False),
        ("from Q2 to Q3 releases", "Example Q3 2026 earnings release transcript", False),
    ],
)
def test_release_priority_requires_explicit_wording_and_both_releases(
    wording: str, q3_title: str, prefer_releases: bool
) -> None:
    question = f"How did the 2026 capital expenditure outlook change {wording}?"
    q2, q3 = comparison_quarters(question)
    titles = {
        UUID(int=1): "Example-2026-Q2-Earnings-Release",
        UUID(int=2): q3_title,
        UUID(int=3): "Example Q2 2026 call transcript",
        UUID(int=4): "Example Q3 2026 investor presentation",
    }
    reports = {UUID(int=1): q2, UUID(int=2): q3, UUID(int=3): q2, UUID(int=4): q3}

    scoped = prefer_quarter_releases(question, (q2, q3), reports, titles)

    assert scoped == ({UUID(int=1): q2, UUID(int=2): q3} if prefer_releases else reports)


def passage(number: int, document: int, text: str, *terms: str) -> QuarterPassage:
    return QuarterPassage(
        hit=LexicalSearchHit(
            chunk_id=UUID(int=number),
            document_id=UUID(int=document),
            document_version_id=UUID(int=100 + document),
            structure_block_id=UUID(int=200 + number),
            source_locator_kind=SourceLocatorKind.PDF_PAGE,
            page_number=1,
            text=text,
            raw_score=1.0,
        ),
        lexemes=frozenset(terms),
    )


@pytest.mark.parametrize("compare_periods", [False, True])
def test_quarter_followup_prefers_reported_margins_on_the_requested_basis(
    compare_periods: bool,
) -> None:
    q2 = ReportingQuarter(2, 2026, None)
    q3 = ReportingQuarter(3, 2026, None)
    quarters = (q2, q3) if compare_periods else (q2,)
    question = (
        "Compare Cedar's reported GAAP gross margins for Q2 and Q3 2026."
        if compare_periods
        else "Compare Cedar's reported and adjusted gross margins for Q2 2026."
    )
    strong_overlap = frozenset({"cedar", "report", "adjust", "gaap", "gross", "margin"})
    passages = (
        passage(11, 1, "Adjusted gross margin was 35%.", *strong_overlap),
        passage(
            12,
            1,
            "We expect gross margin of 30% and adjusted gross margin of 35%.",
            *strong_overlap,
        ),
        passage(
            13, 1, "Gross margin was 25%. On a non-GAAP(*) basis, gross margin was 26%.", "margin"
        ),
        passage(14, 2, "Gross margin was 27%. Non-GAAP gross margin was 28%.", "margin"),
    )
    result = add_quarter_context(
        question,
        quarters,
        {UUID(int=1): q2, UUID(int=2): q3},
        passages,
        strong_overlap,
        (),
        chunk_limit=8,
        character_limit=24_000,
    )
    assert {item.chunk_id for item in result} == {
        row.hit.chunk_id for row in (passages[2:] if compare_periods else passages[2:3])
    }


@pytest.mark.parametrize("explicit_gaap", [True, False])
def test_gaap_margin_comparison_ranks_explicit_table_rows_ahead_of_summary(
    explicit_gaap: bool,
) -> None:
    question = "Compare Cedar's Q2 and Q3 2026 GAAP gross margins using the respective releases."
    q2, q3 = comparison_quarters(question)
    terms = frozenset({"cedar", "gross", "margin", "gaap"})
    highlights = (
        passage(15, 1, "Cedar gross margin of 12.5%.", *terms),
        passage(16, 2, "Cedar gross margin of 13.2%.", *terms),
    )
    basis = "GAAP" if explicit_gaap else "Non-GAAP"
    tables = (
        passage(17, 1, f"Q2'26 Q2'25\n{basis} gross margin % 12.5 % 11.6 %", "margin"),
        passage(18, 2, f"Q3'26 Q3'25\n{basis} gross margin % 13.2 % 12.0 %", "margin"),
    )
    result = add_quarter_context(
        question,
        (q2, q3),
        {UUID(int=1): q2, UUID(int=2): q3},
        (*highlights, *tables),
        terms,
        (),
        chunk_limit=8,
        character_limit=24_000,
    )
    assert {item.chunk_id for item in result} == {
        row.hit.chunk_id for row in (tables if explicit_gaap else highlights)
    }


@pytest.mark.parametrize(
    ("actual_metric", "outlook_year", "header", "matching_pair"),
    [
        ("revenue", 2027, "YoYQ3\u201926Q3\u201927$ in millions", True),
        ("revenue", 2027, "In millions Q3'26 Q3'27", False),
        ("revenue", 2027, "YoYQ3'25Q3'26$ in millions", False),
        ("revenue", 2028, "YoYQ3'26Q3'27$ in millions", False),
        ("services revenue", 2027, "YoYQ3'26Q3'27$ in millions", False),
    ],
)
def test_forecast_and_actual_selection_requires_matching_metric_period_and_units(
    actual_metric: str, outlook_year: int, header: str, matching_pair: bool
) -> None:
    question = (
        "What full-year 2027 revenue range did Cedar guide to in Q2, "
        f"and what Q3 {actual_metric} did it subsequently report?"
    )
    outlook_quarter, actual_quarter = comparison_quarters(question)
    reports = {UUID(int=1): outlook_quarter, UUID(int=2): actual_quarter}
    outlook = passage(
        21, 1, f"Full-year {outlook_year} revenue guidance is $6.1 billion to $6.3 billion."
    )
    actual = passage(22, 2, f"{header} 17%$700.0 $819.0Revenue")
    later_outlook = passage(23, 2, "Full-year 2027 revenue guidance is $6.3-$6.5 billion.")
    other_company = passage(24, 3, "Q3'26 Q3'27 $ in millions $100 $200 Revenue")

    assert revenue_forecast_actual_passages(
        question,
        (outlook_quarter, actual_quarter),
        reports,
        (other_company, later_outlook, outlook, actual),
    ) == ((outlook.hit, actual.hit) if matching_pair else ())


def test_sequential_followup_links_the_comparison_to_the_retrieved_metric() -> None:
    question = (
        "Compare data center revenue in Q2 and Q3 FY2027. "
        "What sequential increase was reported in Q3?"
    )
    quarters = comparison_quarters(question)
    reports = {UUID(int=1): quarters[0], UUID(int=2): quarters[1]}
    q2 = passage(11, 1, "Data center revenue was $70 million.", "data", "center", "revenu")
    q3 = passage(12, 2, "Data center revenue was $84 million.", "data", "center", "revenu")
    incorrect = passage(
        13,
        2,
        "Total revenue was $100 million, up 25% from the previous quarter. "
        "Data center revenue was $84 million.",
        "data",
        "center",
        "revenu",
    )
    sequential = passage(
        14, 2, "Third-quarter revenue was $84 million, up 20% from the previous quarter.", "revenu"
    )
    fillers = tuple(passage(30 + index, 4, f"Industry update {index}.") for index in range(6))
    baseline = tuple(
        SelectedRetrievalCandidate(
            **item.hit.model_dump(), origin=RetrievalOrigin.LEXICAL, rank=rank, selection_rank=rank
        )
        for rank, item in enumerate((q2, q3, *fillers), 1)
    )

    result = add_quarter_context(
        question,
        quarters,
        reports,
        (q2, q3, incorrect, sequential),
        frozenset({"data", "center", "revenu"}),
        baseline,
        chunk_limit=8,
        character_limit=24_000,
    )

    assert len(result) == 8
    assert [item.chunk_id for item in result[:4]] == [item.chunk_id for item in baseline[:4]]
    assert [item.selection_rank for item in result] == list(range(1, 9))
    assert sequential.hit.chunk_id in {item.chunk_id for item in result}


@pytest.mark.parametrize(
    ("metric", "actual_text", "competing_text", "prefer_actual"),
    [
        (
            "U.S.-dollar revenue and annual growth",
            "In U.S. dollars, revenue was $7.4 billion, which increased 19% year-over-year.",
            "Revenue was NT$245 billion, up 19% year-over-year. U.S. dollars are shown separately.",
            True,
        ),
        (
            "U.S.-dollar revenue and annual growth",
            "In U.S. dollars, revenue was $7.4 billion, which increased 19% year-over-year.",
            "In U.S. dollars, revenue was $7.4 billion, up 19% from the previous quarter.",
            True,
        ),
        (
            "reported and adjusted diluted EPS",
            "Diluted EPS grew 28% to $1.20 and adjusted diluted EPS (1) grew 30% to $1.35.",
            "Expects diluted EPS of $2.00 and adjusted diluted EPS of $2.15.",
            True,
        ),
        (
            "reported and adjusted diluted EPS",
            "Diluted EPS grew 28% to $1.20 and adjusted diluted EPS [1] grew 30% to $1.35.",
            "Non-GAAP diluted EPS was $1.35. Adjusted diluted EPS was $1.35.",
            True,
        ),
        (
            "adjusted diluted EPS",
            "Diluted EPS was $1.20 and adjusted diluted EPS was $1.35.",
            "Adjusted diluted EPS was $1.35.",
            False,
        ),
    ],
)
def test_quarter_ranking_prefers_explicitly_requested_reported_quantities(
    metric: str,
    actual_text: str,
    competing_text: str,
    prefer_actual: bool,
) -> None:
    question = f"What was the {metric} in Q2 and Q3 2026?"
    q2, q3 = comparison_quarters(question)
    lexical_terms = frozenset({"compar", "metric", "revenu", "dilut", "eps", "rise", "annual"})
    actual = passage(50, 1, actual_text, "metric")
    competitor = passage(51, 1, competing_text, *lexical_terms)

    result = add_quarter_context(
        question,
        (q2, q3),
        {UUID(int=1): q2, UUID(int=2): q3},
        (actual, competitor),
        lexical_terms,
        (),
        chunk_limit=8,
        character_limit=24_000,
    )

    expected = actual if prefer_actual else competitor
    assert [item.chunk_id for item in result] == [expected.hit.chunk_id]


@pytest.mark.parametrize(
    ("ask_for_cause", "competing_text"),
    [
        (True, "Profitability was 19%. Revenue rose 20% due to stronger demand."),
        (True, "Guidance assumes profitability of 19% due to lower costs."),
        (True, "Profitability rose 4% driven by lower costs."),
        (False, "Profitability was 19%. Revenue rose 20% due to stronger demand."),
    ],
)
def test_single_quarter_prefers_a_linked_profitability_level_and_cause(
    ask_for_cause: bool, competing_text: str
) -> None:
    question = (
        "What drove the improvement in profitability in Q4 FY2026, and what level did it reach?"
        if ask_for_cause
        else "What level did profitability reach in Q4 FY2026?"
    )
    quarter = report_quarter("Cedar Q4 FY2026 earnings release")
    assert quarter is not None
    terms = frozenset({"profit", "caus", "level", "driver", "group"})
    actual = passage(
        55, 1, "Group profitability improved sequentially to 15.1% driven by product mix.", "profit"
    )
    competitor = passage(56, 1, competing_text, *terms)

    result = add_quarter_context(
        question,
        (quarter,),
        {UUID(int=1): quarter},
        (competitor, actual),
        terms,
        (),
        chunk_limit=8,
        character_limit=24_000,
    )

    expected = actual if ask_for_cause else competitor
    assert [item.chunk_id for item in result] == [expected.hit.chunk_id]


@pytest.mark.parametrize("scenario", ["fits", "missing_margin", "character_limit"])
def test_reported_sales_and_margin_reserve_complete_coverage_across_quarters(
    scenario: str,
) -> None:
    question = "Compare reported net sales and gross margin for Q2 and Q3 2026."
    q2, q3 = comparison_quarters(question)
    lexical_terms = frozenset({"net", "sale", "gross", "margin"})
    actuals = (
        passage(61, 1, "Net sales of $240 million.", "sale"),
        passage(62, 1, "Gross margin of 12.1%.", "margin"),
        passage(63, 2, "Net sales were $300 million.", "sale"),
        passage(64, 2, "Gross margin was 13.2%.", "margin"),
    )
    competitors = (
        passage(65, 1, "Expects net sales of $400 million.", *lexical_terms),
        passage(66, 2, "Non-GAAP gross margin was 19.8%.", *lexical_terms),
        passage(67, 1, "Gross margin was 20.0% on an adjusted basis.", *lexical_terms),
    )
    baseline = tuple(
        SelectedRetrievalCandidate(
            **item.hit.model_dump(), origin=RetrievalOrigin.LEXICAL, rank=rank, selection_rank=rank
        )
        for rank, item in enumerate(
            (passage(70 + n, 4, f"Industry update {n}.") for n in range(8)), 1
        )
    )
    character_limit = 24_000
    available: tuple[QuarterPassage, ...] = actuals
    if scenario == "missing_margin":
        available = actuals[:-1]
    elif scenario == "character_limit":
        character_limit = (
            sum(len(item.text) for item in baseline[:4])
            + sum(len(item.hit.text) for item in actuals)
            - 1
        )

    result = add_quarter_context(
        question,
        (q2, q3),
        {UUID(int=1): q2, UUID(int=2): q3},
        (*competitors, *available),
        lexical_terms,
        baseline,
        chunk_limit=8,
        character_limit=character_limit,
    )

    assert result[:4] == baseline[:4]
    assert len(result) <= 8
    assert sum(len(item.text) for item in result) <= character_limit
    added = {item.chunk_id for item in result if item.origin is RetrievalOrigin.STRUCTURED}
    if scenario == "fits":
        assert added == {item.hit.chunk_id for item in actuals}
    else:
        assert added.isdisjoint(item.hit.chunk_id for item in actuals)
