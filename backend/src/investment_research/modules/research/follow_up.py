"""Deterministic follow-up resolution for conversation turns (P2.5 D1.1, English only).

The resolver turns a period follow-up such as "And in 2027?" into a standalone search question by
a minimal substitution in the immediately preceding user question. It is pure: no I/O, logging,
provider call, or entity extraction. Only user questions and explicit filters are inputs; answers
are not part of the contract, so conversation history can never become evidence.

Rules, in order of precedence:

- Only the latest prior turn can be a referent. When it is removed, running, failed, rejected, or
  unavailable, a follow-up needs clarification; older turns are never searched for a substitute.
- Only follow-ups that consist of a reporting period are resolved. Other questions that depend on
  earlier turns ("What about their margins?", "Which of those risks ...?") need clarification;
  word count alone never decides this.
- Period expressions stay verbatim, so ranges and "fiscal year" keep their meaning. They never
  become publication bounds or a temporal cutoff. Unsupported constructions need clarification.
- Omitted scope fields inherit from the referent turn; supplied and cleared fields win. A company
  change drops an inherited focus, never silently widens an inherited exclusive document scope,
  and never reuses earlier wording, which may name the previous company in any spelling.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from types import MappingProxyType
from uuid import UUID

from investment_research.modules.documents.domain import SourceAttributionKind
from investment_research.modules.research.conversation_history import (
    ConversationTurnOutcome,
    RestoredResearchContext,
)
from investment_research.modules.research.conversations import CONVERSATION_TURN_LIMIT
from investment_research.modules.research.domain import TemporalMode

FOLLOW_UP_QUESTION_LIMIT = 2_000
FOCUS_DOCUMENT_LIMIT = 3


class FollowUpDecision(StrEnum):
    """How the accepted question relates to the conversation."""

    STANDALONE = "STANDALONE"
    RESOLVED = "RESOLVED"
    CLARIFICATION_REQUIRED = "CLARIFICATION_REQUIRED"


class ClarificationReason(StrEnum):
    """Why the resolver refuses to guess."""

    QUESTION_TOO_LONG = "QUESTION_TOO_LONG"
    NO_REFERENT = "NO_REFERENT"
    REFERENT_UNAVAILABLE = "REFERENT_UNAVAILABLE"
    AMBIGUOUS_REFERENCE = "AMBIGUOUS_REFERENCE"
    AMBIGUOUS_PERIOD = "AMBIGUOUS_PERIOD"
    SCOPE_UNAVAILABLE = "SCOPE_UNAVAILABLE"
    SCOPE_CONFLICT = "SCOPE_CONFLICT"
    COMPANY_CONFLICT = "COMPANY_CONFLICT"


class FieldOrigin(StrEnum):
    """Where a resolved value comes from."""

    QUESTION = "QUESTION"
    EXPLICIT = "EXPLICIT"
    CLEARED = "CLEARED"
    INHERITED = "INHERITED"
    COMBINED = "COMBINED"
    INVALIDATED = "INVALIDATED"
    DEFAULT = "DEFAULT"
    UNKNOWN = "UNKNOWN"


class ScopeField(StrEnum):
    """Independently editable groups of explicit research filters."""

    DOCUMENTS = "DOCUMENTS"
    FOCUS = "FOCUS"
    COMPANY = "COMPANY"
    SOURCE_ATTRIBUTION = "SOURCE_ATTRIBUTION"
    PUBLICATION = "PUBLICATION"
    TEMPORAL = "TEMPORAL"


# Turns whose user question may serve as a referent. Answers are never read.
ELIGIBLE_REFERENT_OUTCOMES = frozenset(
    {
        ConversationTurnOutcome.ANSWERED,
        ConversationTurnOutcome.INSUFFICIENT,
        ConversationTurnOutcome.OUTPUT_NOT_RETAINED,
    }
)


@dataclass(frozen=True, slots=True)
class ResearchScope:
    """Explicit research filters; reporting periods are deliberately not part of it."""

    document_ids: tuple[UUID, ...] = ()
    focus_document_ids: tuple[UUID, ...] = ()
    company_id: UUID | None = None
    source_attribution: str | None = None
    source_attribution_kind: SourceAttributionKind | None = None
    published_from: date | None = None
    published_to: date | None = None
    temporal_mode: TemporalMode = TemporalMode.CURRENT
    cutoff_at: datetime | None = None

    def __post_init__(self) -> None:
        if len(set(self.document_ids)) != len(self.document_ids):
            raise ValueError("document_ids must be unique")
        focus = self.focus_document_ids
        if len(set(focus)) != len(focus) or len(focus) > FOCUS_DOCUMENT_LIMIT:
            raise ValueError("invalid focus selection")
        if self.document_ids and not set(focus) <= set(self.document_ids):
            raise ValueError("focus documents must be inside the document selection")
        if self.source_attribution_kind is not None and self.source_attribution is None:
            raise ValueError("source_attribution_kind requires source_attribution")
        if (
            self.published_from is not None
            and self.published_to is not None
            and self.published_from > self.published_to
        ):
            raise ValueError("published_from must not follow published_to")
        if (self.temporal_mode is TemporalMode.CURRENT) != (self.cutoff_at is None):
            raise ValueError("cutoff_at is required exactly for historical temporal modes")

    @classmethod
    def from_restored(cls, context: RestoredResearchContext) -> ResearchScope | None:
        """Return a stored turn's scope only when it can be reproduced exactly."""

        if context.gaps:
            return None
        return cls(
            document_ids=context.document_ids,
            focus_document_ids=context.focus_document_ids,
            company_id=context.company_id,
            source_attribution=context.source_attribution,
            source_attribution_kind=context.source_attribution_kind,
            published_from=context.published_from,
            published_to=context.published_to,
            temporal_mode=context.temporal_mode,
            cutoff_at=context.cutoff_at,
        )


