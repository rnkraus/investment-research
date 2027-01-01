"""Typed application contracts for canonical server-side evidence validation."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from typing import Final, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from investment_research.modules.documents.domain import (
    PAGE_LOCATORS,
    DocumentCategory,
    DocumentLifecycleState,
    DocumentTitle,
    SourceAuthorName,
    SourceLocatorKind,
    SourceUsername,
)
from investment_research.modules.evidence.domain import (
    ConfigurationVersion,
    EvidenceSpan,
    ValidationReason,
    ValidationRule,
    validate_html_locator,
)
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.processing.domain import ProcessingState, StructureBlock
from investment_research.modules.processing.html_periods import HTML_PERIOD_LINE_LIMIT
from investment_research.modules.processing.html_tables import HtmlTable
from investment_research.modules.processing.pdf_table_pairs import (
    TABLE_PAIR_TEXT_LIMIT,
    PdfTablePair,
)
from investment_research.modules.processing.pdf_table_units import PdfTableUnitHeader
from investment_research.modules.processing.transcript_context import TranscriptSourceContext
from investment_research.modules.research.citable_unit_contracts import CitableUnitError
from investment_research.modules.research.contracts import (
    M1_5_STATEMENT_EVIDENCE_LIMIT,
    M1_STATEMENT_EVIDENCE_LIMIT,
    CanonicalCandidateSource,
    UnvalidatedEvidenceReference,
)
from investment_research.modules.research.domain import CoverageStatus, QuestionText, StatementText
from investment_research.modules.search.contracts import M1_CONTEXT_CHARACTER_LIMIT
from investment_research.modules.search.domain import (
    RetrievalFilters,
    RetrievalMode,
    RetrievalOrigin,
)


class ImmutableEvidenceContract(BaseModel):
    """Reject unknown fields and preserve validated application boundary values."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class EvidenceValidationProfile(ImmutableEvidenceContract):
    """Versioned application-selected evidence-validation behavior."""

    validation_config_version: ConfigurationVersion


