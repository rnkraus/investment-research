"""Typed application contracts for research retrieval orchestration."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)

from investment_research.modules.documents.domain import (
    DocumentTitle,
    SourceAttributionScope,
    SourceLocatorKind,
)
from investment_research.modules.documents.publication import PublicationDateBounds
from investment_research.modules.evidence.domain import (
    AnswerValidation,
    EvidenceSpan,
    StatementEvidence,
)
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.research.chat_context import ChatContext
from investment_research.modules.research.conversations import ConversationTurnAdmission
from investment_research.modules.research.domain import (
    Answer,
    AnswerState,
    AnswerStatement,
    ConfigurationVersion,
    CoverageStatus,
    QuestionText,
    ResearchRequest,
    StatementText,
    TemporalMode,
)
from investment_research.modules.research.domain import (
    ResearchOutputMode as ResearchOutputMode,
)
from investment_research.modules.research.focus_selection import trim_for_budget
from investment_research.modules.search.contracts import (
    M1_CONTEXT_CHARACTER_LIMIT,
    LexicalSearchStrategy,
)
from investment_research.modules.search.domain import (
    QueryText,
    RetrievalCandidate,
    RetrievalOrigin,
    RetrievalRun,
)
from investment_research.modules.search.fusion_contracts import (
    DEFAULT_POINTWISE_MIN_SCORE,
    LUNA_POINTWISE_SELECTORS,
    LUNA_RERANK_SELECTOR_VERSION,
)
from investment_research.modules.search.limits import MAX_CONTEXT_CHUNKS

M1_GENERATED_STATEMENT_LIMIT = 8
M1_STATEMENT_EVIDENCE_LIMIT = 2
M1_5_STATEMENT_EVIDENCE_LIMIT = 10
M1_5_DEFAULT_STATEMENT_EVIDENCE_LIMIT = 5
LUNA_SELECTOR_VERSIONS = frozenset({*LUNA_POINTWISE_SELECTORS, LUNA_RERANK_SELECTOR_VERSION})
FinalContextRank = Annotated[int, Field(ge=1, le=MAX_CONTEXT_CHUNKS)]


class ResearchModel(StrEnum):
    """Allowlisted models for answer generation and statement support."""

    TERRA = "gpt-5.6-terra"
    LUNA = "gpt-5.6-luna"
    SOL = "gpt-6.2-sol"
    LUNA_6 = "gpt-6-luna"
    TERRA_6_1 = "gpt-6.1-terra"


DEFAULT_RESEARCH_MODEL = ResearchModel.SOL
SELECTABLE_RESEARCH_MODELS = (ResearchModel.TERRA_6_1, ResearchModel.LUNA_6, ResearchModel.SOL)


class QueryDecompositionMode(StrEnum):
    """Control when retrieval asks the query planner for lexical refinements."""

    OFF = "off"
    AUTO = "auto"
    ALWAYS = "always"


ResearchProgressStage = Literal[
    "EMBEDDING_QUESTION",
    "SEARCHING_SOURCES",
    "SELECTING_PASSAGES",
    "LUNA_FALLBACK",
    "GENERATING_ANSWER",
    "VALIDATING_EVIDENCE",
    "SAVING_RESULT",
]


class ImmutableResearchContract(BaseModel):
    """Reject unknown fields and preserve validated application boundary values."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class QueryDecompositionSelection(BaseModel):
    """Accept explicit modes and preserve the legacy boolean opt-in."""

    decompose_query: bool = False
    query_decomposition_mode: QueryDecompositionMode | None = None

    @property
    def effective_query_decomposition_mode(self) -> QueryDecompositionMode:
        """Keep the behavior of callers that still pass the original boolean."""

        if self.query_decomposition_mode is not None:
            return self.query_decomposition_mode
        return QueryDecompositionMode.ALWAYS if self.decompose_query else QueryDecompositionMode.OFF

    @model_validator(mode="after")
    def require_consistent_query_decomposition_mode(self) -> Self:
        """Reject conflicting explicit requests to run or skip the planner."""

        if (
            self.decompose_query
            and self.effective_query_decomposition_mode is not QueryDecompositionMode.ALWAYS
        ):
            raise ValueError("decompose_query requires query_decomposition_mode='always'")
        return self