SCOPE_FIELD_ATTRIBUTES: Mapping[ScopeField, tuple[str, ...]] = MappingProxyType(
    {
        ScopeField.DOCUMENTS: ("document_ids",),
        ScopeField.FOCUS: ("focus_document_ids",),
        ScopeField.COMPANY: ("company_id",),
        ScopeField.SOURCE_ATTRIBUTION: ("source_attribution", "source_attribution_kind"),
        ScopeField.PUBLICATION: ("published_from", "published_to"),
        ScopeField.TEMPORAL: ("temporal_mode", "cutoff_at"),
    }
)
_DEFAULT_SCOPE = ResearchScope()


@dataclass(frozen=True, slots=True)
class PriorTurn:
    """One earlier turn as the resolver may see it: the user's question, never the answer."""

    turn_id: UUID
    ordinal: int
    outcome: ConversationTurnOutcome
    question: str | None
    # The standalone question this turn actually searched, when known; required to chain.
    search_question: str | None = None
    scope: ResearchScope | None = None

    def __post_init__(self) -> None:
        if self.ordinal < 0:
            raise ValueError("ordinal must not be negative")
        if self.outcome is ConversationTurnOutcome.REMOVED:
            if (self.question, self.search_question, self.scope) != (None, None, None):
                raise ValueError("a removed turn carries no question or scope")
        elif self.question is None or not self.question.strip():
            raise ValueError("a stored turn carries its original question")


@dataclass(frozen=True, slots=True)
class FollowUpInput:
    """The accepted question with explicit filter edits and bounded prior turns.

    A scope field in ``supplied`` takes its value from ``scope``; one in ``cleared`` is reset to
    no filter; any other field is omitted and may be inherited from the referent turn.
    ``reset_context`` starts a fresh context: nothing is inherited.
    """

    question: str
    scope: ResearchScope = field(default_factory=ResearchScope)
    supplied: frozenset[ScopeField] = frozenset()
    cleared: frozenset[ScopeField] = frozenset()
    reset_context: bool = False
    prior_turns: tuple[PriorTurn, ...] = ()

    def __post_init__(self) -> None:
        if not self.question.strip() or len(self.question) > FOLLOW_UP_QUESTION_LIMIT:
            raise ValueError("question must be non-empty and bounded")
        if self.supplied & self.cleared:
            raise ValueError("a scope field cannot be supplied and cleared at once")
        if len(self.prior_turns) > CONVERSATION_TURN_LIMIT:
            raise ValueError("too many prior turns")
        ordinals = [turn.ordinal for turn in self.prior_turns]
        if ordinals != sorted(set(ordinals)):
            raise ValueError("prior turns must be in strictly increasing order")


