"""Domain values and admission contracts for research conversations.

A conversation orders existing immutable research requests. It never copies questions, prompts,
document text, or model output; the derived title is the only text taken from a question, and it
is neutralized when that question is purged.
"""

import re
import unicodedata
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Annotated, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints, model_validator

from investment_research.modules.research.domain import (
    ImmutableResearchModel,
    ResearchOutputMode,
)

CONVERSATION_TITLE_MAX_LENGTH = 120
DERIVED_TITLE_MAX_LENGTH = 80
NEUTRAL_CONVERSATION_TITLE = "Untitled chat"
CONVERSATION_TURN_LIMIT = 200
# A PENDING turn older than this belongs to a crashed or abandoned run and no longer blocks work.
CONVERSATION_TURN_STALE_AFTER = timedelta(minutes=30)

ConversationTitle = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=CONVERSATION_TITLE_MAX_LENGTH,
        pattern=r"^[^\x00-\x1f\x7f]+$",
    ),
]
SubmissionFingerprint = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
_TITLE_TOKEN = re.compile(r"[^\W_]+")
_LETTER_DIGIT_PART = re.compile(r"[^\W\d_]+|\d+")
_POSSESSIVE = re.compile("['\u2019]s\\b")
# Function words carry no question content; every other word, number, ticker, or period does.
_TITLE_STOPWORDS = frozenset(
    {
        "a",
        "about",
        "after",
        "against",
        "all",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "been",
        "before",
        "between",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "during",
        "each",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "me",
        "more",
        "most",
        "my",
        "no",
        "not",
        "of",
        "on",
        "or",
        "our",
        "over",
        "per",
        "should",
        "so",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "to",
        "under",
        "up",
        "vs",
        "versus",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "whom",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)


class ConversationStatus(StrEnum):
    """Visibility state of a conversation; deletion is physical, not a status."""

    ACTIVE = "ACTIVE"


class ConversationTitleSource(StrEnum):
    """Where the current title came from, used to decide neutralization after a purge."""

    DERIVED = "DERIVED"
    EDITED = "EDITED"
    USER = "USER"
    NEUTRAL = "NEUTRAL"

    @property
    def contains_question_content(self) -> bool:
        """Return whether the title may still contain text taken from the first question."""

        return self in {ConversationTitleSource.DERIVED, ConversationTitleSource.EDITED}


class ConversationTurnState(StrEnum):
    """Content-free lifecycle of one submitted turn."""

    PENDING = "PENDING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    REMOVED = "REMOVED"

    def can_transition_to(self, target: Self) -> bool:
        """Return whether the target is a permitted next turn state."""

        transitions = {
            ConversationTurnState.PENDING: {
                ConversationTurnState.COMPLETED,
                ConversationTurnState.FAILED,
                ConversationTurnState.REMOVED,
            },
            ConversationTurnState.COMPLETED: {ConversationTurnState.REMOVED},
            ConversationTurnState.FAILED: {ConversationTurnState.REMOVED},
        }
        return target in transitions.get(self, set())


class ConversationTurnFailure(StrEnum):
    """Content-free reason recorded for a failed turn."""

    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    CONTEXT_LIMIT = "CONTEXT_LIMIT"
    SOURCE_CONFLICT = "SOURCE_CONFLICT"
    INTERRUPTED = "INTERRUPTED"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class ConversationError(ValueError):
    """Base class for conversation admission and lifecycle failures."""


class ConversationNotFoundError(ConversationError):
    """The conversation does not exist in the trusted workspace."""


class ConversationSubmissionConflictError(ConversationError):
    """A submission key was reused with different input or lost an admission race."""


class ConversationStaleHistoryError(ConversationError):
    """The submission was prepared against an outdated turn history."""


class ConversationBusyError(ConversationError):
    """A turn of this conversation is still running."""


class ConversationTurnLimitError(ConversationError):
    """The conversation reached its bounded number of turns."""


class Conversation(ImmutableResearchModel):
    """Workspace-scoped container that orders related research requests."""

    id: UUID
    workspace_id: UUID
    title: ConversationTitle
    title_source: ConversationTitleSource
    status: ConversationStatus = ConversationStatus.ACTIVE
    created_at: AwareDatetime
    last_activity_at: AwareDatetime

    @model_validator(mode="after")
    def require_ordered_activity(self) -> Self:
        if self.last_activity_at < self.created_at:
            raise ValueError("last activity cannot precede creation")
        return self


class ConversationTurn(ImmutableResearchModel):
    """Ordered membership of one immutable research request in a conversation."""

    id: UUID
    workspace_id: UUID
    conversation_id: UUID
    inherits_question: bool = Field(default=False, exclude=True)
    ordinal: int = Field(ge=0, lt=CONVERSATION_TURN_LIMIT)
    mode: ResearchOutputMode
    state: ConversationTurnState
    failure: ConversationTurnFailure | None = None
    research_request_id: UUID | None
    submission_key: UUID
    input_fingerprint: SubmissionFingerprint | None
    created_at: AwareDatetime
    completed_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def require_consistent_state(self) -> Self:
        removed = self.state is ConversationTurnState.REMOVED
        if removed != (self.research_request_id is None):
            raise ValueError("only a removed turn has no research request")
        if removed != (self.input_fingerprint is None):
            raise ValueError("only a removed turn has no input fingerprint")
        if self.state is ConversationTurnState.PENDING and self.completed_at is not None:
            raise ValueError("a pending turn is not completed")
        if self.state in {ConversationTurnState.COMPLETED, ConversationTurnState.FAILED} and (
            self.completed_at is None
        ):
            raise ValueError("a terminal turn requires completed_at")
        if not removed and (self.state is ConversationTurnState.FAILED) != (
            self.failure is not None
        ):
            raise ValueError("only a failed turn records a failure")
        if self.completed_at is not None and self.completed_at < self.created_at:
            raise ValueError("completion cannot precede creation")
        return self

    def is_running(self, now: datetime) -> bool:
        """Return whether this turn still blocks new turns and deletion."""

        return (
            self.state is ConversationTurnState.PENDING
            and now - self.created_at < CONVERSATION_TURN_STALE_AFTER
        )


class ConversationTurnAdmission(ImmutableResearchModel):
    """Server-prepared membership staged in the same transaction as its research request."""

    turn_id: UUID
    conversation_id: UUID
    starts_conversation: bool
    title: ConversationTitle | None = None
    ordinal: int = Field(ge=0, lt=CONVERSATION_TURN_LIMIT)
    mode: ResearchOutputMode
    submission_key: UUID
    input_fingerprint: SubmissionFingerprint
    # Server-only precondition, rechecked under the conversation lock.
    previous_request_id: UUID | None = None
    resolved_question: str | None = None

    @model_validator(mode="after")
    def require_consistent_start(self) -> Self:
        if self.starts_conversation != (self.ordinal == 0):
            raise ValueError("only the first turn starts a conversation")
        if self.starts_conversation != (self.title is not None):
            raise ValueError("a derived title is required exactly when starting")
        return self


def derive_conversation_title(question: str) -> str:
    """Return a short single-line title from the first accepted question."""

    collapsed = " ".join(question.split())
    if len(collapsed) <= DERIVED_TITLE_MAX_LENGTH:
        return collapsed or NEUTRAL_CONVERSATION_TITLE
    cut = collapsed[: DERIVED_TITLE_MAX_LENGTH - 1]
    boundary = cut.rfind(" ")
    if boundary >= DERIVED_TITLE_MAX_LENGTH // 2:
        cut = cut[:boundary]
    return f"{cut.rstrip()}…"


def _content_tokens(text: str) -> frozenset[str]:
    """Return case-folded content words, numbers, tickers, and their letter/digit parts."""

    normalized = _POSSESSIVE.sub("", unicodedata.normalize("NFKC", text).casefold())
    tokens: set[str] = set()
    for token in _TITLE_TOKEN.findall(normalized):
        if token in _TITLE_STOPWORDS:
            continue
        tokens.add(token)
        # "FY2026" in a question still leaks through a title that says "2026".
        tokens.update(
            part
            for part in _LETTER_DIGIT_PART.findall(token)
            if len(part) > 1 and part not in _TITLE_STOPWORDS
        )
    return frozenset(tokens)


def title_shares_question_content(title: str, question: str) -> bool:
    """Conservatively detect whether a renamed title still carries content of the question.

    Any shared non-function word counts, including short tickers and periods such as "AMD" or
    "Q3". A false positive only neutralizes a user title after its source question is purged; a
    false negative would keep deleted question content, so the check errs toward neutralizing.
    """

    return not _content_tokens(title).isdisjoint(_content_tokens(question))