PointwiseMinimumScore = Annotated[
    int,
    Field(
        strict=True,
        ge=0,
        le=3,
        description="Inclusive Luna pointwise cutoff. Defaults to 1. Zero keeps all grades.",
    ),
]


class ResearchRetrievalInput(
    ImmutableResearchContract,
    PublicationDateBounds,
    SourceAttributionScope,
    QueryDecompositionSelection,
):
    """One bounded question and explicit archive context submitted for retrieval."""

    question: QueryText
    chat_context: ChatContext | None = Field(default=None, exclude=True, repr=False)
    document_ids: tuple[UUID, ...] = Field(default=(), max_length=100)
    focus_document_ids: tuple[UUID, ...] = Field(default=(), max_length=3)
    temporal_mode: TemporalMode = TemporalMode.CURRENT
    cutoff_at: AwareDatetime | None = None
    generation_model: ResearchModel = DEFAULT_RESEARCH_MODEL
    support_model: ResearchModel = DEFAULT_RESEARCH_MODEL
    rerank_with_luna: bool = False
    luna_strategy: Literal["listwise", "pointwise"] | None = None
    pointwise_min_score: PointwiseMinimumScore | None = None
    lexical_strategy: LexicalSearchStrategy | None = None
    incognito: bool = False
    # Staged with the request in one transaction; None keeps the legacy standalone request.
    conversation_turn: ConversationTurnAdmission | None = None

    @property
    def pointwise_cutoff(self) -> int | None:
        if self.luna_strategy != "pointwise":
            return None
        return (
            DEFAULT_POINTWISE_MIN_SCORE
            if self.pointwise_min_score is None
            else self.pointwise_min_score
        )

    @field_validator("focus_document_ids")
    @classmethod
    def canonical_focus_ids(cls, value: tuple[UUID, ...]) -> tuple[UUID, ...]:
        if len(set(value)) != len(value):
            raise ValueError("focus_document_ids must be unique")
        return tuple(sorted(value))

    @model_validator(mode="after")
    def require_focus_in_scope(self) -> Self:
        if self.incognito and self.conversation_turn is not None:
            raise ValueError("incognito research cannot admit a saved turn")
        if self.document_ids and not set(self.focus_document_ids).issubset(self.document_ids):
            raise ValueError("focus documents must be within the selected scope")
        return self

    @model_validator(mode="after")
    def require_luna_for_strategy(self) -> Self:
        if self.pointwise_min_score is not None and self.luna_strategy != "pointwise":
            raise ValueError("A minimum score requires Luna pointwise")
        if self.luna_strategy is not None and not self.rerank_with_luna:
            raise ValueError("A Luna strategy requires Luna reranking")
        return self

    @field_validator("question")
    @classmethod
    def require_visible_question(cls, value: str) -> str:
        """Reject whitespace-only input without rewriting the exact question."""

        if not value.strip():
            raise ValueError("question must contain a non-whitespace character")
        return value

    @field_validator("document_ids")
    @classmethod
    def require_unique_document_ids(cls, value: tuple[UUID, ...]) -> tuple[UUID, ...]:
        """Reject duplicate filters while retaining the caller's stable order."""

        if len(value) != len(set(value)):
            raise ValueError("document_ids must be unique")
        return value

    @field_validator("cutoff_at")
    @classmethod
    def normalize_cutoff_at(cls, value: datetime | None) -> datetime | None:
        """Normalize a historical cutoff to UTC without inventing a value."""

        return None if value is None else value.astimezone(UTC)

    @model_validator(mode="after")
    def require_temporal_cutoff(self) -> Self:
        """Require cutoffs only for historical eligibility modes."""

        if self.temporal_mode is TemporalMode.CURRENT and self.cutoff_at is not None:
            raise ValueError("CURRENT temporal mode must not define cutoff_at")
        if self.temporal_mode is not TemporalMode.CURRENT and self.cutoff_at is None:
            raise ValueError("historical temporal mode requires cutoff_at")
        return self


