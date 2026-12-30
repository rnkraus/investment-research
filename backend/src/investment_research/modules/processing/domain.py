"""Domain values and invariants for document processing and lexical chunks."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Self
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

from investment_research.modules.documents.domain import PAGE_LOCATORS, SourceLocatorKind
from investment_research.modules.processing.value_positions import (
    EDGE_SCALE,
    UNKNOWN_EDGE,
    value_ends,
)

ConfigurationVersion = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$",
    ),
]
ProcessingText = Annotated[str, StringConstraints(min_length=1)]
SEARCH_CONTEXT_LIMIT = 800
SearchContext = Annotated[str, StringConstraints(min_length=1, max_length=SEARCH_CONTEXT_LIMIT)]
SafeErrorSummary = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=500),
]
M0_DISABLED_EMBEDDING_CONFIG_VERSION = "m0.0-embedding-disabled-v1"
M0_DISABLED_DENSE_INDEX_CONFIG_VERSION = "m0.0-dense-index-disabled-v1"


class ProcessingState(StrEnum):
    """Canonical states shared by lexical-only and dense-indexed processing."""

    CAPTURED = "CAPTURED"
    PARSING = "PARSING"
    LEXICAL_READY = "LEXICAL_READY"
    INDEXING = "INDEXING"
    SEARCHABLE = "SEARCHABLE"
    FAILED = "FAILED"


class StructureBlockType(StrEnum):
    """Page-aware source structures created from parsed document content."""

    HEADING = "HEADING"
    PARAGRAPH = "PARAGRAPH"
    LIST_ITEM = "LIST_ITEM"
    TABLE = "TABLE"


class ProcessingScopeError(ValueError):
    """Raised when processing data crosses the trusted workspace boundary."""


class ProcessingRelationshipError(ValueError):
    """Raised when processing records do not describe one source version and run."""


class InvalidProcessingTransitionError(ValueError):
    """Raised when a processing run attempts a forbidden lifecycle transition."""


class ProcessingLeaseActiveError(InvalidProcessingTransitionError):
    """Raised when another processing attempt still owns an active lease."""


class ProcessingLeaseOwnershipError(InvalidProcessingTransitionError):
    """Raised when an attempt does not own the run's current lease."""


class ProcessingAttemptLimitError(InvalidProcessingTransitionError):
    """Raised when no additional execution attempt may claim a processing run."""


