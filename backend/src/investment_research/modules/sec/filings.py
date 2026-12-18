"""Read one issuer's submissions incrementally, before filtering and pagination."""

from collections.abc import Iterator

from investment_research.modules.sec import SecAccessError, SecMetadataReader
from investment_research.modules.sec.contracts import SecFiling, SecFilingQuery
from investment_research.modules.sec.submissions import parse_historical_filings, parse_submissions


def iter_filing_batches(
    reader: SecMetadataReader, query: SecFilingQuery
) -> Iterator[tuple[SecFiling, ...]]:
    """Yield recent rows first, then at most one matching history file per advance."""
    recent, files = parse_submissions(reader.submissions(query.cik), query.cik)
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

    yield unique(recent)
    for file in files:
        if query.filed_from and file.filing_to < query.filed_from:
            continue
        if query.filed_to and file.filing_from > query.filed_to:
            continue
        payload = reader.historical_submissions(file)
        yield unique(parse_historical_filings(payload, file))