@dataclass(frozen=True, slots=True)
class ResolvedField[T]:
    """A resolved value with its origin; the turn reference is set for inherited values."""

    value: T | None
    origin: FieldOrigin
    source_turn_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class FollowUpResolution:
    """Typed result; the original question is kept unchanged beside the search question."""

    decision: FollowUpDecision
    original_question: str
    search_question: str | None
    referent_turn_id: UUID | None
    # D1.1 extracts no topics: the value stays None and the origin says where the subject lives.
    topic: ResolvedField[str]
    reporting_period: ResolvedField[tuple[str, ...]]
    company: ResolvedField[UUID]
    scope: ResearchScope | None
    scope_origins: Mapping[ScopeField, FieldOrigin]
    clarification: ClarificationReason | None = None


# --- Question analysis --------------------------------------------------------------------------
#
# A small vocabulary, not a parser: questions are split into tokens, reporting periods are found
# as runs of period tokens and a few qualifiers, and everything the rules do not cover leads to a
# clarification. Richer interpretation is left to an optional later rewriting step.

_TOKEN = re.compile(r"\S+")
_EDGE_PUNCTUATION = "?!.,;:()[]{}\"'\u201c\u201d\u2018\u2019"
_YEAR = re.compile(r"(?:fy)?20\d{2}", re.IGNORECASE)
_QUARTER = re.compile(r"q[1-4]|[1-4]q", re.IGNORECASE)
_YEAR_RANGE = re.compile(r"(?:fy)?20\d{2}[-\u2013](?:fy)?(?:20)?\d{2}", re.IGNORECASE)
# Period-like tokens the rules cannot interpret safely, such as "H1", "Q3/2026", or "2026/27".
_UNSUPPORTED_PERIOD = re.compile(r"20\d{2}|^[qh][1-4]", re.IGNORECASE)

# Words that may surround period tokens inside one period expression.
_PERIOD_QUALIFIERS = frozenset({"fiscal", "calendar", "year", "fy"})
_PERIOD_CONNECTORS = frozenset({"to", "through", "and", "or", "-", "\u2013"})
# Words that may precede the period expression of a period-only follow-up.
_FOLLOW_UP_LEAD = frozenset(
    {"and", "also", "then", "or", "what", "about", "how", "same", "for", "in", "of", "the"}
)
_CONTINUATION_STARTS = (
    ("and",), ("also",), ("or",), ("then",), ("what", "about"), ("how", "about"),
)  # fmt: skip
# Words that point back to earlier turns wherever they appear.
_ANAPHORS = frozenset({"those", "these", "aforementioned", "same"})
# Pronouns that need an antecedent; they count only when the question names none before them.
_PRONOUNS = frozenset(
    {"it", "its", "they", "them", "their", "theirs", "he", "him", "his", "she", "her", "hers"}
)
_AUXILIARIES = frozenset(
    {"is", "was", "are", "were", "do", "does", "did", "has", "have", "had", "will", "would",
     "can", "could", "should", "might"}
)  # fmt: skip


class _Kind(StrEnum):
    YEAR = "YEAR"
    QUARTER = "QUARTER"
    RANGE = "RANGE"


@dataclass(frozen=True, slots=True)
class _Token:
    text: str
    start: int
    end: int
    kind: _Kind | None
    unsupported_period: bool

    @property
    def word(self) -> str:
        return self.text.casefold()

    @property
    def in_period_vocabulary(self) -> bool:
        return (
            self.kind is not None
            or self.word in _PERIOD_QUALIFIERS
            or self.word in _PERIOD_CONNECTORS
        )


