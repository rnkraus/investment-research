"""Read stored conversation history without regenerating, re-retrieving, or calling providers.

History is assembled only from canonical records: the turn, its immutable research request, the
first retrieval run's filter snapshot, the latest answer version with its validated statements and
citation references, and the provider ledger. Exported prompts and sources-only results are never
stored, so those turns are reported as not retained instead of being rebuilt on load.
"""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from uuid import UUID

from investment_research.modules.documents.domain import SourceAttributionKind
from investment_research.modules.evidence.domain import EvidenceRelationship
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.domain import ResearchUsageReport
from investment_research.modules.research.conversation_records import (
    ConversationStatementRecord,
    ResearchTurnRecord,
    SupportWarning,
    WarningPassage,
)
from investment_research.modules.research.conversations import (
    Conversation,
    ConversationNotFoundError,
    ConversationTurn,
    ConversationTurnFailure,
    ConversationTurnState,
)
from investment_research.modules.research.domain import (
    Answer,
    AnswerState,
    CoverageStatus,
    ResearchOutputMode,
    TemporalMode,
)
from investment_research.modules.research.ports import (
    ConversationUnitOfWorkFactory,
    ResearchUsageReader,
)

logger = logging.getLogger(__name__)


class ConversationTurnOutcome(StrEnum):
    """What a stored turn can show after reload."""

    RUNNING = "RUNNING"
    INTERRUPTED = "INTERRUPTED"
    FAILED = "FAILED"
    ANSWERED = "ANSWERED"
    INSUFFICIENT = "INSUFFICIENT"
    REJECTED = "REJECTED"
    OUTPUT_NOT_RETAINED = "OUTPUT_NOT_RETAINED"
    ANSWER_UNAVAILABLE = "ANSWER_UNAVAILABLE"
    REMOVED = "REMOVED"


class RestoredContextGap(StrEnum):
    """Why a stored research context cannot be resubmitted unchanged."""

    RETRIEVAL_NOT_RECORDED = "RETRIEVAL_NOT_RECORDED"
    DOCUMENTS_UNAVAILABLE = "DOCUMENTS_UNAVAILABLE"


class UsageAvailability(StrEnum):
    """Whether recorded provider usage is known; unknown is never reported as zero."""

    RECORDED = "RECORDED"
    NONE_RECORDED = "NONE_RECORDED"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True, slots=True)
class RestoredResearchContext:
    """The explicit filters a turn ran with, limited to documents that are still active."""

    document_ids: tuple[UUID, ...]
    focus_document_ids: tuple[UUID, ...]
    company_id: UUID | None
    source_attribution: str | None
    source_attribution_kind: SourceAttributionKind | None
    published_from: date | None
    published_to: date | None
    temporal_mode: TemporalMode
    cutoff_at: datetime | None
    gaps: tuple[RestoredContextGap, ...]
    company_ids: tuple[UUID, ...] = ()
    source_authors: tuple[str, ...] = ()
    source_handles: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ConversationAnswerView:
    """The latest stored answer version of a turn, as validated when it was produced."""

    state: AnswerState
    coverage: CoverageStatus | None
    statements: tuple[ConversationStatementRecord, ...]
    insufficient_message: str | None
    generator_version: str
    prompt_version: str
    completed_at: datetime | None
    support_warnings: tuple[SupportWarning[WarningPassage], ...] = ()


@dataclass(frozen=True, slots=True)
class ConversationTurnView:
    """One turn as stored; removed turns keep only position, mode, state, and timestamps."""

    turn: ConversationTurn
    outcome: ConversationTurnOutcome
    question: str | None
    answer: ConversationAnswerView | None
    context: RestoredResearchContext | None
    usage_availability: UsageAvailability | None
    usage: ResearchUsageReport | None
    search_question: str | None = None


@dataclass(frozen=True, slots=True)
class ConversationHistory:
    """One conversation and its turns, read without any provider call."""

    conversation: Conversation
    turns: tuple[ConversationTurnView, ...]


