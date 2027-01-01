"""Prepare bounded original attribution context without provider or database calls."""

import re
from collections.abc import Mapping, Sequence
from hashlib import sha256
from uuid import UUID

from pydantic import ValidationError

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.evidence.application import ValidateGeneratedAnswerService
from investment_research.modules.evidence.contracts import (
    M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION,
    M1_5_SUPPORT_CONTEXT_CHARACTER_LIMIT,
    TEXT_BETWEEN_QUOTES_LIMIT,
    CanonicalEvidenceSource,
    ContextualStatementEvidence,
    ContextualStatementSupportInput,
    ContinuedTableContext,
    OriginalSupportContext,
    PrecedingQuoteContext,
    TableCellContext,
    ValidatedEvidenceReference,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.pdf_table_pairs import (
    TABLE_PAIR_TEXT_LIMIT,
    has_table_row,
    lines_above_row,
    names_columns,
)
from investment_research.modules.processing.pdf_table_units import has_table_number_rows
from investment_research.modules.processing.pdf_table_values import stated_rows
from investment_research.modules.processing.search_context import LINE_LIMIT

_PARAGRAPH_SEPARATOR = re.compile(r"\n[ \t]*\n")
_FORWARD_LOOKING_DISCLOSURE = re.compile(
    r"(?:^|(?<=[.!?]))\s*(?P<sentence>[^.!?]{1,120}?\s+(?:undertakes|assumes)\s+"
    r"no\s+obligation\s+to\s+update\s+(?:any\s+of\s+)?(?:these|its|the)\s+"
    r"forward[\s-]+looking\s+statements\b[^.!?]{0,320}[.!?])",
    re.IGNORECASE,
)
_ACCOUNTING_DISCLOSURE = re.compile(
    r"(?:^|(?<=[.!?]))\s*(?P<sentence>Further\s+information\s+(?:about|on|regarding)\s+"
    r"[\w.,&() -]{1,100}['\u2019]s\s+use\s+of\s+non[-\s]+GAAP\s+"
    r"(?:financial\s+)?measures\b[^.!?]{0,280}\b"
    r"(?:the\s+appendix|this\s+(?:report|presentation))\b[^.!?]{0,80}[.!?])",
    re.IGNORECASE,
)


def build_contextual_support_input(
    *,
    context: WorkspaceContext,
    retrieval_run_id: UUID,
    statement: str,
    references: Sequence[ValidatedEvidenceReference],
    sources: Mapping[UUID, CanonicalEvidenceSource | None],
) -> ContextualStatementSupportInput | None:
    """Pair eligible exact quotes with a bounded prefix of their own original block.

    Return no input when any source or reference is unavailable or ineligible. Typed input
    limits raise a content-free validation error before a caller can contact a provider.
    The prefix is attribution context, not an extracted or trusted company/date assertion.
    """

    evidence: list[ContextualStatementEvidence] = []
    for reference in references:
        source = sources.get(reference.retrieval_candidate_id)
        if (
            source is None
            or source.retrieval_candidate_id != reference.retrieval_candidate_id
            or not ValidateGeneratedAnswerService.is_source_eligible(
                context, retrieval_run_id, source
            )
            or not _matches_original_reference(reference, source)
        ):
            return None
        start, end = original_attribution_prefix_range(source.structure_block_text)
        evidence.append(
            ContextualStatementEvidence(
                reference=reference,
                attribution_context=OriginalSupportContext(
                    document_id=source.document_id,
                    document_version_id=source.document_version_id,
                    structure_block_id=source.structure_block_id,
                    start_character=start,
                    end_character=end,
                    text=source.structure_block_text[start:end],
                ),
            )
        )
    return ContextualStatementSupportInput(statement=statement, evidence=tuple(evidence))


def build_document_contextual_support_input(
    *,
    context: WorkspaceContext,
    retrieval_run_id: UUID,
    statement: str,
    references: Sequence[ValidatedEvidenceReference],
    sources: Mapping[UUID, CanonicalEvidenceSource | None],
) -> ContextualStatementSupportInput | None:
    """Use canonical opening ranges from the same workspace/version/processing run.

    Missing opening context does not fall back to another policy or a guessed report identity.
    The reader supplies an exact original range; final persistence reloads it independently.
    """

    evidence = []
    cited = []
    for reference in references:
        source = sources.get(reference.retrieval_candidate_id)
        if (
            source is None
            or source.retrieval_candidate_id != reference.retrieval_candidate_id
            or not ValidateGeneratedAnswerService.is_source_eligible(
                context, retrieval_run_id, source
            )
            or not _matches_document_reference(reference, source)
            or source.document_attribution_context is None
        ):
            return None
        attribution = OriginalSupportContext.model_validate(
            source.document_attribution_context.model_dump()
        )
        if (
            attribution.policy_version != M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION
            or attribution.workspace_id != context.workspace_id
            or attribution.processing_run_id != source.text_run_id
            or attribution.document_id != source.document_id
            or attribution.document_version_id != source.document_version_id
        ):
            return None
        transcript = next(
            (
                turn
                for turn in source.turns_for_block(reference.structure_block_id)
                if turn.contains(reference.start_character, reference.end_character)
            ),
            None,
        )
        cited.append(source)
        evidence.append(
            ContextualStatementEvidence(
                reference=reference,
                attribution_context=attribution,
                transcript_context=transcript,
                document_title=source.document_title,
                text_source_author=source.text_source_author,
                table_unit_header=(
                    source.table_unit_header
                    if source.table_unit_header
                    and (source.image_row or has_table_number_rows(reference.exact_text))
                    else None
                ),
                continued_table=_continued_table(reference, source, references, sources, statement),
                table_cell=_table_cell(reference, source),
                period_line=(
                    source.html_binding.periods.get(reference.structure_block_id)
                    if source.html_binding is not None
                    else None
                ),
                labels_below=_labels_below(reference, source, references, sources),
            )
        )
    plain = tuple(evidence)
    connected = tuple(
        item.model_copy(
            update={"preceding_quote": _preceding_quote(item.reference, source, references)}
        )
        for item, source in zip(plain, cited, strict=True)
    )
    try:
        return ContextualStatementSupportInput(statement=statement, evidence=connected)
    except ValidationError:
        # The connecting text is optional. It must not push a valid statement over the limit.
        return ContextualStatementSupportInput(statement=statement, evidence=plain)


def _preceding_quote(
    quote: ValidatedEvidenceReference,
    source: CanonicalEvidenceSource,
    references: Sequence[ValidatedEvidenceReference],
) -> PrecedingQuoteContext | None:
    """Connect a quote with the nearest cited one before it, if little original text is between."""

    if quote.source_locator_kind is SourceLocatorKind.PDF_IMAGE_REGION:
        return None
    before = [
        (each.end_character, index)
        for index, each in enumerate(references)
        if each.document_version_id == quote.document_version_id
        and each.structure_block_id == quote.structure_block_id
        and each.start_character < quote.start_character
    ]
    if not before:
        return None
    end, index = max(before)
    if not 0 <= quote.start_character - end <= TEXT_BETWEEN_QUOTES_LIMIT:
        return None
    text = _original_block_text(source, quote.structure_block_id)
    return PrecedingQuoteContext(
        evidence_index=index, text_between=text[end : quote.start_character]
    )


def _original_block_text(source: CanonicalEvidenceSource, block_id: UUID) -> str:
    """Return the text that the offsets of a checked reference count in."""

    if source.html_binding is not None:
        for member in source.html_binding.members:
            if member.block.id == block_id:
                return member.block.text
    return source.structure_block_text


def _table_cell(
    quote: ValidatedEvidenceReference, source: CanonicalEvidenceSource
) -> TableCellContext | None:
    """Return the labels that the original markup gives to a cited value."""

    table = source.html_binding.table if source.html_binding is not None else None
    value = table.values.get(quote.structure_block_id) if table is not None else None
    if table is None or value is None:
        return None
    return TableCellContext(
        table_title=table.title,
        unit=table.unit,
        section=value.section,
        row=value.row,
        columns=value.columns,
        value=value.shown,
    )


def _continued_table(
    row: ValidatedEvidenceReference,
    source: CanonicalEvidenceSource,
    references: Sequence[ValidatedEvidenceReference],
    sources: Mapping[UUID, CanonicalEvidenceSource | None],
    statement: str,
) -> ContinuedTableContext | None:
    """Mark a cited row only if the same statement also cites all of its column labels."""

    pair = source.table_pair
    if pair is None or source.html_binding is not None or row.start_character >= pair.rows_end:
        return None
    # Two neighboring quotes can share a row.
    own = [each for each in references if each.structure_block_id == row.structure_block_id]
    quoted = [
        each
        for each in pair.rows
        if each.start < row.end_character
        and each.end > row.start_character
        and _is_cited(source.structure_block_text, own, each.start, each.end)
    ]
    # Nobody can tell the columns of a quote without any assigned row.
    if not any(each.label and each.values for each in quoted):
        return None
    labels = [each for each in references if each.structure_block_id == pair.heading_block_id]
    heading = sources.get(labels[0].retrieval_candidate_id) if labels else None
    if (
        heading is None
        or heading.html_binding is not None
        or heading.processing_run_id != source.processing_run_id
        or heading.document_version_id != source.document_version_id
        or not 0 <= pair.label_start < pair.label_end <= len(heading.structure_block_text)
    ):
        return None
    text = heading.structure_block_text
    if not _is_cited(text, labels, pair.label_start, pair.label_end):
        return None
    unit = None
    # The check sees the unit only if the statement also cites it.
    if (
        pair.unit_start is not None
        and pair.unit_end is not None
        and _is_cited(text, labels, pair.unit_start, pair.unit_end)
    ):
        unit = " ".join(text[pair.unit_start : pair.unit_end].split())
    # A quote can begin with the heading of another table, so its own lines above the row count too.
    stated = [each for each in quoted if stated_rows([each], pair.columns, statement)] or quoted
    start = max(row.start_character, stated[-1].start)
    above = lines_above_row(source.structure_block_text, start, pair.rows)
    lines = "\n".join(filter(None, (pair.lines_between, above)))
    if len(lines) > TABLE_PAIR_TEXT_LIMIT:
        return None
    return ContinuedTableContext(
        label_structure_block_id=pair.heading_block_id,
        lines_between=lines,
        columns=pair.columns,
        unclear_rows=tuple(
            source.structure_block_text[each.start : each.end][:LINE_LIMIT]
            for each in quoted
            if not each.values
        ),
        assigned_values=stated_rows(quoted, pair.columns, statement),
        checked_columns=pair.checked_columns,
        unit=unit,
    )


def _is_cited(
    text: str, quotes: Sequence[ValidatedEvidenceReference], start: int, end: int
) -> bool:
    """Return whether quotes of one block cover a range. They may leave out only space."""

    covered = start
    for quote in sorted(quotes, key=lambda each: each.start_character):
        if text[covered : max(covered, quote.start_character)].strip():
            break
        covered = max(covered, quote.end_character)
    return not text[covered : max(covered, end)].strip()


def _labels_below(
    row: ValidatedEvidenceReference,
    source: CanonicalEvidenceSource,
    references: Sequence[ValidatedEvidenceReference],
    sources: Mapping[UUID, CanonicalEvidenceSource | None],
) -> tuple[int, ...]:
    """Find cited column labels that start after the rows of a quote and so never apply to them."""

    if source.block_ordinal is None or not has_table_row(row.exact_text):
        return ()
    end = (source.block_ordinal, row.end_character)
    found = []
    for index, each in enumerate(references):
        other = sources.get(each.retrieval_candidate_id)
        if (
            other is not None
            and other.block_ordinal is not None
            and other.processing_run_id == source.processing_run_id
            and other.document_version_id == source.document_version_id
            and (other.block_ordinal, each.start_character) >= end
            and names_columns(each.exact_text)
        ):
            found.append(index)
    return tuple(found)


def original_attribution_prefix_range(
    text: str, *, character_limit: int = M1_5_SUPPORT_CONTEXT_CHARACTER_LIMIT
) -> tuple[int, int]:
    """Select a bounded prefix by moving offsets, never by rewriting original text."""

    start = 0
    while start < len(text) and text[start].isspace():
        start += 1
    separator = _PARAGRAPH_SEPARATOR.search(text, start)
    end = min(
        len(text) if separator is None else separator.start(),
        start + character_limit,
    )
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def original_attribution_disclosure_range(
    text: str, *, character_limit: int
) -> tuple[int, int] | None:
    """Keep a complete original issuer disclosure when it fits the remaining budget."""

    endpos = min(len(text), 6_000)
    for pattern in (_FORWARD_LOOKING_DISCLOSURE, _ACCOUNTING_DISCLOSURE):
        match = pattern.search(text, endpos=endpos)
        if match is not None:
            start, end = match.span("sentence")
            if end - start <= character_limit:
                return start, end
    return None


def _matches_document_reference(
    reference: ValidatedEvidenceReference, source: CanonicalEvidenceSource
) -> bool:
    """Check packed citations against the actual member instead of the chunk's first block."""
    if source.source_locator_kind != SourceLocatorKind.HTML_BLOCK and source.html_binding is None:
        return _matches_original_reference(reference, source)
    binding = source.html_binding
    if binding is None or binding.source.text != source.chunk_text:
        return False
    for member in binding.members:
        block = member.block
        if block.id == reference.structure_block_id:
            return (
                block.workspace_id == source.workspace_id
                and block.document_version_id == source.document_version_id
                and block.processing_run_id == source.processing_run_id
                and reference.document_id == source.document_id
                and reference.document_version_id == source.document_version_id
                and reference.source_locator_kind
                == block.source_locator_kind
                == source.source_locator_kind
                and reference.page_number == block.page_number == source.page_number
                and 0 <= reference.start_character < reference.end_character <= len(block.text)
                and block.text[reference.start_character : reference.end_character]
                == reference.exact_text
                and sha256(reference.exact_text.encode()).hexdigest() == reference.text_sha256
            )
    return False


def _matches_original_reference(
    reference: ValidatedEvidenceReference,
    source: CanonicalEvidenceSource,
) -> bool:
    """Recheck identity, exact text, hash, and media-specific original coordinates."""

    if (
        source.structure_block_start_character < 0
        or source.structure_block_end_character - source.structure_block_start_character
        != len(source.structure_block_text)
    ):
        return False
    if (
        reference.document_id,
        reference.document_version_id,
        reference.structure_block_id,
        reference.source_locator_kind,
        reference.page_number,
    ) != (
        source.document_id,
        source.document_version_id,
        source.structure_block_id,
        source.source_locator_kind,
        source.page_number,
    ):
        return False
    if (
        not 0
        <= reference.start_character
        < reference.end_character
        <= len(source.structure_block_text)
    ):
        return False
    if (
        source.structure_block_text[reference.start_character : reference.end_character]
        != reference.exact_text
        or sha256(reference.exact_text.encode("utf-8")).hexdigest() != reference.text_sha256
    ):
        return False
    if source.source_locator_kind is SourceLocatorKind.TEXT_PASSAGE:
        return (
            reference.source_start_character
            == source.structure_block_start_character + reference.start_character
            and reference.source_end_character
            == source.structure_block_start_character + reference.end_character
        )
    return reference.source_start_character is None and reference.source_end_character is None