class ImmutableProcessingModel(BaseModel):
    """Shared validation policy for immutable processing snapshots."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ProcessingRun(ImmutableProcessingModel):
    """One versioned attempt to process an immutable document version."""

    id: UUID
    workspace_id: UUID
    document_version_id: UUID
    state: ProcessingState
    parser_version: ConfigurationVersion
    parser_config_version: ConfigurationVersion
    chunker_version: ConfigurationVersion
    chunking_config_version: ConfigurationVersion
    lexical_config_version: ConfigurationVersion
    embedding_config_version: ConfigurationVersion
    dense_index_config_version: ConfigurationVersion
    created_at: AwareDatetime
    attempt_count: int = Field(default=0, ge=0)
    lease_id: UUID | None = None
    lease_expires_at: AwareDatetime | None = None
    started_at: AwareDatetime | None = None
    completed_at: AwareDatetime | None = None
    error_summary: SafeErrorSummary | None = None

    @field_validator("created_at", "lease_expires_at", "started_at", "completed_at")
    @classmethod
    def normalize_run_times(cls, value: datetime | None) -> datetime | None:
        """Normalize known run times to UTC without inventing missing events."""

        return None if value is None else value.astimezone(UTC)

    @model_validator(mode="after")
    def require_consistent_state_timestamps(self) -> Self:
        """Keep lifecycle state, timestamps, and failure details consistent."""

        if self.started_at is not None and self.started_at < self.created_at:
            raise ValueError("started_at must not precede created_at")
        if self.completed_at is not None and (
            self.started_at is None or self.completed_at < self.started_at
        ):
            raise ValueError("completed_at must not precede started_at")

        has_complete_lease = self.lease_id is not None and self.lease_expires_at is not None
        has_partial_lease = (self.lease_id is None) != (self.lease_expires_at is None)
        if has_partial_lease:
            raise ValueError("lease_id and lease_expires_at must be set together")

        embedding_disabled = self.embedding_config_version == M0_DISABLED_EMBEDDING_CONFIG_VERSION
        dense_index_disabled = (
            self.dense_index_config_version == M0_DISABLED_DENSE_INDEX_CONFIG_VERSION
        )
        if embedding_disabled != dense_index_disabled:
            raise ValueError("embedding and dense-index configuration must be enabled together")
        if self.state in {ProcessingState.INDEXING, ProcessingState.SEARCHABLE} and not (
            self.dense_indexing_enabled
        ):
            raise ValueError(f"{self.state.value} requires dense indexing configuration")
        if (
            self.state is ProcessingState.LEXICAL_READY
            and has_complete_lease
            and not self.dense_indexing_enabled
        ):
            raise ValueError("active LEXICAL_READY requires dense indexing configuration")

        if self.state is ProcessingState.CAPTURED:
            if self.started_at is not None or self.completed_at is not None:
                raise ValueError("CAPTURED run must not have processing timestamps")
            if self.attempt_count != 0 or has_complete_lease:
                raise ValueError("CAPTURED run must not have execution-attempt metadata")
        elif self.state in {ProcessingState.PARSING, ProcessingState.INDEXING} or (
            self.state is ProcessingState.LEXICAL_READY and has_complete_lease
        ):
            if self.started_at is None or self.completed_at is not None:
                raise ValueError(f"{self.state.value} run requires only started_at")
            if self.attempt_count < 1 or self.lease_id is None or self.lease_expires_at is None:
                raise ValueError(f"{self.state.value} run requires an attempt and complete lease")
            if self.lease_expires_at <= self.started_at:
                raise ValueError("lease_expires_at must be later than started_at")
        elif self.started_at is None or self.completed_at is None:
            raise ValueError("terminal processing state requires start and completion times")
        elif self.attempt_count < 1 or has_complete_lease:
            raise ValueError("terminal processing state requires attempts and no lease")

        if self.state is ProcessingState.FAILED:
            if self.error_summary is None:
                raise ValueError("FAILED run requires error_summary")
        elif self.error_summary is not None:
            raise ValueError("only FAILED run may contain error_summary")
        return self

    @property
    def dense_indexing_enabled(self) -> bool:
        """Return whether this immutable run requires the M1 dense-index stages."""

        return self.embedding_config_version != M0_DISABLED_EMBEDDING_CONFIG_VERSION

    def can_reclaim_expired(self, *, now: datetime, maximum_attempts: int) -> bool:
        """Inspect an abandoned execution without claiming it or resetting its history.

        This snapshot is not source authorization. Recovery must lock/reload canonical work,
        check workspace and active/current eligibility, and retain the execution fence.
        """

        now = self._aware_utc(now, name="now")
        if maximum_attempts < 1:
            raise ValueError("maximum_attempts must be positive")
        return (
            self.state
            in {ProcessingState.PARSING, ProcessingState.LEXICAL_READY, ProcessingState.INDEXING}
            and self.completed_at is None
            and self.lease_id is not None
            and self.lease_expires_at is not None
            and self.lease_expires_at <= now
            and self.attempt_count < maximum_attempts
        )

    def claim_for_processing(
        self,
        *,
        lease_id: UUID,
        claimed_at: datetime,
        lease_expires_at: datetime,
        maximum_attempts: int,
    ) -> Self:
        """Claim a captured run or reclaim one whose previous lease expired."""

        claimed_at = self._aware_utc(claimed_at, name="claimed_at")
        lease_expires_at = self._aware_utc(
            lease_expires_at,
            name="lease_expires_at",
        )
        if maximum_attempts < 1:
            raise ValueError("maximum_attempts must be positive")
        if lease_expires_at <= claimed_at:
            raise ValueError("lease_expires_at must be later than claimed_at")
        if self.state not in {ProcessingState.CAPTURED, ProcessingState.PARSING}:
            raise InvalidProcessingTransitionError(
                f"cannot claim processing run in {self.state.value}"
            )
        if self.attempt_count >= maximum_attempts:
            raise ProcessingAttemptLimitError("processing attempt limit reached")
        if (
            self.state is ProcessingState.PARSING
            and self.lease_expires_at is not None
            and self.lease_expires_at > claimed_at
        ):
            raise ProcessingLeaseActiveError("processing run already has an active lease")

        return type(self).model_validate(
            {
                **self.model_dump(),
                "state": ProcessingState.PARSING,
                "attempt_count": self.attempt_count + 1,
                "lease_id": lease_id,
                "lease_expires_at": lease_expires_at,
                "started_at": self.started_at or claimed_at,
            }
        )

    def mark_lexical_ready(self, *, lease_id: UUID, completed_at: datetime) -> Self:
        """Complete a lexical-only run after canonical blocks and chunks are ready."""

        self._require_state(ProcessingState.PARSING, ProcessingState.LEXICAL_READY)
        self._require_lease_owner(lease_id)
        return type(self).model_validate(
            {
                **self.model_dump(),
                "state": ProcessingState.LEXICAL_READY,
                "lease_id": None,
                "lease_expires_at": None,
                "completed_at": completed_at,
            }
        )

    def mark_lexical_ready_for_indexing(self, *, lease_id: UUID) -> Self:
        """Commit canonical chunks while retaining the M1 execution lease."""

        self._require_state(ProcessingState.PARSING, ProcessingState.LEXICAL_READY)
        self._require_dense_indexing_enabled()
        self._require_lease_owner(lease_id)
        return type(self).model_validate(
            {
                **self.model_dump(),
                "state": ProcessingState.LEXICAL_READY,
            }
        )

    def begin_indexing(self, *, lease_id: UUID) -> Self:
        """Advance canonical chunks into provider-backed indexing under the same lease."""

        self._require_state(ProcessingState.LEXICAL_READY, ProcessingState.INDEXING)
        self._require_dense_indexing_enabled()
        self._require_lease_owner(lease_id)
        return type(self).model_validate(
            {
                **self.model_dump(),
                "state": ProcessingState.INDEXING,
            }
        )

    def mark_searchable(self, *, lease_id: UUID, completed_at: datetime) -> Self:
        """Complete dense indexing only after every canonical vector is visible."""

        self._require_state(ProcessingState.INDEXING, ProcessingState.SEARCHABLE)
        self._require_dense_indexing_enabled()
        self._require_lease_owner(lease_id)
        return type(self).model_validate(
            {
                **self.model_dump(),
                "state": ProcessingState.SEARCHABLE,
                "lease_id": None,
                "lease_expires_at": None,
                "completed_at": completed_at,
            }
        )

    def claim_for_indexing(
        self,
        *,
        lease_id: UUID,
        claimed_at: datetime,
        lease_expires_at: datetime,
        maximum_attempts: int,
    ) -> Self:
        """Reclaim an expired M1 lexical-ready or indexing stage without reparsing."""

        self._require_dense_indexing_enabled()
        claimed_at = self._aware_utc(claimed_at, name="claimed_at")
        lease_expires_at = self._aware_utc(lease_expires_at, name="lease_expires_at")
        if maximum_attempts < 1:
            raise ValueError("maximum_attempts must be positive")
        if lease_expires_at <= claimed_at:
            raise ValueError("lease_expires_at must be later than claimed_at")
        if self.state not in {ProcessingState.LEXICAL_READY, ProcessingState.INDEXING}:
            raise InvalidProcessingTransitionError(
                f"cannot claim indexing run in {self.state.value}"
            )
        if self.completed_at is not None:
            raise InvalidProcessingTransitionError(
                f"cannot claim completed indexing run in {self.state.value}"
            )
        if self.attempt_count >= maximum_attempts:
            raise ProcessingAttemptLimitError("processing attempt limit reached")
        if self.lease_expires_at is not None and self.lease_expires_at > claimed_at:
            raise ProcessingLeaseActiveError("processing run already has an active lease")
        return type(self).model_validate(
            {
                **self.model_dump(),
                "attempt_count": self.attempt_count + 1,
                "lease_id": lease_id,
                "lease_expires_at": lease_expires_at,
            }
        )

    def mark_failed(
        self,
        *,
        lease_id: UUID,
        completed_at: datetime,
        error_summary: str,
    ) -> Self:
        """Terminate active parsing or indexing with one bounded safe summary."""

        self._require_active_state(ProcessingState.FAILED)
        self._require_lease_owner(lease_id)
        return type(self).model_validate(
            {
                **self.model_dump(),
                "state": ProcessingState.FAILED,
                "lease_id": None,
                "lease_expires_at": None,
                "completed_at": completed_at,
                "error_summary": error_summary,
            }
        )

    def expire_lease_for_retry(self, *, lease_id: UUID, expired_at: datetime) -> Self:
        """Make the owned lease immediately reclaimable after a transient failure."""

        self._require_active_state(self.state)
        self._require_lease_owner(lease_id)
        expired_at = self._aware_utc(expired_at, name="expired_at")
        return type(self).model_validate(
            {
                **self.model_dump(),
                "lease_expires_at": expired_at,
            }
        )

    def mark_attempts_exhausted(
        self,
        *,
        completed_at: datetime,
        error_summary: str,
    ) -> Self:
        """Fail an abandoned run when its expired lease used the last attempt."""

        self._require_active_state(ProcessingState.FAILED)
        completed_at = self._aware_utc(completed_at, name="completed_at")
        if self.lease_expires_at is None or self.lease_expires_at > completed_at:
            raise ProcessingLeaseActiveError("processing run still has an active lease")
        return type(self).model_validate(
            {
                **self.model_dump(),
                "state": ProcessingState.FAILED,
                "lease_id": None,
                "lease_expires_at": None,
                "completed_at": completed_at,
                "error_summary": error_summary,
            }
        )

    def _require_state(
        self,
        expected: ProcessingState,
        target: ProcessingState,
    ) -> None:
        """Require one explicit forward transition from the current snapshot."""

        if self.state is not expected:
            raise InvalidProcessingTransitionError(
                f"cannot transition processing run from {self.state.value} to {target.value}"
            )

    def _require_active_state(self, target: ProcessingState) -> None:
        """Require one leased non-terminal stage before retry or failure handling."""

        if (
            self.state
            not in {
                ProcessingState.PARSING,
                ProcessingState.LEXICAL_READY,
                ProcessingState.INDEXING,
            }
            or self.completed_at is not None
        ):
            raise InvalidProcessingTransitionError(
                f"cannot transition processing run from {self.state.value} to {target.value}"
            )

    def _require_dense_indexing_enabled(self) -> None:
        """Reject dense-index transitions for the retained lexical-only path."""

        if not self.dense_indexing_enabled:
            raise InvalidProcessingTransitionError("processing run has dense indexing disabled")

    def _require_lease_owner(self, lease_id: UUID) -> None:
        """Require the caller to own the current attempt before changing its state."""

        if self.lease_id != lease_id:
            raise ProcessingLeaseOwnershipError("processing lease is not owned by this attempt")

    @staticmethod
    def _aware_utc(value: datetime, *, name: str) -> datetime:
        """Validate and normalize a transition timestamp before comparing it."""

        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"{name} must be timezone-aware")
        return value.astimezone(UTC)


type ValueEdges = tuple[Annotated[int, Field(ge=UNKNOWN_EDGE, le=EDGE_SCALE)], ...]


def require_edge_per_value(text: str, edges: tuple[int, ...] | None) -> None:
    """Keep the printed positions in step with the numbers of their text."""

    if edges is not None and len(edges) != len(value_ends(text)):
        raise ValueError("value_edges must hold one position for every number of the text")


type _Edge = Annotated[int, Field(ge=0, le=EDGE_SCALE)]
# Position in the text, left and right edge of every group of words beside the left side.
type WordSpans = tuple[tuple[Annotated[int, Field(ge=0)], _Edge, _Edge], ...]


def require_ordered_spans(text: str, spans: WordSpans | None) -> None:
    """Keep the printed groups of words in step with their text."""

    last = -1
    for start, left, right in spans or ():
        if not last < start < len(text) or right < left:
            raise ValueError("word_spans must follow the order of the text")
        last = start


class StructureBlock(ImmutableProcessingModel):
    """Canonical parsed text anchored to one media-appropriate source range."""

    id: UUID
    workspace_id: UUID
    processing_run_id: UUID
    document_version_id: UUID
    source_locator_kind: SourceLocatorKind
    page_number: int | None = Field(ge=1)
    block_type: StructureBlockType
    ordinal: int = Field(ge=0)
    text: ProcessingText
    start_character: int = Field(ge=0)
    end_character: int = Field(gt=0)
    value_edges: ValueEdges | None = Field(default=None, repr=False)
    word_spans: WordSpans | None = Field(default=None, repr=False)
    created_at: AwareDatetime

    @field_validator("text")
    @classmethod
    def require_visible_text(cls, value: str) -> str:
        """Reject whitespace-only blocks without altering exact source text."""

        if not value.strip():
            raise ValueError("text must contain a non-whitespace character")
        return value

    @field_validator("created_at")
    @classmethod
    def normalize_created_at(cls, value: datetime) -> datetime:
        """Normalize structure creation time to UTC."""

        return value.astimezone(UTC)

    @model_validator(mode="after")
    def require_valid_source_locator(self) -> Self:
        """Require ordered offsets and the exact fields for the locator kind."""

        if self.end_character <= self.start_character:
            raise ValueError("end_character must be greater than start_character")
        if self.end_character - self.start_character != len(self.text):
            raise ValueError("source offsets must match text length")
        if self.source_locator_kind in PAGE_LOCATORS:
            if self.page_number is None:
                raise ValueError(f"{self.source_locator_kind} block requires page_number")
        elif self.page_number is not None:
            raise ValueError(f"{self.source_locator_kind} block must not define page_number")
        if self.source_locator_kind is not SourceLocatorKind.PDF_PAGE and (
            self.value_edges or self.word_spans
        ):
            raise ValueError("only a PDF_PAGE block has printed positions")
        require_edge_per_value(self.text, self.value_edges)
        require_ordered_spans(self.text, self.word_spans)
        return self


class ChunkSet(ImmutableProcessingModel):
    """Versioned chunking result for one processing run and document version."""

    id: UUID
    workspace_id: UUID
    processing_run_id: UUID
    document_version_id: UUID
    chunker_version: ConfigurationVersion
    chunking_config_version: ConfigurationVersion
    lexical_config_version: ConfigurationVersion
    is_active: bool
    created_at: AwareDatetime

    @field_validator("created_at")
    @classmethod
    def normalize_created_at(cls, value: datetime) -> datetime:
        """Normalize chunk-set creation time to UTC."""

        return value.astimezone(UTC)


class Chunk(ImmutableProcessingModel):
    """Retrieval unit anchored to one structure block in the M0.0 subset."""

    id: UUID
    workspace_id: UUID
    processing_run_id: UUID
    document_version_id: UUID
    chunk_set_id: UUID
    structure_block_id: UUID
    ordinal: int = Field(ge=0)
    text: ProcessingText
    # Added words help to find the chunk. They are never source text or evidence.
    search_context: SearchContext | None = None
    token_count: int = Field(gt=0)
    created_at: AwareDatetime

    @field_validator("text")
    @classmethod
    def require_visible_text(cls, value: str) -> str:
        """Reject whitespace-only chunks without altering retrieval text."""

        if not value.strip():
            raise ValueError("text must contain a non-whitespace character")
        return value

    @field_validator("created_at")
    @classmethod
    def normalize_created_at(cls, value: datetime) -> datetime:
        """Normalize chunk creation time to UTC."""

        return value.astimezone(UTC)
