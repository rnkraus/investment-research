"""Versioned HTTP and stream contracts for the M0.0 API surface."""

from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from investment_research.modules.documents.company_assignment import CompanySelection
from investment_research.modules.documents.contracts import (
    MAX_PASTED_TEXT_CHARACTERS,
    CatalogProcessingState,
    DocumentListCursor,
    DocumentListEntry,
    DocumentProcessingSnapshot,
)
from investment_research.modules.documents.deletion_contracts import (
    DOCUMENT_DELETION_LIMIT,
    DeleteDocumentsCommand,
    DocumentDeletionState,
)
from investment_research.modules.documents.domain import (
    DocumentCategory,
    SourceAttributionScope,
    SourceAuthorName,
    SourceUsername,
    StoredMediaType,
)
from investment_research.modules.documents.publication import PublicationDateBounds
from investment_research.modules.evidence.contracts import EvidenceSpanAdjacency
from investment_research.modules.evidence.domain import ValidationRule
from investment_research.modules.operations.domain import ResearchUsageSummary
from investment_research.modules.processing.version_status import VersionStatus
from investment_research.modules.research.chat_context import ChatContext
from investment_research.modules.research.contracts import (
    DEFAULT_RESEARCH_MODEL,
    M1_5_STATEMENT_EVIDENCE_LIMIT,
    AnswerGenerationSource,
    FinalContextRank,
    PointwiseMinimumScore,
    QueryDecompositionSelection,
    ResearchContextSummary,
    ResearchModel,
    ResearchOutputMode,
    ResearchProgressStage,
    ResearchPromptExport,
)
from investment_research.modules.research.conversations import (
    CONVERSATION_TURN_LIMIT,
    ConversationTurnState,
)
from investment_research.modules.research.domain import TemporalMode
from investment_research.modules.research.follow_up import ResearchScope
from investment_research.modules.research.spelling import MAX_SPELLING_EDITS, QuestionSpellingEdit
from investment_research.modules.search.contracts import (
    M1_CONTEXT_CHARACTER_LIMIT,
    LexicalSearchStrategy,
)
from investment_research.modules.search.limits import MAX_CONTEXT_CHUNKS

TrimmedTitle = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
]
LanguageCode = Annotated[
    str,
    StringConstraints(pattern=r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$"),
]
RESEARCH_QUESTION_LIMIT = 2_000
Question = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=RESEARCH_QUESTION_LIMIT)
]
SafeMessage = Annotated[str, StringConstraints(min_length=1, max_length=500)]


