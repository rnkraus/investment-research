"""Browse one issuer by descending filing date and accession across overlapping files."""

from collections.abc import Iterator
from datetime import date
from hashlib import sha256

from investment_research.modules.sec import (
    SecAccessError,
    SecContinuationError,
    SecMetadataReader,
    SecOperationBudgetError,
)
from investment_research.modules.sec.contracts import (
    SecFiling,
    SecFilingCheckpoint,
    SecFilingCursor,
    SecFilingPage,
    SecFilingQuery,
)
from investment_research.modules.sec.submissions import parse_historical_filings, parse_submissions


def iter_filing_batches(
    reader: SecMetadataReader, query: SecFilingQuery
) -> Iterator[tuple[SecFiling, ...]]:
    """Yield recent rows first, then at most one matching history file per advance."""
    for batch, _ in FilingScan(query).batches(reader):
        yield batch


def _digest(row: SecFiling) -> str:
    return sha256(row.model_dump_json().encode()).hexdigest()


class FilingScan:
    """One traversal. A checkpoint always points at the first unread history file."""

    def __init__(self, query: SecFilingQuery, checkpoint: SecFilingCheckpoint | None = None):
        self.query = query
        self.candidates: list[SecFiling] = []
        self.seen: dict[str, str] = {}
        self.interrupted: SecFilingCheckpoint | None = None
        self._checkpoint = checkpoint
        if checkpoint is None:
            if query.continuation_cursor is not None:
                raise SecContinuationError("Missing SEC search state")
            return
        if (
            query.continuation_cursor is None
            or query.filter_fingerprint != checkpoint.query.filter_fingerprint
            or query.limit != checkpoint.query.limit
        ):
            raise SecContinuationError("SEC continuation does not match search filters")
        # Restore the original exclusive page boundary, never a caller-provided position.
        self.query = checkpoint.query
        self.seen = checkpoint.seen.copy()
        self.candidates = list(checkpoint.candidates)

    def _unique(self, rows: tuple[SecFiling, ...]) -> tuple[SecFiling, ...]:
        batch: list[SecFiling] = []
        for row in rows:
            digest = _digest(row)
            previous = self.seen.get(row.accession_number)
            if previous is None:
                self.seen[row.accession_number] = digest
                batch.append(row)
            elif previous != digest:
                raise SecAccessError("Conflicting SEC filings for one accession")
        return tuple(batch)

    def batches(
        self, reader: SecMetadataReader
    ) -> Iterator[tuple[tuple[SecFiling, ...], date | None]]:
        query = self.query
        recent, files = parse_submissions(reader.submissions(query.cik), query.cik)
        upper = query.after.filing_date if query.after else query.filed_to
        pending = [
            file
            for file in files
            if (query.filed_from is None or file.filing_to >= query.filed_from)
            and (upper is None or file.filing_from <= upper)
        ]
        snapshot = sha256()
        for record in (*recent, *files):
            snapshot.update(record.model_dump_json().encode())
            snapshot.update(b"\n")

        start = 0
        if self._checkpoint is not None:
            start = self._checkpoint.next_file
            if self._checkpoint.snapshot_digest != snapshot.hexdigest() or start >= len(pending):
                raise SecContinuationError("SEC submissions changed. Restart the search.")
            batch: tuple[SecFiling, ...] = ()
        else:
            batch = self._unique(recent)
        for offset in range(start, len(pending)):
            file = pending[offset]
            yield batch, file.filing_to
            try:
                payload = reader.historical_submissions(file)
            except SecOperationBudgetError:
                # A second interruption at the same offset must not mint endless tokens.
                if self._checkpoint is None or offset > start:
                    self.interrupted = SecFilingCheckpoint(
                        version="sec-scan-v1",
                        query=query,
                        snapshot_digest=snapshot.hexdigest(),
                        next_file=offset,
                        candidates=tuple(self.candidates),
                        seen=self.seen,
                    )
                raise
            batch = self._unique(parse_historical_filings(payload, file))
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
    return scan_page(reader, FilingScan(query))


def scan_page(reader: SecMetadataReader, scan: FilingScan) -> SecFilingPage:
    query = scan.query
    candidates = scan.candidates
    for batch, unread_until in scan.batches(reader):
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
                status="more_available",
                next_cursor=SecFilingCursor(
                    cik=query.cik,
                    filing_date=last.filing_date,
                    accession_number=last.accession_number,
                    filter_fingerprint=query.filter_fingerprint,
                ),
            )
    return SecFilingPage(items=tuple(candidates))