@dataclass(frozen=True, slots=True)
class _Period:
    """One period expression, kept verbatim, such as ``Q3 2026`` or ``fiscal year 2027``."""

    tokens: tuple[_Token, ...]
    text: str

    @property
    def start(self) -> int:
        return self.tokens[0].start

    @property
    def end(self) -> int:
        return self.tokens[-1].end

    def only(self, kind: _Kind) -> _Token | None:
        """The single token of this kind, when the expression holds exactly one."""

        matches = [token for token in self.tokens if token.kind is kind]
        return matches[0] if len(matches) == 1 else None

    @property
    def is_single(self) -> bool:
        """At most one quarter and one year, without ranges or connectors."""

        kinds = [token.kind for token in self.tokens if token.kind is not None]
        return (
            _Kind.RANGE not in kinds
            and kinds.count(_Kind.YEAR) <= 1
            and kinds.count(_Kind.QUARTER) <= 1
            and not any(token.word in _PERIOD_CONNECTORS for token in self.tokens)
        )

    @property
    def is_bare(self) -> bool:
        """A single year or quarter token with nothing else, such as ``2027`` or ``Q4``."""

        return len(self.tokens) == 1 and not self.tokens[0].word.startswith("fy")


class _Shape(StrEnum):
    STANDALONE = "STANDALONE"
    PERIOD_FOLLOW_UP = "PERIOD_FOLLOW_UP"
    UNSUPPORTED_PERIOD = "UNSUPPORTED_PERIOD"
    CONTEXT_DEPENDENT = "CONTEXT_DEPENDENT"


@dataclass(frozen=True, slots=True)
class _Analysis:
    text: str
    tokens: tuple[_Token, ...]
    periods: tuple[_Period, ...]
    shape: _Shape

    @property
    def has_unsupported_period(self) -> bool:
        return any(token.unsupported_period for token in self.tokens)


def _unresolved_pronoun(tokens: tuple[_Token, ...]) -> bool:
    """Whether the first pronoun lacks a possible antecedent earlier in the same question.

    A capitalized word after the first word and before the pronoun ("How did Vertiv grow its
    sales?") may be its antecedent; a later word ("How did they grow AI sales?") cannot be.
    """

    for index, token in enumerate(tokens):
        if token.word in _PRONOUNS:
            return not any(
                candidate.kind is None
                and not candidate.unsupported_period
                and candidate.text[:1].isupper()
                and candidate.word not in {"i", "fy"}
                for candidate in tokens[1:index]
            )
    return False


def _demonstrative_that(tokens: tuple[_Token, ...]) -> bool:
    """Whether "that" points back: as the last word or right after an auxiliary verb.

    "What caused that?" and "What does that mean?" point back; "What did Vertiv say that it
    expects?" uses "that" as a conjunction and does not.
    """

    for index, token in enumerate(tokens):
        if token.word != "that":
            continue
        if index == len(tokens) - 1 or (index > 0 and tokens[index - 1].word in _AUXILIARIES):
            return True
    return False


def _kind(text: str) -> _Kind | None:
    if _YEAR.fullmatch(text):
        return _Kind.YEAR
    if _QUARTER.fullmatch(text):
        return _Kind.QUARTER
    if _YEAR_RANGE.fullmatch(text):
        return _Kind.RANGE
    return None


def _tokens(text: str) -> tuple[_Token, ...]:
    tokens = []
    for match in _TOKEN.finditer(text):
        raw = match.group()
        start = match.start() + (len(raw) - len(raw.lstrip(_EDGE_PUNCTUATION)))
        core = raw.strip(_EDGE_PUNCTUATION)
        for suffix in ("'s", "\u2019s"):
            if core.casefold().endswith(suffix):
                core = core[: -len(suffix)]
        if not core:
            continue
        kind = _kind(core)
        unsupported = kind is None and bool(_UNSUPPORTED_PERIOD.search(core))
        tokens.append(_Token(core, start, start + len(core), kind, unsupported))
    return tuple(tokens)


def _periods(text: str, tokens: tuple[_Token, ...]) -> tuple[_Period, ...]:
    """Maximal runs of period vocabulary that start at a qualifier or period and end at a period."""

    periods = []
    run: list[_Token] = []
    for token in (*tokens, None):
        if token is not None and token.in_period_vocabulary:
            run.append(token)
            continue
        while run and (run[0].kind is None and run[0].word not in _PERIOD_QUALIFIERS):
            run.pop(0)
        while run and run[-1].kind is None:
            run.pop()
        if run:
            periods.append(_Period(tuple(run), text[run[0].start : run[-1].end]))
        run = []
    return tuple(periods)


