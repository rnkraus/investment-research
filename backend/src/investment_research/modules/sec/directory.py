"""Decode SEC column-oriented directory responses before lookup or caching."""

from pydantic import ValidationError

from investment_research.modules.sec import SecAccessError
from investment_research.modules.sec.contracts import (
    SecCompany,
    SecDirectoryEntry,
    SecIssuer,
    SecListing,
)

_REQUIRED = ("cik", "name", "ticker", "exchange")


def parse_company_directory(payload: dict[str, object]) -> tuple[SecDirectoryEntry, ...]:
    """Preserve all listings or reject the response without exposing provider values."""
    fields = payload.get("fields")
    rows = payload.get("data")
    if (
        not isinstance(fields, list)
        or not all(isinstance(field, str) and field.strip() for field in fields)
        or len(set(fields)) != len(fields)
        or not set(_REQUIRED).issubset(fields)
        or not isinstance(rows, list)
        or not rows
    ):
        raise SecAccessError("Invalid SEC directory structure")

    cik, name, ticker, exchange = (fields.index(field) for field in _REQUIRED)
    entries: list[SecDirectoryEntry] = []
    names: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, list) or len(row) != len(fields):
            raise SecAccessError("Invalid SEC directory row width")
        try:
            entries.append(
                SecDirectoryEntry(
                    issuer=SecIssuer.model_validate({"cik": row[cik], "name": row[name]}),
                    listing=SecListing(ticker=row[ticker], exchange=row[exchange]),
                )
            )
        except ValidationError:
            raise SecAccessError("Invalid SEC directory entry") from None
        issuer = entries[-1].issuer
        key = issuer.name.casefold()
        if names.setdefault(issuer.cik, key) != key:
            raise SecAccessError("Conflicting issuer names for one SEC CIK")
    return tuple(entries)


def group_listings(entries: tuple[SecDirectoryEntry, ...]) -> tuple[SecCompany, ...]:
    """Group a validated snapshot by CIK without conflating similar names or tickers."""
    names: dict[str, str] = {}
    listings: dict[str, set[SecListing]] = {}
    for entry in entries:
        cik, name = entry.issuer.cik, entry.issuer.name
        names[cik] = min(names.get(cik, name), name)
        listings.setdefault(cik, set()).add(entry.listing)
    return tuple(
        SecCompany(
            cik=cik,
            name=names[cik],
            listings=tuple(
                sorted(listings[cik], key=lambda item: (item.ticker, item.exchange or ""))
            ),
        )
        for cik in sorted(listings)
    )
