"""Deterministic matching over a single validated SEC directory snapshot."""

from enum import IntEnum

from investment_research.modules.sec.contracts import (
    AmbiguousIssuer,
    ResolvedIssuer,
    SecCompany,
    SecCompanyPage,
    SecCompanyQuery,
    SecResolution,
    UnknownIssuer,
    normalize_cik,
)


class _Rank(IntEnum):
    CIK = 0
    TICKER = 1
    NAME = 2
    TICKER_PREFIX = 3
    NAME_PREFIX = 4
    NAME_PART = 5


def _match(company: SecCompany, term: str, symbol: str | None, cik: str | None) -> _Rank | None:
    if company.cik == cik:
        return _Rank.CIK
    if symbol and any(item.ticker == symbol for item in company.listings):
        return _Rank.TICKER
    name = company.name.casefold()
    if name == term:
        return _Rank.NAME
    if symbol and any(item.ticker.startswith(symbol) for item in company.listings):
        return _Rank.TICKER_PREFIX
    if name.startswith(term):
        return _Rank.NAME_PREFIX
    if term in name:
        return _Rank.NAME_PART
    return None


def _ranked(
    companies: tuple[SecCompany, ...], query: SecCompanyQuery, *, exact: bool
) -> SecCompanyPage:
    term = query.term.casefold()
    symbol = query.term.upper() if query.term.isascii() else None
    try:
        cik = normalize_cik(query.term)
    except ValueError:
        cik = None
    matches = [
        (rank, company)
        for company in companies
        if (rank := _match(company, term, symbol, cik)) is not None
        and (not exact or rank <= _Rank.NAME)
    ]
    matches.sort(key=lambda pair: (pair[0], pair[1].name.casefold(), pair[1].cik))
    return SecCompanyPage(
        items=tuple(company for _, company in matches[: query.limit]), total=len(matches)
    )


def search_companies(companies: tuple[SecCompany, ...], query: SecCompanyQuery) -> SecCompanyPage:
    return _ranked(companies, query, exact=False)


def resolve_company(companies: tuple[SecCompany, ...], query: SecCompanyQuery) -> SecResolution:
    """Resolve only a single exact issuer across all match types, before truncation."""
    exact = _ranked(companies, query, exact=True)
    if exact.total == 0:
        return UnknownIssuer()
    if exact.total > 1:
        return AmbiguousIssuer(candidates=exact)
    return ResolvedIssuer(company=exact.items[0])