def _aware_utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class ReadConversationHistoryService:
    """Assemble a conversation's stored history from canonical records in one read."""

    unit_of_work_factory: ConversationUnitOfWorkFactory
    usage_reader: ResearchUsageReader | None = None
    clock: Callable[[], datetime] = _aware_utc_now

    def read(self, context: WorkspaceContext, conversation_id: UUID) -> ConversationHistory:
        """Return the stored history; stale running turns are recorded as interrupted first."""

        with self.unit_of_work_factory() as unit_of_work:
            conversation = unit_of_work.conversations.get(context, conversation_id)
            if conversation is None:
                raise ConversationNotFoundError("conversation not found")
            unit_of_work.conversations.expire_stale_turns(context, conversation_id, self.clock())
            turns = tuple(unit_of_work.conversations.list_turns(context, conversation_id))
            request_ids = tuple(
                turn.research_request_id for turn in turns if turn.research_request_id is not None
            )
            records = unit_of_work.history.read_turns(context, request_ids)
            referenced = {
                document_id
                for record in records.values()
                for document_id in referenced_document_ids(record)
            }
            active = unit_of_work.history.active_document_ids(context, referenced)

        # One ledger read for all visible requests; removed placeholders have no usage.
        usage = self._usage(
            context,
            {
                turn.research_request_id: turn.submission_key
                for turn in turns
                if turn.research_request_id is not None and turn.research_request_id in records
            },
        )
        return ConversationHistory(
            conversation=conversation,
            turns=tuple(self.turn_view(turn, records, active, usage) for turn in turns),
        )

    @staticmethod
    def turn_view(
        turn: ConversationTurn,
        records: Mapping[UUID, ResearchTurnRecord],
        active: frozenset[UUID],
        usage: Mapping[UUID, ResearchUsageReport] | None,
    ) -> ConversationTurnView:
        record = None if turn.research_request_id is None else records.get(turn.research_request_id)
        if turn.state is ConversationTurnState.REMOVED or record is None:
            return ConversationTurnView(
                turn=turn,
                outcome=ConversationTurnOutcome.REMOVED
                if turn.state is ConversationTurnState.REMOVED
                else ConversationTurnOutcome.ANSWER_UNAVAILABLE,
                question=None,
                answer=None,
                context=None,
                usage_availability=None,
                usage=None,
            )
        outcome, answer = _outcome(turn, record, active)
        report = None if usage is None else usage.get(record.request.id)
        if report is None:
            availability = UsageAvailability.UNAVAILABLE
        elif report.summary is None:
            availability = UsageAvailability.NONE_RECORDED
        else:
            availability = UsageAvailability.RECORDED
        return ConversationTurnView(
            turn=turn,
            outcome=outcome,
            question=record.request.question,
            search_question=(
                record.request.search_question
                if record.filters is not None
                and outcome
                in {
                    ConversationTurnOutcome.ANSWERED,
                    ConversationTurnOutcome.INSUFFICIENT,
                    ConversationTurnOutcome.OUTPUT_NOT_RETAINED,
                }
                else None
            ),
            answer=answer,
            context=_restored_context(record, active),
            usage_availability=availability,
            usage=report,
        )

    def _usage(
        self, context: WorkspaceContext, submission_keys: Mapping[UUID, UUID]
    ) -> Mapping[UUID, ResearchUsageReport] | None:
        """Read every request's usage at once; None means unknown, never zero."""

        if self.usage_reader is None:
            return None
        if not submission_keys:
            return {}
        try:
            return self.usage_reader.reports(
                context, tuple(submission_keys), submission_keys=submission_keys
            )
        except Exception as error:
            # Usage is reported as unknown, never as zero, and never fails the history read.
            logger.warning(
                "conversation.usage_unavailable",
                extra={"exception_type": type(error).__name__},
            )
            return None


def referenced_document_ids(record: ResearchTurnRecord) -> set[UUID]:
    ids = set(record.request.document_ids) | set(record.cited_document_ids)
    if record.filters is not None:
        ids |= set(record.filters.document_ids)
        ids |= {pin.document_id for pin in record.filters.focus_versions}
    return ids


