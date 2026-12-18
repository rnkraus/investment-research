"""Shared validation for ordered selections before any EDGAR access."""

from investment_research.modules.sec.contracts import SecDocumentSelection, SecFilingReference


def group_selections(
    selections: tuple[SecDocumentSelection, ...],
) -> dict[SecFilingReference, tuple[int, ...]]:
    """Keep original positions even when filings are interleaved or share an accession."""
    if not selections:
        raise ValueError("Select at least one SEC document")

    groups: dict[SecFilingReference, list[int]] = {}
    references: dict[tuple[str, str], SecFilingReference] = {}
    sequences: set[tuple[SecFilingReference, int]] = set()
    filenames: set[tuple[SecFilingReference, str]] = set()
    for position, selection in enumerate(selections):
        reference = SecFilingReference(
            cik=selection.cik,
            accession_number=selection.accession_number,
            filing_date=selection.filing_date,
        )
        key = (reference.cik, reference.accession_number)
        if references.setdefault(key, reference) != reference:
            raise ValueError("Conflicting SEC filing dates")
        sequence = (reference, selection.sequence)
        filename = (reference, selection.filename)
        if sequence in sequences or filename in filenames:
            raise ValueError("Duplicate SEC document selection")
        sequences.add(sequence)
        filenames.add(filename)
        groups.setdefault(reference, []).append(position)
    return {reference: tuple(positions) for reference, positions in groups.items()}
