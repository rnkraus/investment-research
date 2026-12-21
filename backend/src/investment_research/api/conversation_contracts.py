"""Strict conversation HTTP contracts and bounded canonical continuation encoding.

Conversation reads return stored records only. Outputs that were never stored (prompt exports and
sources-only lists) and turns removed by a document deletion are marked explicitly instead of
being rebuilt, so loading a chat never calls a provider.
"""

from base64 import b64decode, urlsafe_b64encode
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from investment_research.api.contracts import (
    CoverageStatus,
    EvidenceRelationship,
    Question,
    ResearchRequestContext,
    RetrievalUsageStatus,
    StrictContract,
)
from investment_research.modules.operations.domain import ResearchModelUse, ResearchUsageSummary
from investment_research.modules.research.chat_context import History
from investment_research.modules.research.conversation_history import (
    ConversationAnswerView,
    ConversationHistory,
    ConversationTurnOutcome,
    ConversationTurnView,
    RestoredContextGap,
    RestoredResearchContext,
    UsageAvailability,
)
from investment_research.modules.research.conversation_records import SupportWarning, WarningPassage
from investment_research.modules.research.conversations import (
    CONVERSATION_TURN_LIMIT,
    Conversation,
    ConversationTitle,
    ConversationTurnFailure,
    ConversationTurnState,
)
from investment_research.modules.research.domain import AnswerState, ResearchOutputMode
from investment_research.modules.research.follow_up import FollowUpResolution


class ResolveIncognitoInput(StrictContract):
    question: Question
    previous_search: Question
    history: History = Field(default=(), repr=False)
    context: ResearchRequestContext = Field(default_factory=ResearchRequestContext)
    submission_key: UUID
    ai_assisted: bool = Field(default=False, strict=True)


class ResolveConversationInput(StrictContract):
    question: Question
    expected_ordinal: int = Field(ge=0, le=CONVERSATION_TURN_LIMIT)
    context: ResearchRequestContext = Field(default_factory=ResearchRequestContext)
    reset_context: bool = False


class ConversationPreview(StrictContract):
    expected_ordinal: int
    preview_token: str
    resolution: FollowUpResolution
    rewrite_eligible: bool = False


CONVERSATION_CURSOR_MAX_LENGTH = 512
ConversationCursorToken = Annotated[
    str,
    StringConstraints(
        strict=True,
        min_length=1,
        max_length=CONVERSATION_CURSOR_MAX_LENGTH,
        pattern=r"^[A-Za-z0-9_-]+$",
    ),
]


class InvalidConversationCursorError(ValueError):
    """An untrusted continuation token is malformed or not canonical."""


class ConversationListQuery(BaseModel):
    """Public listing fields; scope always comes from the trusted server context."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    page_size: int = Field(default=20, ge=1, le=100)
    cursor: ConversationCursorToken | None = None


class ConversationListCursor(BaseModel):
    """Internal continuation anchor: the last item's activity time and identifier."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    v: Literal[1] = 1
    last_activity_at: AwareDatetime
    id: UUID


class ConversationSummary(StrictContract):
    """List metadata only; questions and answers are read from the detail endpoint."""

    id: UUID
    title: str
    created_at: AwareDatetime
    last_activity_at: AwareDatetime


class ConversationPage(StrictContract):
    """One page by latest activity, newest first, with identifier as tie breaker."""

    items: tuple[ConversationSummary, ...] = Field(max_length=100)
    next_cursor: ConversationCursorToken | None = None


class ConversationRenameInput(StrictContract):
    """A user-chosen title, trimmed and limited like every stored title."""

    title: ConversationTitle


class ConversationCitation(StrictContract):
    """Reference to an evidence span; resolve its text through the evidence-span endpoint."""

    evidence_span_id: UUID
    sec_source: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    relationship: EvidenceRelationship
    display_order: int = Field(ge=0)


class ConversationStatement(StrictContract):
    """One validated statement of a stored answer."""

    statement_id: UUID
    order: int = Field(ge=0)
    text: str
    citations: tuple[ConversationCitation, ...]


class ConversationAnswer(StrictContract):
    """The latest stored answer version as validated when it was produced."""

    validation: Literal["VALIDATED", "INSUFFICIENT", "REJECTED"]
    coverage: CoverageStatus | None
    statements: tuple[ConversationStatement, ...]
    support_warnings: tuple[SupportWarning[WarningPassage], ...] = Field(
        default_factory=tuple, exclude_if=lambda items: not items
    )
    insufficient_message: str | None = None
    generator_version: str
    prompt_version: str
    completed_at: AwareDatetime | None


class ConversationTurnContext(StrictContract):
    """The explicit filters a turn ran with, limited to documents that are still active.

    ``restorable`` is false when the stored scope cannot be reproduced exactly; a client must not
    resubmit such a context unchanged, because dropping documents could broaden the search.
    """

    filters: ResearchRequestContext
    restorable: bool
    gaps: tuple[RestoredContextGap, ...]


class ConversationTurnUsage(StrictContract):
    """Recorded provider usage; UNAVAILABLE means unknown, never zero."""

    status: RetrievalUsageStatus
    summary: ResearchUsageSummary | None = None
    models: tuple[ResearchModelUse, ...] = ()