class CanonicalCandidateSource(ImmutableResearchContract):
    """One selected retrieval candidate rehydrated from canonical archive state."""

    retrieval_candidate_id: UUID
    chunk_id: UUID
    document_id: UUID
    document_version_id: UUID
    structure_block_id: UUID
    source_locator_kind: SourceLocatorKind
    page_number: int | None = Field(default=None, ge=1)
    text: str = Field(min_length=1, max_length=100_000)

    @field_validator("text")
    @classmethod
    def require_visible_source_text(cls, value: str) -> str:
        """Reject whitespace-only source text without changing canonical content."""

        if not value.strip():
            raise ValueError("text must contain a non-whitespace character")
        return value

    @model_validator(mode="after")
    def require_media_appropriate_locator(self) -> Self:
        """Keep the canonical locator consistent with the source medium."""

        if self.source_locator_kind is SourceLocatorKind.PDF_PAGE:
            if self.page_number is None:
                raise ValueError("PDF_PAGE canonical source requires page_number")
        elif self.page_number is not None:
            raise ValueError("TEXT_PASSAGE canonical source must not define page_number")
        return self


class ResearchRetrievalResult(ImmutableResearchContract):
    """Committed retrieval records and the selected canonical generation sources."""

    request: ResearchRequest
    retrieval_run: RetrievalRun
    candidates: tuple[RetrievalCandidate, ...]
    sources: tuple[CanonicalCandidateSource, ...]

    @model_validator(mode="after")
    def require_consistent_result(self) -> Self:
        """Keep every selected source aligned with one persisted scoped candidate."""

        if (
            self.retrieval_run.workspace_id != self.request.workspace_id
            or self.retrieval_run.research_request_id != self.request.id
            or self.retrieval_run.query_text != self.request.search_question
        ):
            raise ValueError("retrieval run does not belong to the research request")
        candidate_by_id = {candidate.id: candidate for candidate in self.candidates}
        if len(candidate_by_id) != len(self.candidates):
            raise ValueError("retrieval candidates must have unique IDs")
        for candidate in self.candidates:
            if (
                candidate.workspace_id != self.request.workspace_id
                or candidate.retrieval_run_id != self.retrieval_run.id
            ):
                raise ValueError("retrieval candidate does not belong to the retrieval run")

        source_candidate_ids = [source.retrieval_candidate_id for source in self.sources]
        source_chunk_ids = [source.chunk_id for source in self.sources]
        if len(source_candidate_ids) != len(set(source_candidate_ids)):
            raise ValueError("canonical sources must have unique retrieval candidate IDs")
        if len(source_chunk_ids) != len(set(source_chunk_ids)):
            raise ValueError("canonical sources must have unique chunk IDs")
        for source in self.sources:
            source_candidate = candidate_by_id.get(source.retrieval_candidate_id)
            if source_candidate is None or source_candidate.chunk_id != source.chunk_id:
                raise ValueError("canonical source does not match its retrieval candidate")
        return self


class AnswerGenerationProfile(ImmutableResearchContract):
    """Versioned generator, configuration, and prompt selected by the application."""

    generator_version: ConfigurationVersion
    generation_config_version: ConfigurationVersion
    prompt_version: ConfigurationVersion


