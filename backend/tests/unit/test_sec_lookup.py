"""Search and exact resolution across issuer identities and listings."""

import pytest
from pydantic import ValidationError

from investment_research.modules.sec.contracts import SecCompanyQuery
from investment_research.modules.sec.directory import group_listings, parse_company_directory
from investment_research.modules.sec.lookup import resolve_company, search_companies
from tests.unit.test_sec_http import DIRECTORY

ROWS = [
    [42, "Example Inc.", "XYZ", None],
    [42, "Example Inc.", "42", "X"],
    [2, "Beta", "42", None],
    [3, "42", "ABC", None],
    [4, "Delta", "42A", None],
    [5, "42 Capital", "CAP", None],
    [6, "Fund 42", "FUND", None],
    [7, "Fund 42", "XYZ", None],
]
COMPANIES = group_listings(parse_company_directory({**DIRECTORY, "data": ROWS}))


def test_all_ranks_and_ties_are_stable() -> None:
    query = SecCompanyQuery(term="42")
    page = search_companies(COMPANIES, query)
    assert page == search_companies(COMPANIES[::-1], query)
    assert [int(company.cik) for company in page.items] == [42, 2, 3, 4, 5, 6, 7]
    assert page.total == 7
    limited = search_companies(COMPANIES, SecCompanyQuery(term="42", limit=2))
    assert limited.items == page.items[:2]
    assert limited.total == 7


@pytest.mark.parametrize(
    ("term", "ids"),
    [
        ("  example   INC. ", [42]),
        ("0000000042", [42]),
        ("xyz", [42, 7]),
        ("CAP", [5]),
        ("UND 4", [6, 7]),
        ("examp", [42]),
        ("No match", []),
        ("%", []),
    ],
)
def test_literal_case_insensitive_search(term: str, ids: list[int]) -> None:
    page = search_companies(COMPANIES, SecCompanyQuery(term=term))
    assert [int(item.cik) for item in page.items] == ids


@pytest.mark.parametrize("term", ["", "  ", "x\ny", "a" * 201])
def test_reject_invalid_queries(term: str) -> None:
    with pytest.raises(ValidationError):
        SecCompanyQuery(term=term)


@pytest.mark.parametrize("limit", [0, -1, 101, True])
def test_reject_invalid_limits(limit: int) -> None:
    with pytest.raises(ValidationError):
        SecCompanyQuery(term="example", limit=limit)


@pytest.mark.parametrize(
    ("term", "cik"),
    [
        ("0000000042", 42),
        ("EXAMPLE inc.", 42),
        ("cap", 5),
        ("fund", 6),
    ],
)
def test_one_exact_issuer_wins_over_partial_matches(term: str, cik: int) -> None:
    result = resolve_company(COMPANIES, SecCompanyQuery(term=term))
    assert result.status == "RESOLVED"
    assert int(result.company.cik) == cik


@pytest.mark.parametrize(("term", "count"), [("XYZ", 2), ("42", 3), ("Fund 42", 2)])
def test_limit_cannot_hide_ambiguity(term: str, count: int) -> None:
    result = resolve_company(COMPANIES, SecCompanyQuery(term=term, limit=1))
    assert result.status == "AMBIGUOUS"
    assert result.candidates.total == count
    assert len(result.candidates.items) == 1


@pytest.mark.parametrize("term", ["examp", "unknown", "und 42"])
def test_partial_or_absent_matches_never_resolve(term: str) -> None:
    assert resolve_company(COMPANIES, SecCompanyQuery(term=term)).status == "NOT_FOUND"


def test_name_and_symbol_collision_and_ascii_symbol_boundary() -> None:
    rows = [[1, "Alpha", "SS", None], [2, "SS", "OTHER", None]]
    companies = group_listings(parse_company_directory({**DIRECTORY, "data": rows}))
    assert resolve_company(companies, SecCompanyQuery(term="ss")).status == "AMBIGUOUS"
    assert resolve_company(companies[:1], SecCompanyQuery(term="ß")).status == "NOT_FOUND"