class ConversationTurnResult(StrictContract):
    """One stored turn; removed turns carry only position, mode, state, and timestamps."""

    id: UUID
    ordinal: int = Field(ge=0, lt=CONVERSATION_TURN_LIMIT)
    mode: ResearchOutputMode
    state: ConversationTurnState
    failure: ConversationTurnFailure | None
    outcome: ConversationTurnOutcome
    output_retained: bool = Field(
        description=(
            "false when the turn's output cannot be shown again: prompt exports and "
            "sources-only results are never stored, and removed or unavailable answers "
            "are not rebuilt"
        )
    )
    research_request_id: UUID | None
    question: str | None
    search_question: str | None
    answer: ConversationAnswer | None
    context: ConversationTurnContext | None
    usage: ConversationTurnUsage | None
    created_at: AwareDatetime
    completed_at: AwareDatetime | None


class ConversationDetail(StrictContract):
    """One conversation and its full ordered history, read without provider calls."""

    id: UUID
    title: str
    created_at: AwareDatetime
    last_activity_at: AwareDatetime
    turns: tuple[ConversationTurnResult, ...] = Field(max_length=CONVERSATION_TURN_LIMIT)


def encode_conversation_cursor(last_activity_at: datetime, conversation_id: UUID) -> str:
    """Encode only the version and the canonical anchor of the last returned item."""

    cursor = ConversationListCursor(last_activity_at=last_activity_at, id=conversation_id)
    return urlsafe_b64encode(cursor.model_dump_json().encode("utf-8")).decode("ascii").rstrip("=")


def decode_conversation_cursor(token: str) -> tuple[datetime, UUID]:
    """Bound parsing and reject malformed or noncanonical tokens uniformly."""

    if not token or len(token) > CONVERSATION_CURSOR_MAX_LENGTH:
        raise InvalidConversationCursorError("conversation cursor is invalid")
    try:
        raw = b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
        cursor = ConversationListCursor.model_validate_json(raw)
        if encode_conversation_cursor(cursor.last_activity_at, cursor.id) != token:
            raise ValueError("noncanonical conversation cursor")
    except ValueError:
        raise InvalidConversationCursorError("conversation cursor is invalid") from None
    return cursor.last_activity_at, cursor.id


def to_conversation_summary(conversation: Conversation) -> ConversationSummary:
    """Expose list metadata only."""

    return ConversationSummary(
        id=conversation.id,
        title=conversation.title,
        created_at=conversation.created_at,
        last_activity_at=conversation.last_activity_at,
    )


def to_conversation_detail(history: ConversationHistory) -> ConversationDetail:
    """Translate a stored history into its public contract without adding any content."""

    conversation = history.conversation
    return ConversationDetail(
        id=conversation.id,
        title=conversation.title,
        created_at=conversation.created_at,
        last_activity_at=conversation.last_activity_at,
        turns=tuple(_turn(view) for view in history.turns),
    )


_ANSWER_VALIDATION: dict[AnswerState, Literal["VALIDATED", "INSUFFICIENT", "REJECTED"]] = {
    AnswerState.STREAMED: "VALIDATED",
    AnswerState.INSUFFICIENT: "INSUFFICIENT",
    AnswerState.REJECTED: "REJECTED",
}
_USAGE_STATUS = {
    UsageAvailability.RECORDED: RetrievalUsageStatus.RECORDED,
    UsageAvailability.NONE_RECORDED: RetrievalUsageStatus.NONE_RECORDED,
    UsageAvailability.UNAVAILABLE: RetrievalUsageStatus.UNAVAILABLE,
}


def _turn(view: ConversationTurnView) -> ConversationTurnResult:
    turn = view.turn
    return ConversationTurnResult(
        id=turn.id,
        ordinal=turn.ordinal,
        mode=turn.mode,
        state=turn.state,
        failure=turn.failure,
        outcome=view.outcome,
        output_retained=view.answer is not None,
        research_request_id=turn.research_request_id,
        question=view.question,
        search_question=view.search_question,
        answer=None if view.answer is None else _answer(view.answer),
        context=None if view.context is None else _context(view.context),
        usage=None
        if view.usage_availability is None
        else ConversationTurnUsage(
            status=_USAGE_STATUS[view.usage_availability],
            summary=None if view.usage is None else view.usage.summary,
            models=() if view.usage is None else view.usage.models,
        ),
        created_at=turn.created_at,
        completed_at=turn.completed_at,
    )


def _answer(answer: ConversationAnswerView) -> ConversationAnswer:
    return ConversationAnswer(
        validation=_ANSWER_VALIDATION[answer.state],
        coverage=None if answer.coverage is None else CoverageStatus(answer.coverage.value),
        statements=tuple(
            ConversationStatement(
                statement_id=statement.statement_id,
                order=statement.ordinal,
                text=statement.text,
                citations=tuple(
                    ConversationCitation(
                        evidence_span_id=citation.evidence_span_id,
                        sec_source=citation.sec_answer_id,
                        relationship=EvidenceRelationship(citation.relationship.value),
                        display_order=citation.display_order,
                    )
                    for citation in statement.citations
                ),
            )
            for statement in answer.statements
        ),
        support_warnings=answer.support_warnings,
        insufficient_message=answer.insufficient_message,
        generator_version=answer.generator_version,
        prompt_version=answer.prompt_version,
        completed_at=answer.completed_at,
    )


def _context(context: RestoredResearchContext) -> ConversationTurnContext:
    return ConversationTurnContext(
        filters=ResearchRequestContext(
            document_ids=context.document_ids,
            focus_document_ids=context.focus_document_ids or None,
            company_id=context.company_id,
            company_ids=context.company_ids,
            source_authors=context.source_authors,
            source_handles=context.source_handles,
            source_attribution=context.source_attribution,
            source_attribution_kind=context.source_attribution_kind,
            published_from=context.published_from,
            published_to=context.published_to,
            temporal_mode=context.temporal_mode,
            cutoff_at=context.cutoff_at,
        ),
        restorable=not context.gaps,
        gaps=context.gaps,
    )
