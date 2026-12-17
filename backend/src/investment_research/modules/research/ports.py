"""Application-owned persistence contracts for research and answers."""

from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Protocol, runtime_checkable
from uuid import UUID

from investment_research.modules.evidence.ports import (
    CanonicalEvidenceSourceReader,
    EvidenceRepository,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.domain import ResearchUsageReport
from investment_research.modules.research.contracts import (
    AnswerGenerationInput,
    AnswerGenerationResult,
    ExactAnswerRequest,
    ResearchRetrievalResult,
)
from investment_research.modules.research.conversation_records import (
    ResearchTurnRecord,
    SupportWarning,
    WarningRange,
)
from investment_research.modules.research.conversations import (
    Conversation,
    ConversationTurn,
    ConversationTurnAdmission,
    ConversationTurnFailure,
    ConversationTurnState,
)
from investment_research.modules.research.domain import Answer, AnswerStatement, ResearchRequest
from investment_research.modules.search.ports import (
    DenseCandidateQualifier,
    LexicalSearch,
    RetrievalRepository,
)


class AnswerGenerationProviderError(Exception):
    """Base class for safe answer-generation provider failures."""


class AnswerGenerationProviderTransientError(AnswerGenerationProviderError):
    """The configured generator is temporarily unavailable."""


class AnswerGenerationProviderConfigurationError(AnswerGenerationProviderError):
    """The provider rejected the configured generation request."""


class AnswerGenerationProviderContractError(AnswerGenerationProviderError):
    """The provider returned output outside the application contract."""


class AnswerGenerationProviderOutputLimitError(AnswerGenerationProviderContractError):
    """The provider exhausted the configured output-token limit."""


class AnswerGenerationProviderRefusalError(AnswerGenerationProviderError):
    """The provider refused to produce an answer proposal."""


class AnswerGenerator(Protocol):
    """Produce schema-valid but untrusted answer proposals from bounded sources."""

    def generate(self, generation_input: AnswerGenerationInput) -> AnswerGenerationResult:
        """Return a typed proposal and usage that still require application validation."""


class AnswerGenerationInputBuilder(Protocol):
    """Prepare detached, canonically checked input before provider accounting."""

    def build(
        self, context: WorkspaceContext, retrieval_result: ResearchRetrievalResult
    ) -> AnswerGenerationInput:
        """Return bounded input without keeping a database transaction open."""


@runtime_checkable
class AnswerGenerationPreflight(Protocol):
    """Optional local preparation that must not call providers or reserve spend."""

    def preflight(self, generation_input: AnswerGenerationInput) -> None:
        """Reject invalid or oversized provider input before a paid attempt."""


@runtime_checkable
class AnswerRequestRenderer(Protocol):
    """Optional provider-free rendering of the exact request an answer call would send."""

    def render_request(self, generation_input: AnswerGenerationInput) -> ExactAnswerRequest:
        """Return the request body without credentials, headers, or transport settings."""


class ResearchRepository(Protocol):
    """Persist research records inside one trusted workspace transaction."""

    def add_request(
        self,
        context: WorkspaceContext,
        request: ResearchRequest,
        conversation_turn: ConversationTurnAdmission | None = None,
    ) -> None:
        """Stage one immutable research request and its optional conversation turn."""

    def get_request_by_id(
        self,
        context: WorkspaceContext,
        research_request_id: UUID,
    ) -> ResearchRequest | None:
        """Return a scoped request without disclosing inaccessible identifiers."""

    def add_answer(self, context: WorkspaceContext, answer: Answer) -> None:
        """Stage the first lifecycle snapshot of a versioned answer."""

    def get_answer_by_id(
        self,
        context: WorkspaceContext,
        answer_id: UUID,
    ) -> Answer | None:
        """Return a scoped answer without disclosing inaccessible identifiers."""

    def update_answer(
        self,
        context: WorkspaceContext,
        answer: Answer,
        *,
        support_warnings: tuple[SupportWarning[WarningRange], ...] = (),
    ) -> bool:
        """Advance a scoped answer by exactly one permitted lifecycle transition."""

    def add_statements(
        self,
        context: WorkspaceContext,
        answer: Answer,
        statements: Sequence[AnswerStatement],
    ) -> None:
        """Stage ordered validated statements for a user-visible answer."""

    def list_statements(
        self,
        context: WorkspaceContext,
        answer_id: UUID,
    ) -> Sequence[AnswerStatement]:
        """Return validated statements in deterministic display order."""


class ResearchRetrievalUnitOfWork(Protocol):
    """Research and Search capabilities sharing one atomic database transaction."""

    @property
    def research(self) -> ResearchRepository:
        """Return the repository that stages the immutable research request."""

    @property
    def lexical_search(self) -> LexicalSearch:
        """Return the adapter that selects eligible canonical chunks."""

    @property
    def dense_qualifier(self) -> DenseCandidateQualifier:
        """Return the adapter that rechecks dense IDs against canonical state."""

    @property
    def retrieval(self) -> RetrievalRepository:
        """Return the repository that stages the run and selected candidates."""


type ResearchRetrievalUnitOfWorkFactory = Callable[
    [],
    AbstractContextManager[ResearchRetrievalUnitOfWork],
]


class AnswerValidationUnitOfWork(Protocol):
    """Canonical validation and answer persistence sharing one transaction."""

    def flush(self) -> None:
        """Write staged parent records without committing the transaction."""

    @property
    def research(self) -> ResearchRepository:
        """Return the repository that stages the answer and accepted statements."""

    @property
    def evidence(self) -> EvidenceRepository:
        """Return the repository that stages exact evidence and validation records."""

    @property
    def evidence_sources(self) -> CanonicalEvidenceSourceReader:
        """Return the reader that rechecks proposed candidates in the same transaction."""


type AnswerValidationUnitOfWorkFactory = Callable[
    [],
    AbstractContextManager[AnswerValidationUnitOfWork],
]


class ConversationRepository(Protocol):
    """Scoped conversation reads and content-free lifecycle writes in one transaction."""

    def get(self, context: WorkspaceContext, conversation_id: UUID) -> Conversation | None:
        """Return a conversation without disclosing inaccessible identifiers."""

    def list_page(
        self,
        context: WorkspaceContext,
        *,
        limit: int,
        after: tuple[datetime, UUID] | None = None,
    ) -> Sequence[Conversation]:
        """Return conversations by latest activity with deterministic tie breaking."""

    def latest_turn(
        self, context: WorkspaceContext, conversation_id: UUID
    ) -> ConversationTurn | None:
        """Read only the latest scoped turn, including removed placeholders."""

    def list_turns(
        self, context: WorkspaceContext, conversation_id: UUID
    ) -> Sequence[ConversationTurn]:
        """Return turns of one conversation in submission order."""

    def find_turn_by_submission_key(
        self, context: WorkspaceContext, submission_key: UUID
    ) -> ConversationTurn | None:
        """Return the turn already admitted for a client submission key."""

    def find_turn_by_request(
        self, context: WorkspaceContext, research_request_id: UUID
    ) -> ConversationTurn | None:
        """Return the turn that owns a research request; legacy requests have none."""

    def finish_turn(
        self,
        context: WorkspaceContext,
        turn_id: UUID,
        *,
        state: ConversationTurnState,
        failure: ConversationTurnFailure | None,
        completed_at: datetime,
    ) -> ConversationTurn | None:
        """Record one terminal outcome; finished or removed turns stay unchanged."""

    def rename(
        self,
        context: WorkspaceContext,
        conversation_id: UUID,
        title: str,
        first_question: str | None,
    ) -> Conversation | None:
        """Store a user title and whether it may carry text from the first question."""

    def expire_stale_turns(
        self, context: WorkspaceContext, conversation_id: UUID, now: datetime
    ) -> None:
        """Record abandoned PENDING turns as interrupted before they are read or extended."""


class ConversationDeletion(Protocol):
    """Permanent removal of one conversation and the research it owns."""

    def delete(self, context: WorkspaceContext, conversation_id: UUID, now: datetime) -> bool:
        """Return False when the conversation is not visible in the workspace."""


class ConversationHistoryReader(Protocol):
    """Read-only access to the canonical records behind conversation turns."""

    def read_turns(
        self, context: WorkspaceContext, research_request_ids: Sequence[UUID]
    ) -> Mapping[UUID, ResearchTurnRecord]:
        """Return each visible request's filters, latest answer, and citation references."""

    def active_document_ids(
        self, context: WorkspaceContext, document_ids: Collection[UUID]
    ) -> frozenset[UUID]:
        """Return the given documents that are still active in the workspace."""


class ResearchUsageReader(Protocol):
    """Recorded provider usage of research requests, read from the canonical ledger."""

    def reports(
        self,
        context: WorkspaceContext,
        research_request_ids: Collection[UUID],
        *,
        submission_keys: Mapping[UUID, UUID] | None = None,
    ) -> Mapping[UUID, ResearchUsageReport]:
        """Return usage and invoked models per request in one read; no summary means none."""


class ConversationUnitOfWork(Protocol):
    """Conversation, owned research, and deletion sharing one short transaction."""

    @property
    def conversations(self) -> ConversationRepository:
        """Return the scoped conversation repository."""

    @property
    def research(self) -> ResearchRepository:
        """Return the repository that reads the immutable research requests of turns."""

    @property
    def deletion(self) -> ConversationDeletion:
        """Return the adapter that permanently deletes a conversation."""

    @property
    def history(self) -> ConversationHistoryReader:
        """Return the read adapter for stored turn content."""


type ConversationUnitOfWorkFactory = Callable[[], AbstractContextManager[ConversationUnitOfWork]]