class AnswerGenerationSource(ImmutableResearchContract):
    """One ordered retrieval candidate exposed to an untrusted answer generator."""

    retrieval_candidate_id: UUID
    chunk_id: UUID
    document_id: UUID
    document_version_id: UUID
    structure_block_id: UUID
    source_locator_kind: SourceLocatorKind
    page_number: int | None = Field(default=None, ge=1)
    text: str = Field(min_length=1, max_length=100_000)

    @field_validator("text")
    @classmethod
    def require_visible_source_text(cls, value: str) -> str:
        """Reject whitespace-only source text without changing canonical content."""

        if not value.strip():
            raise ValueError("source text must contain a non-whitespace character")
        return value

    @model_validator(mode="after")
    def require_media_appropriate_locator(self) -> Self:
        """Keep generator context aligned with the canonical source medium."""

        if self.source_locator_kind is SourceLocatorKind.PDF_PAGE:
            if self.page_number is None:
                raise ValueError("PDF_PAGE generation source requires page_number")
        elif self.page_number is not None:
            raise ValueError("TEXT_PASSAGE generation source must not define page_number")
        return self


class AnswerGenerationInput(ImmutableResearchContract):
    """Bounded question and ordered candidate sources supplied to a generator."""

    research_request_id: UUID
    question: QuestionText
    chat_context: ChatContext | None = Field(default=None, exclude=True, repr=False)
    sources: tuple[AnswerGenerationSource, ...] = Field(max_length=MAX_CONTEXT_CHUNKS)

    @field_validator("question")
    @classmethod
    def require_visible_generation_question(cls, value: str) -> str:
        """Reject whitespace-only questions while preserving the user's exact text."""

        if not value.strip():
            raise ValueError("question must contain a non-whitespace character")
        return value

    @field_validator("sources")
    @classmethod
    def require_unique_candidate_sources(
        cls,
        value: tuple[AnswerGenerationSource, ...],
    ) -> tuple[AnswerGenerationSource, ...]:
        """Prevent one retrieval candidate from appearing more than once."""

        candidate_ids = tuple(source.retrieval_candidate_id for source in value)
        if len(candidate_ids) != len(set(candidate_ids)):
            raise ValueError("generation sources must have unique retrieval_candidate_id values")
        if sum(len(source.text) for source in value) > M1_CONTEXT_CHARACTER_LIMIT:
            raise ValueError("generation sources exceed the M1 context character limit")
        return value

    def require_scope(self, workspace_id: UUID) -> None:
        """Hook for scoped subclasses; plain generation input carries no nested scope."""

        del workspace_id


class ResearchContextFallback(StrEnum):
    """Explicit reasons why the final context differs from the requested best case."""

    LUNA_RERANKING_UNAVAILABLE = "LUNA_RERANKING_UNAVAILABLE"
    SOURCES_TRIMMED_TO_BUDGET = "SOURCES_TRIMMED_TO_BUDGET"
    NO_ELIGIBLE_SOURCES = "NO_ELIGIBLE_SOURCES"


class PreparedGenerationInput(ImmutableResearchContract):
    """Budget-fitted generation input and how many ranked sources the budget removed."""

    generation_input: AnswerGenerationInput
    trimmed_source_count: int = Field(ge=0, le=MAX_CONTEXT_CHUNKS)


