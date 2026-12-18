"""Verify caller selections against issuer submissions and the current filing index."""

from contextlib import nullcontext
from datetime import date
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from investment_research.modules.sec import SecAccessError, SecHttpError, SecMetadataReader
from investment_research.modules.sec.application import SecFilingService, SecSelectionError
from investment_research.modules.sec.contracts import (
    SecDocumentSelection,
    SecFilingDocument,
    SecFilingQuery,
    SecFilingReference,
)
from investment_research.modules.sec.filing_index import parse_filing_index
from investment_research.modules.sec.submissions import parse_submissions
from tests.unit.test_sec_filing_index import FILING, FIRST, PRIMARY, SECOND, index, row
from tests.unit.test_sec_history import (
    CIK,
    DAY,
    ENTRY,
    FILE,
    LEGACY_FILE,
    batch,
    columns,
    legacy_columns,
    snapshot,
)

REFERENCE = SecFilingReference(
    cik=CIK, accession_number=FILING.accession_number, filing_date=FILING.filing_date
)
DOCS = parse_filing_index(FILING, index(PRIMARY, FIRST, SECOND))
SELECTION = SecDocumentSelection(
    cik=CIK,
    accession_number=FILING.accession_number,
    filing_date=FILING.filing_date,
    sequence=3,
    filename="letter.pdf",
    document_type="EX-99.2",
)


@pytest.fixture
def reader() -> Mock:
    source = Mock(spec=SecMetadataReader)
    source.operation.side_effect = lambda: nullcontext(source)
    recent = {**columns(1, 2026), "accessionNumber": [FILING.accession_number]}
    source.submissions.return_value = parse_submissions(
        {"cik": CIK, "filings": {"recent": recent, "files": [ENTRY]}}, CIK
    )
    source.filing_documents.return_value = DOCS
    return source


def test_browse_and_recheck_selected_exhibit(reader: Mock) -> None:
    service = SecFilingService(reader)
    page = service.list_filings(
        SecFilingQuery(cik="42", forms=("6-K",), filed_from=FILING.filing_date)
    )
    assert page.items == (FILING,)
    reader.filing_documents.assert_not_called()
    assert service.list_filing_documents(REFERENCE) == DOCS
    resolved = service.resolve_document(SELECTION)
    assert resolved.filing == FILING
    assert resolved.document == DOCS[2]
    assert resolved.document.description == "Q1 & outlook"
    assert reader.operation.call_count == 3
    assert reader.filing_documents.call_count == 2
    reader.filing_documents.assert_called_with(FILING)
    reader.historical_submissions.assert_not_called()
    reader.company_tickers.assert_not_called()


def test_batch_preserves_order_and_rechecks_the_whole_selection(reader: Mock) -> None:
    service = SecFilingService(reader)
    selections = tuple(
        SecDocumentSelection(
            **REFERENCE.model_dump(),
            sequence=doc.sequence,
            filename=doc.filename,
            document_type=doc.document_type,
        )
        for doc in reversed(DOCS)
    )
    result = service.resolve_documents(selections)
    assert tuple(item.document for item in result) == DOCS[::-1]
    assert all(item.filing == FILING for item in result)
    reader.operation.assert_called_once_with()
    reader.submissions.assert_called_once_with(CIK)
    reader.filing_documents.assert_called_once_with(FILING)

    # The last selection disappears between confirmations. No partial result is valid.
    reader.filing_documents.return_value = DOCS[:2]
    with pytest.raises(SecSelectionError):
        service.resolve_documents(selections[::-1])
    assert reader.filing_documents.call_count == 2


@pytest.mark.parametrize(
    "selections",
    [
        (),
        (SELECTION, SELECTION),
        (SELECTION, SELECTION.model_copy(update={"filename": "other.htm"})),
        (SELECTION, SELECTION.model_copy(update={"sequence": 4})),
        (SELECTION, SELECTION.model_copy(update={"filing_date": DAY})),
    ],
)
def test_invalid_batch_rejected_before_io(
    reader: Mock, selections: tuple[SecDocumentSelection, ...]
) -> None:
    with pytest.raises(SecSelectionError):
        SecFilingService(reader).resolve_documents(selections)
    reader.operation.assert_not_called()
    reader.submissions.assert_not_called()
    reader.filing_documents.assert_not_called()


def test_ambiguous_index_cannot_overwrite_a_document(reader: Mock) -> None:
    reader.filing_documents.return_value = (*DOCS, DOCS[-1])
    with pytest.raises(SecAccessError, match="Ambiguous"):
        SecFilingService(reader).resolve_documents((SELECTION,))


@pytest.mark.parametrize("doc", DOCS)
def test_primary_and_each_exhibit_resolve_independently(
    reader: Mock, doc: SecFilingDocument
) -> None:
    selection = SecDocumentSelection(
        **REFERENCE.model_dump(),
        sequence=doc.sequence,
        filename=doc.filename,
        document_type=doc.document_type,
    )
    assert SecFilingService(reader).resolve_document(selection).document == doc