def _starts_with_continuation(words: tuple[str, ...]) -> bool:
    return any(words[: len(start)] == start for start in _CONTINUATION_STARTS)


def _analyze(text: str) -> _Analysis:
    tokens = _tokens(text)
    periods = _periods(text, tokens)
    words = tuple(token.word for token in tokens)
    in_period = {id(token) for period in periods for token in period.tokens}
    rest = [token for token in tokens if id(token) not in in_period]
    lead_only = all(token.word in _FOLLOW_UP_LEAD for token in rest if not token.unsupported_period)
    last_is_period = bool(tokens) and (id(tokens[-1]) in in_period or tokens[-1].unsupported_period)

    if lead_only and last_is_period and any(token.unsupported_period for token in rest):
        shape = _Shape.UNSUPPORTED_PERIOD
    elif lead_only and len(periods) == 1 and id(tokens[-1]) in in_period:
        shape = _Shape.PERIOD_FOLLOW_UP
    elif (
        _starts_with_continuation(words)
        or any(word in _ANAPHORS for word in words)
        or _unresolved_pronoun(tokens)
        or _demonstrative_that(tokens)
    ):
        shape = _Shape.CONTEXT_DEPENDENT
    else:
        shape = _Shape.STANDALONE
    return _Analysis(text, tokens, periods, shape)


# --- Period substitution ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Substitution:
    question: str
    origin: FieldOrigin


def _replace(text: str, start: int, end: int, value: str) -> str:
    return text[:start] + value + text[end:]


def _substitute(referent: _Analysis, follow_up: _Period) -> _Substitution | None:
    """Apply the follow-up's period with the smallest change, or None when that would be a guess.

    A bare year or quarter keeps the rest of the referent's period ("Q3 2026" + "2027" gives
    "Q3 2027"; "FY2026" + "2027" gives "FY2027"). Any other expression replaces the referent's
    period verbatim, so ranges and qualifiers such as "fiscal year" keep their meaning.
    """

    if referent.has_unsupported_period or len(referent.periods) > 1:
        # "A 2026 release forecasting 2027": which period the follow-up replaces is unclear.
        return None
    if not referent.periods:
        body = referent.text.rstrip()
        stripped = body.rstrip("?!.")
        tail = body[len(stripped) :]
        return _Substitution(f"{stripped} in {follow_up.text}{tail}", FieldOrigin.QUESTION)

    (old,) = referent.periods
    if not old.is_single:
        return None
    text = referent.text
    old_year, old_quarter = old.only(_Kind.YEAR), old.only(_Kind.QUARTER)
    new = follow_up.tokens[0]
    if follow_up.is_bare and new.kind is _Kind.YEAR:
        if old_year is None:
            assert old_quarter is not None
            return _Substitution(
                _replace(text, old_quarter.end, old_quarter.end, f" {new.text}"),
                FieldOrigin.COMBINED,
            )
        replaced = _replace(text, old_year.end - 4, old_year.end, new.text)
        kept_context = old.tokens != (old_year,) or old_year.word.startswith("fy")
        return _Substitution(
            replaced, FieldOrigin.COMBINED if kept_context else FieldOrigin.QUESTION
        )
    if follow_up.is_bare and new.kind is _Kind.QUARTER:
        if old_quarter is not None:
            replaced = _replace(text, old_quarter.start, old_quarter.end, new.text)
            origin = FieldOrigin.QUESTION if old.tokens == (old_quarter,) else FieldOrigin.COMBINED
            return _Substitution(replaced, origin)
        return _Substitution(
            _replace(text, old.start, old.start, f"{new.text} "), FieldOrigin.COMBINED
        )
    names_quarter = any(token.kind is _Kind.QUARTER for token in follow_up.tokens)
    if old_quarter is not None and not follow_up.is_single and not names_quarter:
        # "Q3 2026" -> "2027 to 2029": whether quarters or whole years are meant is unclear.
        return None
    return _Substitution(_replace(text, old.start, old.end, follow_up.text), FieldOrigin.QUESTION)


# --- Scope inheritance --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _ScopeOutcome:
    scope: ResearchScope | None
    origins: Mapping[ScopeField, FieldOrigin]
    issue: ClarificationReason | None
    # An explicit company filter that differs from the inherited one.
    company_changed: bool = False