class ResearchContext(ImmutableResearchContract):
    """Final eligible research context shared by every output mode."""

    retrieval_result: ResearchRetrievalResult
    generation_input: AnswerGenerationInput
    trimmed_source_count: int = Field(ge=0, le=MAX_CONTEXT_CHUNKS)
    fallback_reasons: tuple[ResearchContextFallback, ...] = ()

    @property
    def context_chunk_limit(self) -> int | None:
        """Return the chunk budget recorded by the canonical retrieval run."""

        return self.retrieval_result.retrieval_run.context_chunk_limit

    @property
    def context_character_limit(self) -> int | None:
        """Return the character budget recorded by the canonical retrieval run."""

        return self.retrieval_result.retrieval_run.context_character_limit

    @model_validator(mode="after")
    def require_context_from_the_retrieval_result(self) -> Self:
        """Reject any context that is not a faithful projection of its retrieval result."""

        self.require_consistency()
        return self

    def require_consistency(self) -> None:
        """Raise ValueError unless every invariant between input and retrieval still holds.

        Model copies skip validators, so consumers call this again before acting on a context.
        """

        retrieval_result = self.retrieval_result
        generation_input = self.generation_input
        if generation_input.research_request_id != retrieval_result.request.id:
            raise ValueError("generation input does not belong to the research request")
        generation_input.require_scope(retrieval_result.request.workspace_id)
        if generation_input.question != retrieval_result.request.search_question:
            raise ValueError("generation input question differs from the research request")
        retrieved_count = len(retrieval_result.sources)
        kept_count = len(generation_input.sources)
        if self.trimmed_source_count < 0:
            raise ValueError("trimmed source count must not be negative")
        if self.trimmed_source_count > retrieved_count - kept_count:
            raise ValueError("trimmed source count exceeds the sources removed from the context")
        retained = retrieval_result.sources
        for _ in range(self.trimmed_source_count):
            retained = trim_for_budget(
                retained, retrieval_result.retrieval_run.filters.focus_versions
            )
        allowed = {source.retrieval_candidate_id for source in retained}
        position_by_candidate = {
            source.retrieval_candidate_id: position
            for position, source in enumerate(retrieval_result.sources)
        }
        previous_position = -1
        for source in generation_input.sources:
            position = position_by_candidate.get(source.retrieval_candidate_id)
            if position is None:
                raise ValueError("generation input contains a source outside the retrieval result")
            if position <= previous_position:
                raise ValueError("generation sources must keep the retrieval order")
            if source.retrieval_candidate_id not in allowed:
                raise ValueError("generation input contains a source the budget removed")
            # Both contracts carry the same canonical fields; compare them without revalidation.
            if source.model_dump() != retrieval_result.sources[position].model_dump():
                raise ValueError("generation source differs from its canonical retrieval source")
            previous_position = position
        self._require_consistent_fallback_reasons()

    def _require_consistent_fallback_reasons(self) -> None:
        """Keep every fallback reason derivable from the records it summarizes."""

        reasons = self.fallback_reasons
        if len(set(reasons)) != len(reasons):
            raise ValueError("fallback reasons must be unique")
        trimmed = ResearchContextFallback.SOURCES_TRIMMED_TO_BUDGET in reasons
        if trimmed != (self.trimmed_source_count > 0):
            raise ValueError("budget fallback reason must match the trimmed source count")
        empty = ResearchContextFallback.NO_ELIGIBLE_SOURCES in reasons
        if empty != (not self.generation_input.sources):
            raise ValueError("empty-context fallback reason must match the generation sources")
        if (
            ResearchContextFallback.LUNA_RERANKING_UNAVAILABLE in reasons
            and self.retrieval_result.retrieval_run.selector_config_version
            in LUNA_SELECTOR_VERSIONS
        ):
            raise ValueError("Luna fallback reason contradicts a Luna-selected retrieval run")


class ResearchSourceHit(ImmutableResearchContract):
    """One final-context passage with canonical display metadata; a search hit, not evidence."""

    rank: FinalContextRank
    retrieval_candidate_id: UUID
    chunk_id: UUID
    document_id: UUID
    document_version_id: UUID
    structure_block_id: UUID
    source_locator_kind: SourceLocatorKind
    page_number: int | None = Field(default=None, ge=1)
    text: str = Field(min_length=1, max_length=100_000)
    document_title: DocumentTitle | None = None
    published_at: AwareDatetime | None = None
    origin: RetrievalOrigin
    scope: Literal["focus", "supplementary"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )


class ExactAnswerRequest(ImmutableResearchContract):
    """Provider request body the answer call would send, without credentials or transport."""

    provider: Literal["openai"]
    api: Literal["responses"]
    body: dict[str, JsonValue]