def test_missing_primary_keeps_filing_visible_but_blocks_index_and_selection(reader: Mock) -> None:
    reader.submissions.return_value = parse_submissions(
        snapshot({**ENTRY, "filingFrom": "1999-03-01", "filingTo": "2000-03-01", "filingCount": 2}),
        CIK,
    )
    reader.historical_submissions.return_value = batch(legacy_columns(""), LEGACY_FILE)
    service = SecFilingService(reader)
    page = service.list_filings(SecFilingQuery(cik=CIK, forms=("10-K",)))
    available, missing = page.items
    assert available.is_selectable and not missing.is_selectable
    ref = SecFilingReference(
        cik=CIK, accession_number=missing.accession_number, filing_date=missing.filing_date
    )
    selection = SecDocumentSelection.model_validate({**SELECTION.model_dump(), **ref.model_dump()})
    with pytest.raises(SecSelectionError, match="no primary document"):
        service.list_filing_documents(ref)
    with pytest.raises(SecSelectionError, match="no primary document"):
        service.resolve_document(selection)
    reader.filing_documents.assert_not_called()


def test_historical_filing_uses_verified_row(reader: Mock) -> None:
    reader.submissions.return_value = parse_submissions(snapshot(ENTRY), CIK)
    reader.historical_submissions.return_value = batch(columns(2))
    accession = "0000000077-24-000002"
    historical = FILING.model_copy(update={"accession_number": accession, "filing_date": DAY})
    reader.filing_documents.return_value = tuple(
        doc.model_copy(update={"accession_number": accession}) for doc in DOCS
    )
    selection = SecDocumentSelection.model_validate(
        {**SELECTION.model_dump(), "accession_number": accession, "filing_date": DAY}
    )
    result = SecFilingService(reader).resolve_document(selection)
    assert result.filing == historical
    reader.historical_submissions.assert_called_once_with(FILE, generation=None)
    reader.filing_documents.assert_called_once_with(historical)


@pytest.mark.parametrize(
    "changes", [{"filing_date": date(2026, 3, 2)}, {"accession_number": "0000000077-26-000002"}]
)
def test_unconfirmed_filing_never_opens_index(reader: Mock, changes: dict[str, object]) -> None:
    ref = SecFilingReference.model_validate({**REFERENCE.model_dump(), **changes})
    with pytest.raises(SecSelectionError):
        SecFilingService(reader).list_filing_documents(ref)
    reader.filing_documents.assert_not_called()


def test_wrong_issuer_in_submissions(reader: Mock) -> None:
    ref = SecFilingReference.model_validate({**REFERENCE.model_dump(), "cik": "43"})
    with pytest.raises(SecAccessError):
        SecFilingService(reader).list_filing_documents(ref)
    reader.filing_documents.assert_not_called()


def test_conflicting_overlap_blocks_even_recent_match(reader: Mock) -> None:
    reader.submissions.return_value = parse_submissions(snapshot(ENTRY), CIK)
    reader.historical_submissions.return_value = batch(
        {**columns(1), "primaryDocument": ["other.htm"]}
    )
    ref = SecFilingReference(cik=CIK, accession_number="0000000077-24-000001", filing_date=DAY)
    with pytest.raises(SecAccessError, match="Conflicting"):
        SecFilingService(reader).list_filing_documents(ref)
    reader.filing_documents.assert_not_called()


@pytest.mark.parametrize(
    "changes", [{"sequence": 2}, {"filename": "release.htm"}, {"document_type": "EX-99.1"}]
)
def test_mixed_exhibit_identity_rejected(reader: Mock, changes: dict[str, object]) -> None:
    selection = SecDocumentSelection.model_validate({**SELECTION.model_dump(), **changes})
    with pytest.raises(SecSelectionError):
        SecFilingService(reader).resolve_document(selection)


@pytest.mark.parametrize(
    "changes", [{"cik": "0000000043"}, {"accession_number": "0000000077-26-000002"}]
)
def test_unrelated_index_row_rejected(reader: Mock, changes: dict[str, object]) -> None:
    reader.filing_documents.return_value = (*DOCS[:2], DOCS[2].model_copy(update=changes))
    with pytest.raises(SecAccessError):
        SecFilingService(reader).resolve_document(SELECTION)


def test_removed_exhibit_fails_recheck(reader: Mock) -> None:
    reader.filing_documents.side_effect = [DOCS, DOCS[:2]]
    service = SecFilingService(reader)
    assert service.list_filing_documents(REFERENCE) == DOCS
    with pytest.raises(SecSelectionError):
        service.resolve_document(SELECTION)


@pytest.mark.parametrize(("filename", "size"), [("letter.pdf", "0"), ("letter.txt", "53")])
def test_unsupported_document_remains_visible(reader: Mock, filename: str, size: str) -> None:
    reader.filing_documents.return_value = parse_filing_index(
        FILING, index(PRIMARY, row(3, filename, "EX-99.2", size=size))
    )
    service = SecFilingService(reader)
    assert not service.list_filing_documents(REFERENCE)[1].is_selectable
    selection = SecDocumentSelection.model_validate(
        {**SELECTION.model_dump(), "filename": filename}
    )
    with pytest.raises(SecSelectionError):
        service.resolve_document(selection)


def test_index_failure_is_not_an_invalid_selection(reader: Mock) -> None:
    reader.filing_documents.side_effect = SecHttpError(503)
    with pytest.raises(SecHttpError):
        SecFilingService(reader).resolve_document(SELECTION)


@pytest.mark.parametrize(
    "field", ["url", "workspace_id", "is_selectable", "primary_document", "archive_cik"]
)
def test_caller_cannot_supply_extra_metadata(field: str) -> None:
    with pytest.raises(ValidationError):
        value = "0000000043" if field == "archive_cik" else "untrusted"
        SecDocumentSelection.model_validate({**SELECTION.model_dump(), field: value})
