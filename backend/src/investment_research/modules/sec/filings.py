"""Browse one issuer by descending filing date and accession across overlapping files."""

from collections.abc import Iterator
from datetime import date

from investment_research.modules.sec import SecAccessError, SecMetadataReader
from investment_research.modules.sec.contracts import (
    SecFiling,
    SecFilingCursor,
    SecFilingPage,
    SecFilingQuery,
)
from investment_research.modules.sec.submissions import parse_historical_filings, parse_submissions


def iter_filing_batches(
    reader: SecMetadataReader, query: SecFilingQuery
) -> Iterator[tuple[SecFiling, ...]]:
    """Yield recent rows first, then at most one matching history file per advance."""
    for batch, _ in _batches_with_bounds(reader, query):
        yield batch


def _batches_with_bounds(
    reader: SecMetadataReader, query: SecFilingQuery
) -> Iterator[tuple[tuple[SecFiling, ...], date | None]]:
    """Pair each batch with the latest possible filing date still unread."""
    recent, files = parse_submissions(reader.submissions(query.cik), query.cik)
    upper = query.after.filing_date if query.after else query.filed_to
    pending = [
        file
        for file in files
        if (query.filed_from is None or file.filing_to >= query.filed_from)
        and (upper is None or file.filing_from <= upper)
    ]
    seen: dict[str, SecFiling] = {}

    def unique(rows: tuple[SecFiling, ...]) -> tuple[SecFiling, ...]:
        batch: list[SecFiling] = []
        for row in rows:
            previous = seen.get(row.accession_number)
            if previous is None:
                seen[row.accession_number] = row
                batch.append(row)
            elif previous != row:
                raise SecAccessError("Conflicting SEC filings for one accession")
        return tuple(batch)

    batch = unique(recent)
    for file in pending:
        yield batch, file.filing_to
        payload = reader.historical_submissions(file)
        batch = unique(parse_historical_filings(payload, file))
    yield batch, None


def _position(row: SecFiling | SecFilingCursor) -> tuple[date, str]:
    return row.filing_date, row.accession_number


def _matches(row: SecFiling, query: SecFilingQuery) -> bool:
    return (
        (not query.forms or row.form in query.forms)
        and (query.filed_from is None or row.filing_date >= query.filed_from)
        and (query.filed_to is None or row.filing_date <= query.filed_to)
        and (query.after is None or _position(row) < _position(query.after))
    )


def list_filings(reader: SecMetadataReader, query: SecFilingQuery) -> SecFilingPage:
    """Read enough to prove the page order and the existence of a next item."""
    candidates: list[SecFiling] = []
    for batch, unread_until in _batches_with_bounds(reader, query):
        candidates.extend(row for row in batch if _matches(row, query))
        candidates.sort(key=_position, reverse=True)
        del candidates[query.limit + 1 :]
        if len(candidates) <= query.limit:
            continue
        last = candidates[query.limit - 1]
        # An unseen filing on the boundary day can still outrank the last accession.
        if unread_until is None or unread_until < last.filing_date:
            return SecFilingPage(
                items=tuple(candidates[: query.limit]),
                next_cursor=SecFilingCursor(
                    cik=query.cik,
                    filing_date=last.filing_date,
                    accession_number=last.accession_number,
                    filter_fingerprint=query.filter_fingerprint,
                ),
            )
    return SecFilingPage(items=tuple(candidates))
