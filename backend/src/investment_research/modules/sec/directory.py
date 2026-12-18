"""Decode SEC column-oriented directory responses before lookup or caching."""

from pydantic import ValidationError

from investment_research.modules.sec import SecAccessError
from investment_research.modules.sec.contracts import SecDirectoryEntry, SecIssuer, SecListing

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
    return tuple(entries)