class StrictContract(BaseModel):
    """Reject unknown fields and prevent mutation after validation."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ErrorCode(StrEnum):
    """Stable public error categories without internal details."""

    INVALID_REQUEST = "INVALID_REQUEST"
    NOT_FOUND = "NOT_FOUND"
    CONFLICT = "CONFLICT"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    UNSUPPORTED_MEDIA_TYPE = "UNSUPPORTED_MEDIA_TYPE"
    PROCESSING_FAILED = "PROCESSING_FAILED"
    EVIDENCE_VALIDATION_FAILED = "EVIDENCE_VALIDATION_FAILED"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    RESEARCH_CONTEXT_LIMIT = "RESEARCH_CONTEXT_LIMIT"
    CLARIFICATION_REQUIRED = "CLARIFICATION_REQUIRED"
    CONVERSATION_STALE = "CONVERSATION_STALE"
    CONVERSATION_BUSY = "CONVERSATION_BUSY"
    CONVERSATION_TURN_LIMIT = "CONVERSATION_TURN_LIMIT"
    SUBMISSION_KEY_REUSED = "SUBMISSION_KEY_REUSED"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class ErrorDetail(StrictContract):
    """Safe machine-readable error detail."""

    code: ErrorCode
    message: SafeMessage
    request_id: UUID | None = None


class ErrorResponse(StrictContract):
    """Envelope used by non-streaming API failures."""

    error: ErrorDetail


class DocumentMetadataInput(StrictContract):
    """Validated metadata fields submitted alongside an uploaded document."""

    title: TrimmedTitle
    company_selection: CompanySelection | None = None
    language: LanguageCode = "en"
    document_type: DocumentCategory = DocumentCategory.EARNINGS_BRIEF
    author_name: SourceAuthorName | None = None
    username: SourceUsername | None = None
    published_at: AwareDatetime | None = None
    available_at: AwareDatetime | None = None


class PastedTextDocumentInput(DocumentMetadataInput):
    """Bounded JSON body for one immutable English pasted-text original."""

    language: Literal["en"] = "en"
    text: Annotated[str, StringConstraints(max_length=MAX_PASTED_TEXT_CHARACTERS)]


class DocumentAccepted(StrictContract):
    """Identifiers returned after immutable capture has been accepted."""

    document_id: UUID
    document_version_id: UUID
    processing_run_id: UUID
    state: Literal["CAPTURED"] = "CAPTURED"
    processing_status_url: str


class ProcessingRunResult(DocumentProcessingSnapshot):
    """Safe processing status visible to the owning workspace."""

    error_summary: SafeMessage | None = None


class DocumentCatalogQuery(StrictContract, PublicationDateBounds, SourceAttributionScope):
    """Public pagination parameters; workspace scope is never client supplied."""

    page_size: int = Field(default=20, ge=1, le=100)
    document_type: DocumentCategory | None = None
    media_type: StoredMediaType | None = None
    processing_state: CatalogProcessingState | None = None
    include_processing_versions: bool = False
    version_status: VersionStatus | None = None
    after_created_at: AwareDatetime | None = None
    after_document_id: UUID | None = None

    @model_validator(mode="after")
    def require_complete_cursor(self) -> Self:
        """A continuation position needs both its timestamp and tie-breaking UUID."""

        if (self.after_created_at is None) != (self.after_document_id is None):
            raise ValueError("both continuation fields must be supplied together")
        return self


class DocumentCategoryInput(StrictContract):
    """Owner-supplied classification for an existing document."""

    document_type: DocumentCategory


class DocumentCategoryResult(DocumentCategoryInput):
    """The saved category of the requested active document."""

    document_id: UUID


class DocumentNameInput(StrictContract):
    """An own name for a document. Null restores the original title."""

    title: Annotated[TrimmedTitle, StringConstraints(pattern=r"^[^\x00-\x1f\x7f]+$")] | None


class DocumentNameResult(StrictContract):
    """The title that the archive now shows for the document."""

    document_id: UUID
    title: TrimmedTitle


class DocumentCatalogEntry(DocumentListEntry):
    """Current metadata with a safe status snapshot and authorized original route."""

    processing: ProcessingRunResult | None
    original_url: str | None
    html_chat_enabled: Literal[True] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def require_safe_original_url(self) -> Self:
        if self.html_chat_enabled and self.media_type != "text/html":
            raise ValueError("only HTML documents may advertise HTML chat")
        if (self.media_type == "text/html") != (self.original_url is None):
            raise ValueError("only HTML documents must omit the original URL")
        return self


class DocumentCatalogPage(StrictContract):
    """One bounded archive page; statuses are snapshots, not retrieval authorization."""

    items: tuple[DocumentCatalogEntry, ...] = Field(max_length=100)
    next_cursor: DocumentListCursor | None = None
    html_filter_enabled: bool = Field(default=False, exclude_if=lambda enabled: not enabled)


class DocumentDeletionInput(DeleteDocumentsCommand):
    """Explicit confirmation of permanent source and dependent-answer deletion."""

    confirm_permanent: Literal[True] = Field(
        description=(
            "Permanently delete selected sources and their affected stored answers; no restore"
        )
    )

    @field_validator("confirm_permanent", mode="before")
    @classmethod
    def require_explicit_confirmation(cls, value: object) -> bool:
        if value is not True:
            raise ValueError("permanent deletion requires explicit confirmation")
        return True


class DocumentDeletionResult(StrictContract):
    """Scoped content-free status, never a source or provider locator."""

    document_id: UUID
    state: DocumentDeletionState
    requested_at: AwareDatetime
    completed_at: AwareDatetime | None
    status_url: str


class DocumentDeletionsAccepted(StrictContract):
    """Committed snapshots; publication failures may be retried with the same explicit IDs."""

    items: tuple[DocumentDeletionResult, ...] = Field(
        min_length=1, max_length=DOCUMENT_DELETION_LIMIT
    )
    dispatch_pending_document_ids: tuple[UUID, ...] = Field(
        max_length=DOCUMENT_DELETION_LIMIT,
        description="IDs whose publication failed in this attempt; not a durable worker status",
    )


class ResearchRequestContext(StrictContract, PublicationDateBounds, SourceAttributionScope):
    """Explicit archive filters supplied with a research question."""

    document_ids: tuple[UUID, ...] = Field(default=(), max_length=100)
    focus_document_ids: tuple[UUID, ...] | None = Field(default=None, max_length=3)

    @model_validator(mode="after")
    def require_focus_scope(self) -> Self:
        ids = self.focus_document_ids or ()
        if len(set(ids)) != len(ids) or (
            self.document_ids and not set(ids).issubset(self.document_ids)
        ):
            raise ValueError("invalid focus selection")
        return self

    temporal_mode: TemporalMode = TemporalMode.CURRENT
    cutoff_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def require_temporal_cutoff(self) -> Self:
        """Reject ambiguous combinations before they reach application services."""

        if self.temporal_mode is TemporalMode.CURRENT and self.cutoff_at is not None:
            raise ValueError("CURRENT temporal mode must not define cutoff_at")
        if self.temporal_mode is not TemporalMode.CURRENT and self.cutoff_at is None:
            raise ValueError("historical temporal mode requires cutoff_at")
        return self

    def research_scope(self) -> ResearchScope:
        return ResearchScope(
            **{**self.model_dump(), "focus_document_ids": self.focus_document_ids or ()}
        )

    @field_validator("document_ids")
    @classmethod
    def unique_documents(cls, value: tuple[UUID, ...]) -> tuple[UUID, ...]:
        if len(set(value)) != len(value):
            raise ValueError("duplicate document identifiers")
        return value


class ResearchConversationInput(StrictContract):
    """Optional chat placement of one research request.

    Send a new random ``submission_key`` per intended turn and reuse it only to retry that
    turn. Omit ``conversation_id`` to start a chat; the server assigns its identifier. Set
    ``expected_ordinal`` to the number of turns the client has seen, so a changed history is
    rejected instead of silently extended.
    """

    submission_key: UUID
    reset_context: bool = False
    ai_assisted: bool = Field(
        default=False,
        strict=True,
        description="Allow one billed rewrite of an eligible ambiguous follow-up on submission.",
    )
    preview_token: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    conversation_id: UUID | None = None
    expected_ordinal: int = Field(default=0, ge=0, le=CONVERSATION_TURN_LIMIT)


class ResearchRequestInput(StrictContract, QueryDecompositionSelection):
    """Question and explicit context accepted by the research endpoint."""

    question: Question
    context: ResearchRequestContext = Field(default_factory=ResearchRequestContext)
    generation_model: ResearchModel = DEFAULT_RESEARCH_MODEL
    support_model: ResearchModel = DEFAULT_RESEARCH_MODEL
    rerank_with_luna: bool = False
    luna_strategy: Literal["listwise", "pointwise"] | None = None
    pointwise_min_score: PointwiseMinimumScore | None = None
    lexical_strategy: LexicalSearchStrategy | None = None
    mode: ResearchOutputMode = Field(
        default=ResearchOutputMode.ANSWER,
        description=(
            "answer streams a validated answer; prompt_export and sources_only stop after the "
            "shared research context and never generate or validate an answer"
        ),
    )
    incognito_context: ChatContext | None = Field(default=None, repr=False)
    incognito: bool = Field(
        default=False, strict=True, description="Do not store question or answer text."
    )
    conversation: ResearchConversationInput | None = Field(
        default=None,
        description=(
            "Absent for a standalone request; present to start a chat or add a turn to one"
        ),
    )

    @model_validator(mode="after")
    def require_luna_for_strategy(self) -> Self:
        if self.incognito_context and (
            not self.incognito or self.mode is not ResearchOutputMode.ANSWER
        ):
            raise ValueError("temporary history requires an incognito answer")
        if self.incognito and self.conversation is not None:
            raise ValueError("incognito research cannot be saved to a conversation")
        if self.pointwise_min_score is not None and self.luna_strategy != "pointwise":
            raise ValueError("A minimum score requires Luna pointwise")
        if self.luna_strategy is not None and not self.rerank_with_luna:
            raise ValueError("A Luna strategy requires Luna reranking")
        return self


class QuestionSpellingInput(StrictContract):
    """Preserve the exact question so suggestion offsets align with its text."""

    question: str = Field(strict=True, min_length=1, max_length=RESEARCH_QUESTION_LIMIT)


class QuestionSpellingSuggestion(StrictContract):
    """Ordered, non-overlapping edits for a single question."""

    edits: tuple[QuestionSpellingEdit, ...] = Field(max_length=MAX_SPELLING_EDITS)


class ResearchModelOptions(StrictContract):
    """Models genuinely available in the active API runtime."""

    provider_enabled: bool
    generation_models: tuple[ResearchModel, ...]
    support_models: tuple[ResearchModel, ...]
    query_decomposition_enabled: bool = False
    automatic_query_decomposition_enabled: bool = False
    luna_reranking_enabled: bool = False
    luna_monthly_used: int | None = None
    luna_monthly_limit: int | None = None


class EvidenceRelationship(StrEnum):
    """How a source span relates to an answer statement."""

    SUPPORTS = "SUPPORTS"
    CONFLICTS = "CONFLICTS"


class EvidencePdfPageLocator(StrictContract):
    """Physical one-based page inside an immutable PDF original."""

    kind: Literal["PDF_PAGE"] = "PDF_PAGE"
    page: int = Field(ge=1)


class EvidencePdfImageRegionLocator(StrictContract):
    """Part of an image on one PDF page. The quote is a machine reading of that image."""

    kind: Literal["PDF_IMAGE_REGION"] = "PDF_IMAGE_REGION"
    page: int = Field(ge=1)


class EvidenceTextPassageLocator(StrictContract):
    """Absolute Python-code-point range inside an immutable plain-text original."""

    kind: Literal["TEXT_PASSAGE"] = "TEXT_PASSAGE"
    start_character: int = Field(ge=0)
    end_character: int = Field(gt=0)

    @model_validator(mode="after")
    def require_ordered_source_range(self) -> Self:
        """Ensure the absolute source range is non-empty and ordered."""

        if self.end_character <= self.start_character:
            raise ValueError("end_character must be greater than start_character")
        return self


class EvidenceHtmlBlockLocator(StrictContract):
    """The enclosing span carries the code-point range within this immutable block."""

    kind: Literal["HTML_BLOCK"] = "HTML_BLOCK"
    structure_block_id: UUID


EvidenceSourceLocator = Annotated[
    EvidencePdfPageLocator
    | EvidencePdfImageRegionLocator
    | EvidenceTextPassageLocator
    | EvidenceHtmlBlockLocator,
    Field(discriminator="kind"),
]


class PdfPageRegion(StrictContract):
    """Fractions of the displayed page from its top left."""

    left: float = Field(ge=0, le=1)
    top: float = Field(ge=0, le=1)
    right: float = Field(ge=0, le=1)
    bottom: float = Field(ge=0, le=1)


class PdfPageImage(StrictContract):
    """One page image. Regions exist only if the passage was found exactly once."""

    page: int = Field(ge=1)
    width: int = Field(ge=1)
    height: int = Field(ge=1)
    passage: Literal["LOCATED", "NOT_FOUND", "AMBIGUOUS"]
    regions: tuple[PdfPageRegion, ...]
    png_base64: str


class EvidencePageViewResult(StrictContract):
    """Optional reading aid. Keep the original PDF unless the state is READY."""

    evidence_span_id: UUID
    state: Literal["READY", "PENDING", "UNAVAILABLE"]
    image: PdfPageImage | None = None


class EvidenceSpanResult(StrictContract):
    """Exact source location returned for an authorized citation."""

    evidence_span_id: UUID
    document_id: UUID
    document_version_id: UUID
    document_title: TrimmedTitle
    author_name: SourceAuthorName | None = None
    username: SourceUsername | None = None
    published_at: AwareDatetime | None = None
    start_character: int = Field(ge=0)
    end_character: int = Field(gt=0)
    exact_text: Annotated[str, StringConstraints(min_length=1)]
    text_sha256: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
    locator: EvidenceSourceLocator
    viewer_url: str
    adjacency: EvidenceSpanAdjacency | None = None

    @model_validator(mode="after")
    def require_ordered_character_range(self) -> EvidenceSpanResult:
        """Ensure the end offset follows the start offset."""

        if self.end_character <= self.start_character:
            raise ValueError("end_character must be greater than start_character")
        if isinstance(
            self.locator, EvidenceHtmlBlockLocator
        ) and self.end_character - self.start_character != len(self.exact_text):
            raise ValueError("HTML_BLOCK range must match exact_text length")
        return self


class StreamEventBase(StrictContract):
    """Fields carried by every research stream event."""

    schema_version: Literal["1.0"] = "1.0"
    research_request_id: UUID


class ResearchProgressEvent(StreamEventBase):
    """Progress emitted before validated answer content exists."""

    event: Literal["research.progress"] = "research.progress"
    stage: ResearchProgressStage


class ContextPassage(AnswerGenerationSource):
    """Client-only provenance, excluded from provider inputs."""

    scope: Literal["focus", "supplementary"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )


class ResearchContextEvent(StreamEventBase):
    """Ordered canonical passages selected for generation, not validated answer evidence."""

    event: Literal["research.context"] = "research.context"
    sources: tuple[ContextPassage, ...] = Field(max_length=MAX_CONTEXT_CHUNKS, repr=False)

    @field_validator("sources")
    @classmethod
    def require_bounded_unique_sources(
        cls, sources: tuple[AnswerGenerationSource, ...]
    ) -> tuple[AnswerGenerationSource, ...]:
        if sum(len(source.text) for source in sources) > M1_CONTEXT_CHARACTER_LIMIT:
            raise ValueError("selected context exceeds the character limit")
        for identifiers in (
            [source.retrieval_candidate_id for source in sources],
            [source.chunk_id for source in sources],
        ):
            if len(identifiers) != len(set(identifiers)):
                raise ValueError("selected context sources must be unique")
        return sources


class AnswerStatementEvent(StreamEventBase):
    """One validated answer statement safe for rendering."""

    event: Literal["answer.statement"] = "answer.statement"
    statement_id: UUID
    order: int = Field(ge=0)
    text: Annotated[str, StringConstraints(min_length=1)]


class AnswerCitationEvent(StreamEventBase):
    """One validated relationship between a statement and evidence."""

    event: Literal["answer.citation"] = "answer.citation"
    sec_source: UUID | Literal["incognito"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    statement_id: UUID
    evidence_span_id: UUID
    relationship: EvidenceRelationship
    display_order: int = Field(ge=0)
    retrieval_rank: FinalContextRank | None = Field(
        default=None,
        description="One-based position in this request's final generation context",
        exclude_if=lambda value: value is None,
    )


class CoverageStatus(StrEnum):
    """Evidence coverage reported after validation."""

    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    INSUFFICIENT = "INSUFFICIENT"
    CONFLICTING = "CONFLICTING"


class AnswerInsufficientEvent(StreamEventBase):
    """Terminal event when eligible archive evidence is insufficient."""

    event: Literal["answer.insufficient"] = "answer.insufficient"
    coverage: Literal[CoverageStatus.INSUFFICIENT] = CoverageStatus.INSUFFICIENT
    message: SafeMessage
    provider_usage: ResearchUsageSummary | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class RejectedEvidenceRange(StrictContract):
    """A range in this request's already disclosed source context, not a citation."""

    retrieval_candidate_id: UUID
    start_character: int = Field(ge=0)
    end_character: int = Field(gt=0)

    @model_validator(mode="after")
    def require_ordered_range(self) -> Self:
        if self.end_character <= self.start_character:
            raise ValueError("diagnostic range must be nonempty")
        return self


