from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from investment_research.modules.sec.contracts import (
    SecFiling,
    SecFilingDocument,
    SecIssuerSubmissions,
)
from scripts.sec_annual import GROUPS, latest, winners


def test_select_before_cutoff_and_require_full_manifest() -> None:
    cutoff = datetime(2026, 1, 1, tzinfo=UTC)
    reader = Mock()
    filing = SecFiling(
        cik="0000000001",
        form="10-K",
        filing_date=cutoff.date(),
        acceptance_datetime=cutoff,
        accession_number="0000000001-26-000002",
        primary_document="a.htm",
    )
    earlier = filing.model_copy(update={"accession_number": "0000000001-26-000001"})
    future = filing.model_copy(update={"acceptance_datetime": cutoff + timedelta(days=1)})
    reader.submissions.return_value = SecIssuerSubmissions(
        filing.cik, (future, earlier, filing), ()
    )
    reader.filing_documents.return_value = (
        SecFilingDocument(
            cik=filing.cik,
            archive_cik=filing.cik,
            accession_number=filing.accession_number,
            sequence=1,
            filename="a.htm",
            document_type="10-K",
            size_bytes=23,
        ),
    )
    result = latest(reader, filing.cik, cutoff)
    assert result.filing == filing
    rows = {symbol: result for group in GROUPS for symbol in group}
    assert len(rows) == 20
    for group in GROUPS:
        rows[list(group)[-1]] = result.model_copy(
            update={"document": result.document.model_copy(update={"size_bytes": 44})}
        )
    assert winners(rows) == ["GS", "AIG", "SHEL", "AMZN"]
    rows.pop("C")
    with pytest.raises(ValueError, match="incomplete sample"):
        winners(rows)
    reader.filing_documents.return_value = ()
    with pytest.raises(ValueError):
        latest(reader, filing.cik, cutoff)


def test_primary_projection_rejects_mismatched_target() -> None:
    from investment_research.modules.sec import SecAccessError
    from scripts.sec_annual import _PrimaryIndex

    filing = SecFiling(
        cik="0000000001",
        form="10-K",
        filing_date=datetime(2026, 1, 1, tzinfo=UTC).date(),
        accession_number="0000000001-26-000002",
        primary_document="a.htm",
    )
    parser = _PrimaryIndex(filing)
    parser.href = "/Archives/edgar/data/1/000000000126000002/b.htm"
    with pytest.raises(SecAccessError):
        parser._document(["1", "", "a.htm", "10-K", "123"])
    parser.href = "/Archives/edgar/data/1/000000000126000002/a.htm"
    parser._document(["1", "", "a.htm", "10-K", "123"])
    assert parser.documents[1].size_bytes == 123