class ResearchContextSummary(ImmutableResearchContract):
    """Final context, with canonical source text, for prompt export and sources-only output.

    It contains archive passages and document titles: never log or trace it, and send it only
    to the requesting workspace's client.
    """

    research_request_id: UUID
    sources: tuple[ResearchSourceHit, ...] = Field(max_length=MAX_CONTEXT_CHUNKS)
    trimmed_source_count: int = Field(ge=0, le=MAX_CONTEXT_CHUNKS)
    fallback_reasons: tuple[ResearchContextFallback, ...] = ()
    context_chunk_limit: int | None = Field(default=None, ge=1, le=MAX_CONTEXT_CHUNKS)
    context_character_limit: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def require_ranked_sources(self) -> Self:
        """Keep ranks contiguous in final-context order."""

        if tuple(source.rank for source in self.sources) != tuple(range(1, len(self.sources) + 1)):
            raise ValueError("source hits must be ranked 1..n in final-context order")
        return self


class ResearchPromptExport(ImmutableResearchContract):
    """Exported prompts for use outside the archive; carries no verification status."""

    context: ResearchContextSummary
    exact_api_request: ExactAnswerRequest | None
    exact_api_request_estimated_tokens: int | None = Field(default=None, ge=0)
    chat_prompt: str = Field(min_length=1)
    chat_prompt_version: ConfigurationVersion
    chat_prompt_estimated_tokens: int = Field(ge=0)

    @model_validator(mode="after")
    def require_estimate_with_request(self) -> Self:
        """Keep the exact-request estimate present exactly when the request is present."""

        if (self.exact_api_request is None) != (self.exact_api_request_estimated_tokens is None):
            raise ValueError("exact request and its token estimate must be present together")
        return self


class UnvalidatedEvidenceReference(ImmutableResearchContract):
    """Generator-proposed exact text range inside one retrieved candidate."""

    retrieval_candidate_id: UUID
    start_character: int = Field(ge=0)
    end_character: int = Field(gt=0)
    exact_text: str = Field(min_length=1, max_length=50_000)

    @field_validator("exact_text")
    @classmethod
    def require_visible_evidence_text(cls, value: str) -> str:
        """Reject whitespace-only proposed evidence without altering its text."""

        if not value.strip():
            raise ValueError("exact_text must contain a non-whitespace character")
        return value

    @model_validator(mode="after")
    def require_matching_reference_length(self) -> Self:
        """Require offsets that could identify exactly the proposed text."""

        if self.end_character <= self.start_character:
            raise ValueError("end_character must be greater than start_character")
        if self.end_character - self.start_character != len(self.exact_text):
            raise ValueError("reference offsets must match exact_text length")
        return self


class UnvalidatedGeneratedStatement(ImmutableResearchContract):
    """One generator-proposed statement and its still-untrusted evidence references."""

    text: StatementText
    evidence: tuple[UnvalidatedEvidenceReference, ...] = Field(
        min_length=1,
        max_length=M1_5_STATEMENT_EVIDENCE_LIMIT,
    )

    @field_validator("text")
    @classmethod
    def require_visible_statement_text(cls, value: str) -> str:
        """Reject whitespace-only generated statements without rewriting their text."""

        if not value.strip():
            raise ValueError("statement text must contain a non-whitespace character")
        return value

    @field_validator("evidence")
    @classmethod
    def require_unique_evidence_references(
        cls,
        value: tuple[UnvalidatedEvidenceReference, ...],
    ) -> tuple[UnvalidatedEvidenceReference, ...]:
        """Reject duplicate proposed candidate ranges before canonical validation."""

        keys = tuple(
            (
                reference.retrieval_candidate_id,
                reference.start_character,
                reference.end_character,
            )
            for reference in value
        )
        if len(keys) != len(set(keys)):
            raise ValueError("generated statement evidence references must be unique")
        return value