class RejectedStatementDiagnostic(StrictContract):
    """An untrusted, rejected claim with source ranges available for local inspection."""

    ordinal: int = Field(ge=0, le=7)
    text: Annotated[str, StringConstraints(min_length=1, max_length=10_000)]
    evidence: tuple[RejectedEvidenceRange, ...] = Field(max_length=M1_5_STATEMENT_EVIDENCE_LIMIT)


class RejectedFindingDiagnostic(StrictContract):
    """A failed rule and an optional untrusted support-model explanation."""

    rule: ValidationRule
    statement_ordinal: int | None = Field(ge=0, le=7)
    reason: Annotated[str, StringConstraints(min_length=1, max_length=1_000)]
    support_reason: Annotated[str, StringConstraints(min_length=1, max_length=500)] | None = None


class ResearchRejectionDiagnostic(StrictContract):
    """Request-scoped detail about a rejected answer proposal."""

    unvalidated: Literal[True] = True
    answer_model: ResearchModel
    support_model: ResearchModel
    statements: tuple[RejectedStatementDiagnostic, ...] = Field(max_length=8)
    findings: tuple[RejectedFindingDiagnostic, ...] = Field(min_length=1, max_length=64)


class AnswerCompletedEvent(StreamEventBase):
    """Terminal event for a validated answer."""

    event: Literal["answer.completed"] = "answer.completed"
    coverage: CoverageStatus
    provider_usage: ResearchUsageSummary | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    diagnostic: ResearchRejectionDiagnostic | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def require_partial_warnings(self) -> Self:
        if self.diagnostic is not None and (
            self.coverage is not CoverageStatus.PARTIAL
            or not self.diagnostic.statements
            or any(
                f.rule not in {ValidationRule.STATEMENT_SUPPORT, ValidationRule.COVERAGE}
                for f in self.diagnostic.findings
            )
        ):
            raise ValueError("only partial answers may include unsupported claims")
        return self


