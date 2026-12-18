"""Read-only issuer and filing discovery for future API and MCP adapters."""

from investment_research.modules.sec import (
    SecAccessError,
    SecContinuationError,
    SecContinuationStore,
    SecMetadataReader,
    SecOperationBudgetError,
)
from investment_research.modules.sec.contracts import (
    SecCompany,
    SecCompanyPage,
    SecCompanyQuery,
    SecDocumentSelection,
    SecFiling,
    SecFilingDocument,
    SecFilingPage,
    SecFilingQuery,
    SecFilingReference,
    SecResolution,
    SecResolvedDocument,
)
from investment_research.modules.sec.directory import group_listings, parse_company_directory
from investment_research.modules.sec.filings import FilingScan, iter_filing_batches, scan_page
from investment_research.modules.sec.lookup import resolve_company, search_companies


class SecCompanyService:
    """Search public metadata only. The reader owns snapshot freshness and admission."""

    def __init__(self, reader: SecMetadataReader) -> None:
        self._reader = reader

    @staticmethod
    def _companies(reader: SecMetadataReader) -> tuple[SecCompany, ...]:
        return group_listings(parse_company_directory(reader.company_tickers()))

    def search_companies(self, query: SecCompanyQuery) -> SecCompanyPage:
        with self._reader.operation() as reader:
            return search_companies(self._companies(reader), query)

    def resolve_company(self, query: SecCompanyQuery) -> SecResolution:
        with self._reader.operation() as reader:
            return resolve_company(self._companies(reader), query)


class SecSelectionError(Exception):
    """The requested filing or selectable document could not be confirmed."""


class SecFilingService:
    """Resolve untrusted identifiers using public metadata only."""

    def __init__(
        self, reader: SecMetadataReader, *, continuations: SecContinuationStore | None = None
    ) -> None:
        self._reader = reader
        self._continuations = continuations

    def list_filings(self, query: SecFilingQuery) -> SecFilingPage:
        store = self._continuations
        scan = None
        try:
            with self._reader.operation() as reader:
                checkpoint = None
                if query.continuation_cursor is not None:
                    if store is None:
                        raise SecContinuationError("SEC search continuation unavailable")
                    checkpoint = store.load(query.continuation_cursor)
                scan = FilingScan(query, checkpoint)
                return scan_page(reader, scan)
        except SecOperationBudgetError as error:
            if store is None or scan is None or scan.interrupted is None:
                raise
            return SecFilingPage(
                items=scan.partial_items,
                status="incomplete",
                continuation_cursor=store.save(scan.interrupted),
                incomplete_reason=error.reason,
            )

    @staticmethod
    def _index(
        reader: SecMetadataReader, reference: SecFilingReference
    ) -> tuple[SecFiling, tuple[SecFilingDocument, ...]]:
        query = SecFilingQuery(
            cik=reference.cik,
            filed_from=reference.filing_date,
            filed_to=reference.filing_date,
        )
        # Exhaust overlapping files so conflicting rows fail before index access.
        filing = None
        for batch in iter_filing_batches(reader, query):
            for row in batch:
                if (
                    row.accession_number == reference.accession_number
                    and row.filing_date == reference.filing_date
                ):
                    filing = row
        if filing is None:
            raise SecSelectionError("SEC filing not found")
        if not filing.is_selectable:
            raise SecSelectionError("SEC filing has no primary document")

        documents = reader.filing_documents(filing)
        if any(
            doc.cik != filing.cik or doc.accession_number != filing.accession_number
            for doc in documents
        ):
            raise SecAccessError("SEC index does not belong to filing")
        return filing, documents

    def list_filing_documents(self, reference: SecFilingReference) -> tuple[SecFilingDocument, ...]:
        with self._reader.operation() as reader:
            return self._index(reader, reference)[1]

    def resolve_document(self, selection: SecDocumentSelection) -> SecResolvedDocument:
        return self.resolve_documents((selection,))[0]

    def resolve_documents(
        self, selections: tuple[SecDocumentSelection, ...]
    ) -> tuple[SecResolvedDocument, ...]:
        """Revalidate each filing once and return only a completely verified selection."""
        if not selections:
            raise SecSelectionError("Select at least one SEC document")

        # Reject ambiguous requests before spending any of the shared operation budget.
        groups: dict[SecFilingReference, list[SecDocumentSelection]] = {}
        references: dict[tuple[str, str], SecFilingReference] = {}
        sequences: set[tuple[SecFilingReference, int]] = set()
        filenames: set[tuple[SecFilingReference, str]] = set()
        for selection in selections:
            reference = SecFilingReference(
                cik=selection.cik,
                accession_number=selection.accession_number,
                filing_date=selection.filing_date,
            )
            key = (reference.cik, reference.accession_number)
            if references.setdefault(key, reference) != reference:
                raise SecSelectionError("Conflicting SEC filing dates")
            sequence = (reference, selection.sequence)
            filename = (reference, selection.filename)
            if sequence in sequences or filename in filenames:
                raise SecSelectionError("Duplicate SEC document selection")
            sequences.add(sequence)
            filenames.add(filename)
            groups.setdefault(reference, []).append(selection)

        resolved: dict[SecDocumentSelection, SecResolvedDocument] = {}
        with self._reader.operation() as reader:
            for reference, group in groups.items():
                filing, documents = self._index(reader, reference)
                by_sequence = {doc.sequence: doc for doc in documents}
                if len(by_sequence) != len(documents):
                    raise SecAccessError("Ambiguous SEC document sequence")
                for selection in group:
                    document = by_sequence.get(selection.sequence)
                    if (
                        document is None
                        or document.filename != selection.filename
                        or document.document_type != selection.document_type
                        or not document.is_selectable
                    ):
                        raise SecSelectionError("SEC document unavailable or unsupported")
                    resolved[selection] = SecResolvedDocument(filing=filing, document=document)
            return tuple(resolved[selection] for selection in selections)