def _outcome(
    turn: ConversationTurn, record: ResearchTurnRecord, active: frozenset[UUID]
) -> tuple[ConversationTurnOutcome, ConversationAnswerView | None]:
    if turn.state is ConversationTurnState.PENDING:
        return ConversationTurnOutcome.RUNNING, None
    if turn.state is ConversationTurnState.FAILED:
        if turn.failure is ConversationTurnFailure.INTERRUPTED:
            return ConversationTurnOutcome.INTERRUPTED, None
        return ConversationTurnOutcome.FAILED, None
    if turn.mode is not ResearchOutputMode.ANSWER:
        return ConversationTurnOutcome.OUTPUT_NOT_RETAINED, None

    answer = record.answer
    if answer is None:
        return ConversationTurnOutcome.ANSWER_UNAVAILABLE, None
    if answer.state is AnswerState.INSUFFICIENT:
        return ConversationTurnOutcome.INSUFFICIENT, _answer_view(answer, ())
    if answer.state is AnswerState.REJECTED:
        return ConversationTurnOutcome.REJECTED, _answer_view(answer, (), record.support_warnings)
    if answer.state is not AnswerState.STREAMED or not record.cited_document_ids <= active:
        # A cited source is being deleted: never show statements derived from it.
        return ConversationTurnOutcome.ANSWER_UNAVAILABLE, None
    if not _evidence_complete(record.statements):
        # Validation stores a supporting span for every statement; a gap means the stored
        # answer can no longer be verified, so it is withheld rather than shown uncited.
        logger.warning("conversation.answer_evidence_incomplete")
        return ConversationTurnOutcome.ANSWER_UNAVAILABLE, None
    return ConversationTurnOutcome.ANSWERED, _answer_view(
        answer, record.statements, record.support_warnings
    )


def _evidence_complete(statements: tuple[ConversationStatementRecord, ...]) -> bool:
    """Require a validated answer to have statements that each cite a supporting span."""

    return bool(statements) and all(
        any(
            citation.relationship is EvidenceRelationship.SUPPORTS
            for citation in statement.citations
        )
        for statement in statements
    )


def _answer_view(
    answer: Answer,
    statements: tuple[ConversationStatementRecord, ...],
    support_warnings: tuple[SupportWarning[WarningPassage], ...] = (),
) -> ConversationAnswerView:
    return ConversationAnswerView(
        state=answer.state,
        coverage=answer.coverage_status,
        statements=statements,
        support_warnings=support_warnings,
        insufficient_message=answer.rendered_text
        if answer.state is AnswerState.INSUFFICIENT
        else None,
        generator_version=answer.generator_version,
        prompt_version=answer.prompt_version,
        completed_at=answer.completed_at,
    )


def _restored_context(
    record: ResearchTurnRecord, active: frozenset[UUID]
) -> RestoredResearchContext:
    request = record.request
    filters = record.filters
    gaps: list[RestoredContextGap] = []
    if filters is None:
        gaps.append(RestoredContextGap.RETRIEVAL_NOT_RECORDED)
    focus = () if filters is None else tuple(pin.document_id for pin in filters.focus_versions)
    document_ids = tuple(
        document_id for document_id in request.document_ids if document_id in active
    )
    focus_ids = tuple(document_id for document_id in focus if document_id in active)
    if len(document_ids) != len(request.document_ids) or len(focus_ids) != len(focus):
        # Dropping a scoped document could broaden the search; the gap forbids silent reuse.
        gaps.append(RestoredContextGap.DOCUMENTS_UNAVAILABLE)
    return RestoredResearchContext(
        document_ids=document_ids,
        focus_document_ids=focus_ids,
        company_id=None if filters is None else filters.company_id,
        company_ids=() if filters is None else filters.company_ids,
        source_authors=() if filters is None else filters.source_authors,
        source_handles=() if filters is None else filters.source_handles,
        source_attribution=None if filters is None else filters.source_attribution,
        source_attribution_kind=None if filters is None else filters.source_attribution_kind,
        published_from=None if filters is None else filters.published_from,
        published_to=None if filters is None else filters.published_to,
        temporal_mode=request.temporal_mode,
        cutoff_at=request.cutoff_at,
        gaps=tuple(gaps),
    )