class ResearchTurnEvent(StrictContract):
    """Durable chat identifiers, sent only for requests that carry a conversation.

    Sent once the request and its turn are committed and before any answer content. A replayed
    submission key yields only this event with ``replayed`` set; no research runs again, and the
    stored result is read from the conversation endpoint. A turn whose content was removed has
    no research request identifier.
    """

    schema_version: Literal["1.0"] = "1.0"
    event: Literal["research.turn"] = "research.turn"
    research_request_id: UUID | None
    conversation_id: UUID
    turn_id: UUID
    ordinal: int = Field(ge=0)
    state: ConversationTurnState
    replayed: bool


class ResearchFailedEvent(StreamEventBase):
    """Terminal event for a safely reported research failure."""

    event: Literal["research.failed"] = "research.failed"
    error: ErrorDetail
    retriable: bool
    diagnostic: ResearchRejectionDiagnostic | None = None


class RetrievalUsageStatus(StrEnum):
    """Whether the retrieval costs already incurred by a request are known."""

    RECORDED = "RECORDED"
    NONE_RECORDED = "NONE_RECORDED"
    UNAVAILABLE = "UNAVAILABLE"


class RetrievalUsage(StrictContract):
    """Provider usage recorded for retrieval before an output mode stopped.

    RECORDED carries the ledger summary, whose unknown attempts stay labeled. NONE_RECORDED means
    no external provider call was recorded for the request. UNAVAILABLE means the costs could not
    be read and are unknown, never zero.
    """

    status: RetrievalUsageStatus
    summary: ResearchUsageSummary | None = None

    @model_validator(mode="after")
    def require_summary_only_when_recorded(self) -> Self:
        if (self.status is RetrievalUsageStatus.RECORDED) != (self.summary is not None):
            raise ValueError("a usage summary is present exactly when usage is recorded")
        return self