def _values(scope: ResearchScope, scope_field: ScopeField) -> dict[str, object]:
    return {name: getattr(scope, name) for name in SCOPE_FIELD_ATTRIBUTES[scope_field]}


def _resolve_scope(request: FollowUpInput, referent: PriorTurn | None) -> _ScopeOutcome:
    """Combine supplied, cleared, and inherited filters without silently widening them."""

    inherit_from = None if request.reset_context else referent
    omitted = [
        scope_field
        for scope_field in ScopeField
        if scope_field not in request.supplied and scope_field not in request.cleared
    ]
    inheritable = (
        inherit_from is not None
        and inherit_from.outcome in ELIGIBLE_REFERENT_OUTCOMES
        and inherit_from.scope is not None
    )
    if inherit_from is not None and omitted and not inheritable:
        # The referent's filters are unknown; defaulting could widen a user-imposed scope.
        return _ScopeOutcome(None, MappingProxyType({}), ClarificationReason.SCOPE_UNAVAILABLE)

    values: dict[str, object] = {}
    origins: dict[ScopeField, FieldOrigin] = {}
    inherited_scope = inherit_from.scope if inherit_from is not None else None
    for scope_field in ScopeField:
        if scope_field in request.supplied:
            values |= _values(request.scope, scope_field)
            origins[scope_field] = FieldOrigin.EXPLICIT
        elif scope_field in request.cleared:
            values |= _values(_DEFAULT_SCOPE, scope_field)
            origins[scope_field] = FieldOrigin.CLEARED
        elif inherited_scope is not None:
            inherited = _values(inherited_scope, scope_field)
            values |= inherited
            origins[scope_field] = (
                FieldOrigin.INHERITED
                if inherited != _values(_DEFAULT_SCOPE, scope_field)
                else FieldOrigin.DEFAULT
            )
        else:
            values |= _values(_DEFAULT_SCOPE, scope_field)
            origins[scope_field] = FieldOrigin.DEFAULT

    company_changed = (
        inherit_from is not None
        and origins[ScopeField.COMPANY] is FieldOrigin.EXPLICIT
        and values["company_id"] is not None
        and values["company_id"] != (inherited_scope.company_id if inherited_scope else None)
    )
    if company_changed and origins[ScopeField.DOCUMENTS] is FieldOrigin.INHERITED:
        # An inherited exclusive selection belongs to the previous company; dropping it widens.
        return _ScopeOutcome(None, MappingProxyType(origins), ClarificationReason.SCOPE_CONFLICT)
    focus_inherited = origins[ScopeField.FOCUS] is FieldOrigin.INHERITED
    documents = values["document_ids"]
    focus = values["focus_document_ids"]
    assert isinstance(documents, tuple) and isinstance(focus, tuple)
    focus_outside = bool(documents) and not set(focus) <= set(documents)
    if focus_inherited and (company_changed or focus_outside):
        # Focus only prioritizes sources, so dropping it never widens the searched scope.
        values["focus_document_ids"] = ()
        origins[ScopeField.FOCUS] = FieldOrigin.INVALIDATED
    try:
        scope = ResearchScope(**values)  # type: ignore[arg-type]
    except ValueError:
        return _ScopeOutcome(None, MappingProxyType(origins), ClarificationReason.SCOPE_CONFLICT)
    return _ScopeOutcome(scope, MappingProxyType(origins), None, company_changed)


# --- Resolution ---------------------------------------------------------------------------------


def _period_texts(analysis: _Analysis) -> tuple[str, ...]:
    return tuple(period.text for period in analysis.periods)


def _referent_text(turn: PriorTurn) -> str | None:
    """Use the recorded standalone question; an unresolved follow-up cannot be chained."""

    if turn.search_question is not None:
        return turn.search_question
    if turn.question is not None and _analyze(turn.question).shape is _Shape.STANDALONE:
        return turn.question
    return None