class UnvalidatedGeneratedAnswer(ImmutableResearchContract):
    """Schema-valid generator output that must not escape before evidence validation."""

    coverage_status: CoverageStatus
    rendered_text: str = Field(min_length=1, max_length=100_000)
    statements: tuple[UnvalidatedGeneratedStatement, ...] = Field(
        max_length=M1_GENERATED_STATEMENT_LIMIT
    )
    missing_information: str | None = Field(default=None, min_length=1, max_length=1_000)

    @field_validator("rendered_text", "missing_information")
    @classmethod
    def require_visible_generated_text(cls, value: str | None) -> str | None:
        """Reject whitespace-only user-visible generator text."""

        if value is not None and not value.strip():
            raise ValueError("generated text must contain a non-whitespace character")
        return value

    @model_validator(mode="after")
    def require_consistent_coverage_shape(self) -> Self:
        """Keep an insufficient result statement-free and answered results non-empty."""

        if self.coverage_status is CoverageStatus.INSUFFICIENT:
            if self.statements:
                raise ValueError("insufficient generation must not contain statements")
            if self.missing_information is None:
                raise ValueError("insufficient generation requires missing_information")
        else:
            if not self.statements:
                raise ValueError("non-insufficient generation requires at least one statement")
            if self.missing_information is not None:
                raise ValueError("non-insufficient generation must not define missing_information")
        return self


class AnswerGenerationResult(ImmutableResearchContract):
    """Schema-valid proposal plus content-free usage reported by the provider."""

    answer: UnvalidatedGeneratedAnswer
    usage: ProviderUsage


class ValidatedAnswerResult(ImmutableResearchContract):
    """Terminal canonical answer aggregate safe for downstream output mapping."""

    answer: Answer
    statements: tuple[AnswerStatement, ...]
    evidence_spans: tuple[EvidenceSpan, ...]
    statement_evidence: tuple[StatementEvidence, ...]
    validations: tuple[AnswerValidation, ...] = Field(min_length=1)
    citation_context_ranks: dict[UUID, FinalContextRank] = Field(
        default_factory=dict,
        description="Request-local final context positions keyed by statement evidence ID",
    )

    @model_validator(mode="after")
    def require_terminal_aggregate_shape(self) -> Self:
        """Keep persisted answer content aligned with its terminal lifecycle state."""

        if self.answer.state is AnswerState.STREAMED:
            if not self.statements or not self.evidence_spans or not self.statement_evidence:
                raise ValueError("STREAMED answer result requires statements and evidence")
        elif self.answer.state in {AnswerState.INSUFFICIENT, AnswerState.REJECTED}:
            if self.statements or self.evidence_spans or self.statement_evidence:
                raise ValueError(
                    "non-streamed answer result must not expose statements or evidence"
                )
        else:
            raise ValueError("validated answer result requires a terminal output state")
        if any(validation.answer_id != self.answer.id for validation in self.validations):
            raise ValueError("validation result does not belong to the answer")

        aggregate_workspace_ids = (
            *(statement.workspace_id for statement in self.statements),
            *(span.workspace_id for span in self.evidence_spans),
            *(relationship.workspace_id for relationship in self.statement_evidence),
            *(validation.workspace_id for validation in self.validations),
        )
        if any(
            workspace_id != self.answer.workspace_id for workspace_id in aggregate_workspace_ids
        ):
            raise ValueError("validated answer result crosses a workspace boundary")

        statement_ids = {statement.id for statement in self.statements}
        span_ids = {span.id for span in self.evidence_spans}
        if any(statement.answer_id != self.answer.id for statement in self.statements):
            raise ValueError("statement does not belong to the answer")
        if any(
            relationship.answer_statement_id not in statement_ids
            or relationship.evidence_span_id not in span_ids
            for relationship in self.statement_evidence
        ):
            raise ValueError("statement evidence does not belong to the answer result")
        if self.citation_context_ranks.keys() - {
            relationship.id for relationship in self.statement_evidence
        }:
            raise ValueError("citation context rank does not belong to the answer result")
        if any(
            validation.answer_statement_id is not None
            and validation.answer_statement_id not in statement_ids
            for validation in self.validations
        ):
            raise ValueError("statement validation does not belong to the answer result")
        return self