class StatementSupportInput(ImmutableEvidenceContract):
    """Bounded canonical text supplied to one semantic-support evaluation."""

    statement: StatementText
    evidence_texts: tuple[str, ...] = Field(
        min_length=1,
        max_length=M1_STATEMENT_EVIDENCE_LIMIT,
    )

    @field_validator("statement")
    @classmethod
    def require_visible_statement(cls, value: str) -> str:
        """Reject whitespace-only statements before provider evaluation."""

        if not value.strip():
            raise ValueError("support statement must contain a non-whitespace character")
        return value

    @field_validator("evidence_texts")
    @classmethod
    def require_bounded_visible_evidence(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Reject empty or oversized evidence before it reaches a model provider."""

        if any(not evidence_text.strip() for evidence_text in value):
            raise ValueError("support evidence must contain a non-whitespace character")
        if sum(len(evidence_text) for evidence_text in value) > M1_CONTEXT_CHARACTER_LIMIT:
            raise ValueError("support evidence exceeds the M1 context character limit")
        return value


class StatementSupportDecision(ImmutableEvidenceContract):
    """Typed provider decision that grants no citation or publication authority."""

    supported: bool


class StatementSupportJudgment(ImmutableEvidenceContract):
    """One support decision and an optional non-serialized explanation."""

    decision: StatementSupportDecision
    diagnostic_reason: str | None = Field(
        default=None, min_length=1, max_length=500, exclude=True, repr=False
    )


class StatementSupportResult(StatementSupportJudgment):
    """One judgment and usage for the corresponding provider request."""

    usage: ProviderUsage


FULFILLMENT_VALIDATION: Final = "m1-5-document-attribution-batch-fulfillment-v1-gpt-6-luna"


class QuestionFulfillment(ImmutableEvidenceContract):
    """Separate relevance of the supported answer from support for individual facts."""

    model_config = ConfigDict(strict=True, hide_input_in_errors=True)
    status: Literal["complete", "partial", "none"]
    reason: str = Field(min_length=1, max_length=500, repr=False)

    @field_validator("reason")
    @classmethod
    def require_reason(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("missing fulfillment summary")
        return value


class StatementSupportBatchResult(ImmutableEvidenceContract):
    """Judgments keyed by answer statement ordinal with one aggregate provider receipt."""

    judgments: dict[int, StatementSupportJudgment]
    fulfillment: QuestionFulfillment | None = Field(default=None, exclude=True, repr=False)
    usage: ProviderUsage


MAX_CITATION_WHITESPACE = 128


class EvidenceSpanAdjacency(ImmutableEvidenceContract):
    """Source-order metadata for grouping citations without including uncited text."""

    processing_run_id: UUID
    block_ordinal: int = Field(ge=0)
    starts_block: bool
    ends_block: bool
    following_whitespace: str = Field(max_length=MAX_CITATION_WHITESPACE)

    @field_validator("following_whitespace")
    @classmethod
    def require_only_whitespace(cls, value: str) -> str:
        if value and not value.isspace():
            raise ValueError("citation separator must contain only whitespace")
        return value


class CanonicalEvidenceSpanSource(ImmutableEvidenceContract):
    """Canonical state needed to authorize one persisted citation span."""

    span: EvidenceSpan
    document_id: UUID
    document_title: DocumentTitle
    author_name: SourceAuthorName | None = None
    username: SourceUsername | None = None
    published_at: AwareDatetime | None = None
    document_lifecycle_state: DocumentLifecycleState
    document_current_version_id: UUID | None
    linked_to_streamed_answer: bool
    structure_block: StructureBlock | None = None


class ResolvedEvidenceSpan(ImmutableEvidenceContract):
    """Authorized citation location safe for transport-layer mapping."""

    span: EvidenceSpan
    document_id: UUID
    document_title: DocumentTitle
    author_name: SourceAuthorName | None = None
    username: SourceUsername | None = None
    published_at: AwareDatetime | None = None
    adjacency: EvidenceSpanAdjacency | None = None


M1_5_SUPPORT_CONTEXT_CHARACTER_LIMIT = 800
PDF_ATTRIBUTION_BLOCK_LIMIT = 3
M1_5_SUPPORT_CONTEXT_POLICY_VERSION: Final = "m1-5-same-block-attribution-v1"
M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION: Final = "m1-5-document-opening-attribution-v4"
TEXT_BETWEEN_QUOTES_LIMIT: Final = 300


class OriginalSupportRange(ImmutableEvidenceContract):
    """One visible, bounded exact range anchored in an original block."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    structure_block_id: UUID
    start_character: int = Field(ge=0)
    end_character: int = Field(gt=0)
    text: str = Field(min_length=1, max_length=M1_5_SUPPORT_CONTEXT_CHARACTER_LIMIT, repr=False)

    @model_validator(mode="after")
    def require_exact_visible_range(self) -> Self:
        """Keep unchanged, visible original text with length-matching offsets."""

        if self.end_character - self.start_character != len(self.text) or not self.text.strip():
            raise ValueError("support context must contain visible text matching its range")
        return self


class OriginalSupportContext(OriginalSupportRange):
    """Scoped original ranges for attribution under one context policy."""

    policy_version: Literal[
        "m1-5-same-block-attribution-v1", "m1-5-document-opening-attribution-v4"
    ] = M1_5_SUPPORT_CONTEXT_POLICY_VERSION
    workspace_id: UUID | None = None
    processing_run_id: UUID | None = None
    document_id: UUID
    document_version_id: UUID
    additional_ranges: tuple[OriginalSupportRange, ...] = Field(
        default=(), max_length=PDF_ATTRIBUTION_BLOCK_LIMIT - 1
    )

    @property
    def support_text(self) -> str:
        return "\n\n".join((self.text, *(item.text for item in self.additional_ranges)))

    @property
    def structure_block_ids(self) -> tuple[UUID, ...]:
        return (
            self.structure_block_id,
            *(item.structure_block_id for item in self.additional_ranges),
        )

    @model_validator(mode="after")
    def require_scoped_bounded_context(self) -> Self:
        if self.policy_version == M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION and (
            self.workspace_id is None or self.processing_run_id is None
        ):
            raise ValueError("document attribution requires workspace and processing identity")
        if self.additional_ranges:
            if self.policy_version != M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION:
                raise ValueError("same-block attribution accepts only one range")
            if len(set(self.structure_block_ids)) != len(self.structure_block_ids):
                raise ValueError("document attribution ranges require distinct original blocks")
            if len(self.support_text) > M1_5_SUPPORT_CONTEXT_CHARACTER_LIMIT:
                raise ValueError("document attribution exceeds the context character limit")
        return self


@dataclass(frozen=True, slots=True)
class BoundMember:
    """One verified whole block, with its location inside a selected candidate."""

    ordinal: int
    start: int
    block: StructureBlock = field(repr=False)
    transcript_contexts: tuple[TranscriptSourceContext, ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        if any(turn.end_character > len(self.block.text) for turn in self.transcript_contexts):
            raise ValueError("transcript turn exceeds its original member")


@dataclass(frozen=True, slots=True)
class BoundCandidate:
    source: CanonicalCandidateSource = field(repr=False)
    members: tuple[BoundMember, ...] = field(repr=False)
    original_sha256: str | None = None
    # The labels of the values in the table that this passage belongs to.
    table: HtmlTable | None = field(default=None, repr=False)
    # Paragraphs without a year, with the line above that names their period.
    periods: Mapping[UUID, str] = field(default_factory=dict, repr=False)

    def replay(self, proposal: UnvalidatedEvidenceReference) -> ValidatedEvidenceReference:
        """Translate exactly one contained chunk interval into a block-local interval."""
        left, right = proposal.start_character, proposal.end_character
        if (
            proposal.retrieval_candidate_id != self.source.retrieval_candidate_id
            or not 0 <= left < right <= len(self.source.text)
            or self.source.text[left:right] != proposal.exact_text
            or not proposal.exact_text.strip()
        ):
            raise CitableUnitError("invalid candidate quote")
        for member in self.members:
            block = member.block
            start, end = left - member.start, right - member.start
            if not 0 <= start < end <= len(block.text):
                continue
            if block.text[start:end] != proposal.exact_text:
                raise CitableUnitError("invalid block quote")
            pasted = block.source_locator_kind == SourceLocatorKind.TEXT_PASSAGE
            return ValidatedEvidenceReference(
                retrieval_candidate_id=proposal.retrieval_candidate_id,
                document_id=self.source.document_id,
                document_version_id=block.document_version_id,
                structure_block_id=block.id,
                source_locator_kind=block.source_locator_kind,
                page_number=block.page_number,
                source_start_character=block.start_character + start if pasted else None,
                source_end_character=block.start_character + end if pasted else None,
                start_character=start,
                end_character=end,
                exact_text=proposal.exact_text,
                text_sha256=sha256(proposal.exact_text.encode()).hexdigest(),
            )
        raise CitableUnitError("quote crosses a source boundary")


@dataclass(frozen=True, slots=True)
class ImageRowSource:
    """What the canonical reader found for a passage that was read from an image."""

    # The active run of the text layer. It names the document and proves that it is searchable.
    text_run_id: UUID
    unit_header: str | None = field(default=None, repr=False)


class CanonicalEvidenceSource(ImmutableEvidenceContract):
    """Scoped canonical state needed to revalidate one retrieved candidate."""

    workspace_id: UUID
    retrieval_candidate_id: UUID
    retrieval_run_id: UUID
    retrieval_selector_config_version: ConfigurationVersion | None = None
    origin: RetrievalOrigin
    selection_rank: int | None = Field(default=None, ge=1)
    chunk_id: UUID
    chunk_text: str = Field(min_length=1, max_length=100_000)
    html_binding: BoundCandidate | None = Field(default=None, exclude=True, repr=False)
    image_row: ImageRowSource | None = Field(default=None, exclude=True, repr=False)
    # The owner's own name for the document. Models and rules use the original title instead.
    shown_title: DocumentTitle | None = Field(default=None, exclude=True, repr=False)
    chunk_set_is_active: bool
    chunk_set_lexical_config_version: ConfigurationVersion
    processing_state: ProcessingState
    processing_lexical_config_version: ConfigurationVersion
    processing_embedding_config_version: ConfigurationVersion
    processing_dense_index_config_version: ConfigurationVersion
    processing_run_id: UUID | None = None
    document_attribution_context: OriginalSupportContext | None = None
    transcript_contexts: tuple[TranscriptSourceContext, ...] = ()
    table_unit_header: PdfTableUnitHeader | None = Field(default=None, repr=False)
    table_pair: PdfTablePair | None = Field(default=None, repr=False)
    # The place of a PDF passage in its document. It is only read together with table pairs.
    block_ordinal: int | None = Field(default=None, ge=0)
    document_id: UUID
    document_lifecycle_state: DocumentLifecycleState
    document_current_version_id: UUID | None
    document_version_id: UUID
    document_title: DocumentTitle | None = None
    document_category: DocumentCategory | None = None
    text_source_author: SourceAuthorName | None = Field(default=None, repr=False)
    version_published_at: AwareDatetime | None = None
    version_available_at: AwareDatetime | None
    version_captured_at: AwareDatetime
    structure_block_id: UUID
    source_locator_kind: SourceLocatorKind
    page_number: int | None = Field(default=None, ge=1)
    structure_block_text: str = Field(min_length=1, max_length=100_000)
    structure_block_start_character: int = Field(ge=0)
    structure_block_end_character: int = Field(gt=0)
    retrieval_filters: RetrievalFilters
    retrieval_mode: RetrievalMode
    retrieval_lexical_config_version: ConfigurationVersion
    retrieval_embedding_config_version: ConfigurationVersion | None = None
    retrieval_dense_index_config_version: ConfigurationVersion | None = None

    @property
    def text_run_id(self) -> UUID | None:
        """Return the run whose opening blocks name the document."""
        return self.processing_run_id if self.image_row is None else self.image_row.text_run_id

    def turns_for_block(self, block_id: UUID) -> tuple[TranscriptSourceContext, ...]:
        """Evidence references use offsets relative to their original block."""
        if self.html_binding is None:
            return self.transcript_contexts if block_id == self.structure_block_id else ()
        return next(
            (m.transcript_contexts for m in self.html_binding.members if m.block.id == block_id),
            (),
        )

    def candidate_turns(self) -> tuple[TranscriptSourceContext, ...]:
        """Generation addresses the joined candidate, including its separators."""
        if self.html_binding is None:
            return self.transcript_contexts
        return tuple(
            turn.model_copy(
                update={
                    "start_character": member.start + turn.start_character,
                    "end_character": member.start + turn.end_character,
                }
            )
            for member in self.html_binding.members
            for turn in member.transcript_contexts
        )

    @field_validator("chunk_text", "structure_block_text")
    @classmethod
    def require_visible_source_text(cls, value: str) -> str:
        """Reject whitespace-only canonical source text without rewriting it."""

        if not value.strip():
            raise ValueError("canonical source text must contain a non-whitespace character")
        return value

    @field_validator("version_published_at", "version_available_at", "version_captured_at")
    @classmethod
    def normalize_source_times(cls, value: datetime | None) -> datetime | None:
        """Normalize canonical eligibility timestamps to UTC."""

        return None if value is None else value.astimezone(UTC)

    @model_validator(mode="after")
    def require_media_appropriate_source_range(self) -> Self:
        """Require one valid block locator before evidence validation can use it."""

        if self.structure_block_end_character <= self.structure_block_start_character:
            raise ValueError("structure block source range must be ordered")
        if self.structure_block_end_character - self.structure_block_start_character != len(
            self.structure_block_text
        ):
            raise ValueError("structure block source range must match its text length")
        if any(
            turn.end_character > len(self.structure_block_text) for turn in self.transcript_contexts
        ):
            raise ValueError("transcript context must be within its original block")
        if self.source_locator_kind in PAGE_LOCATORS:
            if self.page_number is None:
                raise ValueError(f"{self.source_locator_kind} evidence source requires page_number")
        elif self.page_number is not None:
            raise ValueError(
                f"{self.source_locator_kind} evidence source must not define page_number"
            )
        return self


class ValidationFinding(ImmutableEvidenceContract):
    """One answer- or statement-level server-side rule result."""

    rule: ValidationRule
    statement_ordinal: int | None = Field(default=None, ge=0)
    passed: bool
    reason: ValidationReason | None = None
    support_reason: str | None = Field(
        default=None, min_length=1, max_length=500, exclude=True, repr=False
    )

    @model_validator(mode="after")
    def require_reason_only_for_failure(self) -> Self:
        """Require a safe reason for failures and omit one for passing rules."""

        if self.passed and self.reason is not None:
            raise ValueError("passing validation must not define reason")
        if not self.passed and self.reason is None:
            raise ValueError("failed validation requires reason")
        if self.support_reason is not None and (
            self.passed or self.rule is not ValidationRule.STATEMENT_SUPPORT
        ):
            raise ValueError("support explanation requires a failed statement support check")
        return self


class ValidatedEvidenceReference(ImmutableEvidenceContract):
    """Exact source identity proven against canonical state."""

    retrieval_candidate_id: UUID
    document_id: UUID
    document_version_id: UUID
    structure_block_id: UUID
    source_locator_kind: SourceLocatorKind
    page_number: int | None = Field(default=None, ge=1)
    source_start_character: int | None = Field(default=None, ge=0)
    source_end_character: int | None = Field(default=None, gt=0)
    start_character: int = Field(ge=0)
    end_character: int = Field(gt=0)
    exact_text: str = Field(min_length=1, max_length=50_000)
    text_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def require_matching_reference_length(self) -> Self:
        """Keep the canonical text range and exact text length aligned."""

        if self.end_character <= self.start_character:
            raise ValueError("end_character must be greater than start_character")
        if self.end_character - self.start_character != len(self.exact_text):
            raise ValueError("validated offsets must match exact_text length")
        if self.source_locator_kind in PAGE_LOCATORS:
            if self.page_number is None:
                raise ValueError(f"{self.source_locator_kind} reference requires page_number")
            if self.source_start_character is not None or self.source_end_character is not None:
                raise ValueError(
                    f"{self.source_locator_kind} reference must not define text-passage offsets"
                )
        elif self.source_locator_kind is SourceLocatorKind.HTML_BLOCK:
            validate_html_locator(
                self.page_number, self.source_start_character, self.source_end_character
            )
        else:
            if self.page_number is not None:
                raise ValueError("TEXT_PASSAGE reference must not define page_number")
            if self.source_start_character is None or self.source_end_character is None:
                raise ValueError("TEXT_PASSAGE reference requires source offsets")
            if self.source_end_character <= self.source_start_character:
                raise ValueError("source_end_character must follow source_start_character")
            if self.source_end_character - self.source_start_character != len(self.exact_text):
                raise ValueError("text-passage source offsets must match exact_text length")
        return self


class ContinuedTableContext(ImmutableEvidenceContract):
    """Tell the evidence check which cited passage holds the column labels of a cited row."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    label_structure_block_id: UUID
    lines_between: str = Field(max_length=TABLE_PAIR_TEXT_LIMIT, repr=False)
    columns: tuple[str, ...] = Field(min_length=1, repr=False)
    unclear_rows: tuple[str, ...] = Field(default=(), repr=False)
    assigned_values: tuple[str, ...] = Field(default=(), repr=False)
    # The printed positions on both pages agree and decided the column of every assigned value.
    checked_columns: bool = False
    # The cited unit at the head of the same table. It needs checked columns.
    unit: PdfTableUnitHeader | None = Field(
        default=None, repr=False, exclude_if=lambda unit: unit is None
    )

    @model_validator(mode="after")
    def require_checked_columns_for_a_unit(self) -> Self:
        if self.unit is not None and not self.checked_columns:
            raise ValueError("a unit of an earlier page needs checked columns")
        return self

    @property
    def character_count(self) -> int:
        texts = (self.lines_between, *self.columns, *self.unclear_rows, *self.assigned_values)
        return sum(map(len, texts)) + len(self.unit or "")


class TableCellContext(ImmutableEvidenceContract):
    """Give the evidence check the labels of a cited SEC table cell, read from its markup."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    table_title: str = Field(default="", repr=False)
    unit: str | None = Field(default=None, repr=False)
    section: str | None = Field(default=None, repr=False)
    row: str = Field(min_length=1, repr=False)
    columns: tuple[str, ...] = Field(default=(), repr=False)
    value: str = Field(min_length=1, repr=False)

    @property
    def character_count(self) -> int:
        texts = (self.table_title, self.unit or "", self.section or "", self.row, self.value)
        return sum(map(len, (*texts, *self.columns)))


class PrecedingQuoteContext(ImmutableEvidenceContract):
    """Tell the evidence check which cited quote comes shortly before this one in the original."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    evidence_index: int = Field(ge=0, lt=M1_5_STATEMENT_EVIDENCE_LIMIT)
    text_between: str = Field(max_length=TEXT_BETWEEN_QUOTES_LIMIT, repr=False)


class ContextualStatementEvidence(ImmutableEvidenceContract):
    """Pair a citation with context under an explicitly versioned original-source policy."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    reference: ValidatedEvidenceReference
    document_title: DocumentTitle | None = Field(default=None, repr=False)
    attribution_context: OriginalSupportContext
    transcript_context: TranscriptSourceContext | None = None
    table_unit_header: PdfTableUnitHeader | None = Field(default=None, repr=False)
    continued_table: ContinuedTableContext | None = Field(
        default=None, repr=False, exclude_if=lambda context: context is None
    )
    table_cell: TableCellContext | None = Field(
        default=None, repr=False, exclude_if=lambda context: context is None
    )
    period_line: str | None = Field(
        default=None,
        min_length=1,
        max_length=HTML_PERIOD_LINE_LIMIT,
        repr=False,
        exclude_if=lambda line: line is None,
    )
    preceding_quote: PrecedingQuoteContext | None = Field(
        default=None, repr=False, exclude_if=lambda context: context is None
    )
    # Positions of cited quotes with column labels that stand below the rows of this quote.
    labels_below: tuple[int, ...] = Field(default=(), exclude_if=lambda positions: not positions)
    text_source_author: SourceAuthorName | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def require_same_original_source(self) -> Self:
        """Do not attach one document's header to another document's quote."""

        reference = self.reference
        context = self.attribution_context
        if (
            reference.document_id,
            reference.document_version_id,
        ) != (context.document_id, context.document_version_id):
            raise ValueError("support context must belong to the cited original version")
        if context.policy_version == M1_5_SUPPORT_CONTEXT_POLICY_VERSION and (
            reference.structure_block_id != context.structure_block_id
        ):
            raise ValueError("same-block support context must belong to the cited original block")
        if self.document_title is not None and (
            context.policy_version != M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION
        ):
            raise ValueError("archive title requires same-document attribution")
        if self.transcript_context is not None and (
            context.policy_version != M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION
            or not self.transcript_context.contains(
                reference.start_character, reference.end_character
            )
        ):
            raise ValueError("transcript context must contain the complete cited excerpt")
        if self.table_unit_header is not None and (
            context.policy_version != M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION
            or reference.source_locator_kind not in PAGE_LOCATORS
        ):
            raise ValueError("table unit context requires a cited PDF page")
        if self.continued_table is not None and (
            context.policy_version != M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION
            or reference.source_locator_kind is not SourceLocatorKind.PDF_PAGE
        ):
            raise ValueError("continued table context requires a cited PDF page")
        if self.table_cell is not None and (
            context.policy_version != M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION
            or reference.source_locator_kind is not SourceLocatorKind.HTML_BLOCK
        ):
            raise ValueError("table cell context requires a cited SEC table cell")
        if self.period_line is not None and (
            context.policy_version != M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION
            or reference.source_locator_kind is not SourceLocatorKind.HTML_BLOCK
        ):
            raise ValueError("a period line requires a cited SEC paragraph")
        if self.preceding_quote is not None and (
            context.policy_version != M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION
            or reference.source_locator_kind is SourceLocatorKind.PDF_IMAGE_REGION
        ):
            raise ValueError("preceding quote context requires original document text")
        if self.text_source_author is not None and (
            context.policy_version != M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION
            or reference.source_locator_kind is not SourceLocatorKind.TEXT_PASSAGE
        ):
            raise ValueError("source author context requires a cited text passage")
        return self


class ContextualStatementSupportInput(ImmutableEvidenceContract):
    """Prepared M1.5 input whose context cannot replace exact cited factual evidence."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    statement: StatementText
    observation_question: QuestionText | None = Field(default=None, repr=False)
    fulfillment_question: QuestionText | None = Field(
        default=None, repr=False, exclude_if=lambda question: question is None
    )
    evidence: tuple[ContextualStatementEvidence, ...] = Field(
        min_length=1, max_length=M1_5_STATEMENT_EVIDENCE_LIMIT
    )

    @model_validator(mode="after")
    def require_bounded_unique_evidence(self) -> Self:
        """Retain the M1 total text bound and distinct original citation locations."""

        if not self.statement.strip():
            raise ValueError("support statement must contain a non-whitespace character")
        if self.fulfillment_question is not None and not self.fulfillment_question.strip():
            raise ValueError("fulfillment question must contain visible text")
        if self.observation_question is not None and not self.observation_question.strip():
            raise ValueError("observation question must contain a non-whitespace character")
        if any(not item.reference.exact_text.strip() for item in self.evidence):
            raise ValueError("contextual support evidence must contain visible quote text")
        if len({item.attribution_context.policy_version for item in self.evidence}) != 1:
            raise ValueError("contextual support input must use one context policy")
        if (
            sum(
                len(item.reference.exact_text)
                + len(item.attribution_context.support_text)
                + len(item.table_unit_header or "")
                + (item.continued_table.character_count if item.continued_table else 0)
                + (item.table_cell.character_count if item.table_cell else 0)
                + len(item.period_line or "")
                + len(item.preceding_quote.text_between if item.preceding_quote else "")
                + (
                    item.transcript_context.context_character_count
                    if item.transcript_context is not None
                    else 0
                )
                for item in self.evidence
            )
            > M1_CONTEXT_CHARACTER_LIMIT
        ):
            raise ValueError("contextual support input exceeds the M1 context character limit")
        keys = tuple(
            (
                item.reference.document_version_id,
                item.reference.structure_block_id,
                item.reference.start_character,
                item.reference.end_character,
            )
            for item in self.evidence
        )
        if len(keys) != len(set(keys)):
            raise ValueError("contextual support evidence must have distinct original ranges")
        cited = {
            (item.reference.document_version_id, item.reference.structure_block_id)
            for item in self.evidence
        }
        if any(
            item.continued_table is not None
            and (item.reference.document_version_id, item.continued_table.label_structure_block_id)
            not in cited
            for item in self.evidence
        ):
            raise ValueError("a continued table requires its column labels among the citations")
        for position, item in enumerate(self.evidence):
            if any(
                not 0 <= below < len(self.evidence)
                or below == position
                or self.evidence[below].reference.document_version_id
                != item.reference.document_version_id
                for below in item.labels_below
            ):
                raise ValueError("labels below a row must be cited from the same original version")
        for item in self.evidence:
            if (near := item.preceding_quote) is None:
                continue
            earlier = (
                self.evidence[near.evidence_index].reference
                if near.evidence_index < len(self.evidence)
                else None
            )
            if (
                earlier is None
                or earlier.document_version_id != item.reference.document_version_id
                or earlier.structure_block_id != item.reference.structure_block_id
                or earlier.end_character + len(near.text_between) != item.reference.start_character
            ):
                raise ValueError("a preceding quote must be cited from the same original block")
        return self


class ValidatedStatementProposal(ImmutableEvidenceContract):
    """One generated statement accepted with all of its canonical evidence."""

    ordinal: int = Field(ge=0)
    text: StatementText
    evidence: tuple[ValidatedEvidenceReference, ...] = Field(
        min_length=1, max_length=M1_5_STATEMENT_EVIDENCE_LIMIT
    )

    @field_validator("evidence")
    @classmethod
    def require_unique_evidence(
        cls,
        value: tuple[ValidatedEvidenceReference, ...],
    ) -> tuple[ValidatedEvidenceReference, ...]:
        """Reject duplicate canonical spans before persistence constraints are reached."""

        keys = tuple(
            (
                reference.document_version_id,
                reference.structure_block_id,
                reference.start_character,
                reference.end_character,
            )
            for reference in value
        )
        if len(keys) != len(set(keys)):
            raise ValueError("validated statement evidence must be unique")
        return value


class EvidenceValidationDecision(ImmutableEvidenceContract):
    """Safe result of validating a complete generated answer proposal."""

    accepted: bool
    coverage_status: CoverageStatus | None
    statements: tuple[ValidatedStatementProposal, ...] = Field(max_length=50)
    findings: tuple[ValidationFinding, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def require_consistent_decision(self) -> Self:
        """Prevent failed or insufficient decisions from exposing accepted statements."""

        all_rules_passed = all(finding.passed for finding in self.findings)
        if self.accepted != all_rules_passed:
            raise ValueError("accepted must match the complete validation result")
        if not self.accepted:
            if self.coverage_status is not None or self.statements:
                raise ValueError("rejected validation must not expose answer content")
            return self
        if self.coverage_status is None:
            raise ValueError("accepted validation requires coverage_status")
        if self.coverage_status is CoverageStatus.INSUFFICIENT:
            if self.statements:
                raise ValueError("insufficient validation must not expose statements")
        elif not self.statements:
            raise ValueError("answered validation requires at least one statement")
        return self