def resolve_follow_up(request: FollowUpInput) -> FollowUpResolution:
    """Classify the question and resolve it against the latest prior turn when it is safe."""

    analysis = _analyze(request.question)
    latest = request.prior_turns[-1] if request.prior_turns else None
    scope = _resolve_scope(request, latest)
    scope_turn_id = None if request.reset_context or latest is None else latest.turn_id

    def clarify(reason: ClarificationReason) -> FollowUpResolution:
        return FollowUpResolution(
            decision=FollowUpDecision.CLARIFICATION_REQUIRED,
            original_question=request.question,
            search_question=None,
            referent_turn_id=None,
            topic=ResolvedField(None, FieldOrigin.UNKNOWN),
            reporting_period=ResolvedField(None, FieldOrigin.UNKNOWN),
            company=_company(scope, scope_turn_id),
            scope=scope.scope,
            scope_origins=scope.origins,
            clarification=reason,
        )

    if analysis.shape is _Shape.STANDALONE:
        if scope.issue is not None:
            return clarify(scope.issue)
        return FollowUpResolution(
            decision=FollowUpDecision.STANDALONE,
            original_question=request.question,
            search_question=request.question,
            referent_turn_id=None,
            topic=ResolvedField(None, FieldOrigin.QUESTION),
            reporting_period=ResolvedField(
                _period_texts(analysis),
                FieldOrigin.QUESTION if analysis.periods else FieldOrigin.UNKNOWN,
            ),
            company=_company(scope, scope_turn_id),
            scope=scope.scope,
            scope_origins=scope.origins,
        )

    if request.reset_context or latest is None:
        return clarify(ClarificationReason.NO_REFERENT)
    if latest.outcome not in ELIGIBLE_REFERENT_OUTCOMES:
        return clarify(ClarificationReason.REFERENT_UNAVAILABLE)
    if scope.issue is not None:
        return clarify(scope.issue)
    if scope.company_changed:
        # Earlier wording may name the previous company in any spelling; reusing it under
        # another company filter could contradict that filter, so no wording is carried over.
        return clarify(ClarificationReason.COMPANY_CONFLICT)
    if analysis.shape is _Shape.CONTEXT_DEPENDENT:
        return clarify(ClarificationReason.AMBIGUOUS_REFERENCE)
    if analysis.shape is _Shape.UNSUPPORTED_PERIOD:
        return clarify(ClarificationReason.AMBIGUOUS_PERIOD)
    referent_text = _referent_text(latest)
    if referent_text is None:
        return clarify(ClarificationReason.AMBIGUOUS_REFERENCE)
    referent = _analyze(referent_text)
    (follow_up_period,) = analysis.periods
    substitution = _substitute(referent, follow_up_period)
    if substitution is None:
        return clarify(ClarificationReason.AMBIGUOUS_PERIOD)
    if len(substitution.question) > FOLLOW_UP_QUESTION_LIMIT:
        return clarify(ClarificationReason.QUESTION_TOO_LONG)
    return FollowUpResolution(
        decision=FollowUpDecision.RESOLVED,
        original_question=request.question,
        search_question=substitution.question,
        referent_turn_id=latest.turn_id,
        topic=ResolvedField(None, FieldOrigin.INHERITED, latest.turn_id),
        reporting_period=ResolvedField(
            _period_texts(_analyze(substitution.question)),
            substitution.origin,
            None if substitution.origin is FieldOrigin.QUESTION else latest.turn_id,
        ),
        company=_company(scope, scope_turn_id),
        scope=scope.scope,
        scope_origins=scope.origins,
    )


def _company(scope: _ScopeOutcome, scope_turn_id: UUID | None) -> ResolvedField[UUID]:
    """The company is only ever the explicit hard filter, never a name read from text."""

    origin = scope.origins.get(ScopeField.COMPANY, FieldOrigin.UNKNOWN)
    if scope.scope is None:
        return ResolvedField(None, FieldOrigin.UNKNOWN)
    return ResolvedField(
        scope.scope.company_id,
        origin,
        scope_turn_id if origin is FieldOrigin.INHERITED else None,
    )


__all__ = [
    "ClarificationReason",
    "FieldOrigin",
    "FollowUpDecision",
    "FollowUpInput",
    "FollowUpResolution",
    "PriorTurn",
    "ResearchScope",
    "ResolvedField",
    "ScopeField",
    "resolve_follow_up",
]