SkippedResearchStep = Literal["ANSWER_GENERATION", "EVIDENCE_VALIDATION"]
SKIPPED_OUTPUT_STEPS: tuple[SkippedResearchStep, ...] = (
    "ANSWER_GENERATION",
    "EVIDENCE_VALIDATION",
)


class ResearchSourcesEvent(StreamEventBase):
    """Terminal sources-only event: ranked search hits, not confirmed evidence."""

    event: Literal["research.sources"] = "research.sources"
    context: ResearchContextSummary = Field(repr=False)
    retrieval_usage: RetrievalUsage
    skipped_steps: tuple[SkippedResearchStep, ...] = SKIPPED_OUTPUT_STEPS

    @model_validator(mode="after")
    def require_matching_request(self) -> Self:
        if self.context.research_request_id != self.research_request_id:
            raise ValueError("context belongs to another research request")
        return self


class ResearchPromptExportEvent(StreamEventBase):
    """Terminal prompt-export event; answers produced from it are not archive-verified."""

    event: Literal["research.prompt_export"] = "research.prompt_export"
    export: ResearchPromptExport = Field(repr=False)
    retrieval_usage: RetrievalUsage
    skipped_steps: tuple[SkippedResearchStep, ...] = SKIPPED_OUTPUT_STEPS

    @model_validator(mode="after")
    def require_matching_request(self) -> Self:
        if self.export.context.research_request_id != self.research_request_id:
            raise ValueError("export belongs to another research request")
        return self


ResearchStreamEvent = Annotated[
    ResearchProgressEvent
    | ResearchContextEvent
    | AnswerStatementEvent
    | AnswerCitationEvent
    | AnswerCompletedEvent
    | AnswerInsufficientEvent
    | ResearchSourcesEvent
    | ResearchPromptExportEvent
    | ResearchFailedEvent
    | ResearchTurnEvent,
    Field(discriminator="event"),
]

PUBLIC_CONTRACT_MODELS: tuple[type[BaseModel], ...] = (
    ErrorResponse,
    DocumentMetadataInput,
    PastedTextDocumentInput,
    DocumentAccepted,
    ProcessingRunResult,
    ResearchRequestInput,
    EvidenceSpanResult,
    ResearchProgressEvent,
    ResearchContextEvent,
    AnswerStatementEvent,
    AnswerCitationEvent,
    AnswerCompletedEvent,
    AnswerInsufficientEvent,
    ResearchSourcesEvent,
    ResearchPromptExportEvent,
    ResearchFailedEvent,
    ResearchTurnEvent,
)
