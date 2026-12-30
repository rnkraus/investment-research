"""Deterministic follow-up resolution for conversation turns (P2.5 D1.1, English only).

The resolver turns a period follow-up such as "And in 2027?" into a standalone search question by
a minimal substitution in the immediately preceding user question. It is pure: no I/O, logging,
provider call, or entity extraction. Only user questions and explicit filters are inputs; answers
are not part of the contract, so conversation history can never become evidence.

Rules, in order of precedence:

- Only the latest prior turn can be a referent. When it is removed, running, failed, rejected, or
  unavailable, a follow-up needs clarification; older turns are never searched for a substitute.
- Resolve bounded period, company and topic references from the previous search. A definite
  amount in a calculation question may refer back to the prior issuer. Unclear references
  need clarification or an explicitly enabled rewrite.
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

from investment_research.modules.companies.domain import COMPANY_NAME_MAX_LENGTH, alias_is_written
from investment_research.modules.documents.domain import SourceAttributionKind
from investment_research.modules.research.conversation_history import (
    ConversationTurnOutcome,
    RestoredResearchContext,
)
from investment_research.modules.research.conversations import CONVERSATION_TURN_LIMIT
from investment_research.modules.research.domain import TemporalMode

FOLLOW_UP_QUESTION_LIMIT = 2_000
FOCUS_DOCUMENT_LIMIT = 3
# Workspace companies the caller may report as mentioned in the question or its referent.
KNOWN_COMPANY_LIMIT = 20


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
    company_ids: tuple[UUID, ...] = ()
    source_authors: tuple[str, ...] = ()
    source_handles: tuple[str, ...] = ()

    @property
    def selected_companies(self) -> frozenset[UUID]:
        return frozenset((self.company_id,) if self.company_id else self.company_ids)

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
            company_ids=context.company_ids,
            source_authors=context.source_authors,
            source_handles=context.source_handles,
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
        ScopeField.COMPANY: ("company_id", "company_ids"),
        ScopeField.SOURCE_ATTRIBUTION: (
            "source_attribution",
            "source_attribution_kind",
            "source_authors",
            "source_handles",
        ),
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
class KnownCompany:
    """A registered workspace company that the caller found in the question or its referent.

    It only lets the rules recognize and copy a company name. It never becomes a filter, so
    third-party sources about the company stay searchable.
    """

    company_id: UUID
    name: str
    ticker: str | None = None
    also_known_as: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.name.strip() or len(self.name) > COMPANY_NAME_MAX_LENGTH:
            raise ValueError("company name must be non-empty and bounded")
        if self.ticker is not None and not self.ticker.strip():
            raise ValueError("ticker must not be blank")


@dataclass(frozen=True, slots=True)
class FollowUpInput:
    """The accepted question with explicit filter edits and bounded prior turns.

    A scope field in ``supplied`` takes its value from ``scope``; one in ``cleared`` is reset to
    no filter; any other field is omitted and may be inherited from the referent turn.
    ``reset_context`` starts a fresh context: nothing is inherited. ``companies`` lists workspace
    companies mentioned in the question or the referent; without them no rule copies a name.
    """

    question: str
    scope: ResearchScope = field(default_factory=ResearchScope)
    supplied: frozenset[ScopeField] = frozenset()
    cleared: frozenset[ScopeField] = frozenset()
    reset_context: bool = False
    prior_turns: tuple[PriorTurn, ...] = ()
    companies: tuple[KnownCompany, ...] = ()

    def __post_init__(self) -> None:
        if not self.question.strip() or len(self.question) > FOLLOW_UP_QUESTION_LIMIT:
            raise ValueError("question must be non-empty and bounded")
        identifiers = [company.company_id for company in self.companies]
        if len(set(identifiers)) != len(identifiers) or len(identifiers) > KNOWN_COMPANY_LIMIT:
            raise ValueError("known companies must be unique and bounded")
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
# as runs of period tokens and a few qualifiers, company names come only from the caller's
# workspace companies, and everything the rules do not cover leads to a clarification. Richer
# interpretation is left to the optional, server-validated rewriting step.

_TOKEN = re.compile(r"\S+")
_EDGE_PUNCTUATION = "?!.,;:()[]{}\"'"
# Typographic quotes, hyphens, and spaces are read as their plain forms.
_TYPOGRAPHY = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u00a0": " ",
        "\u202f": " ",
    }
)
_YEAR = re.compile(r"(?:fy)?20\d{2}", re.IGNORECASE)
_QUARTER = re.compile(r"q[1-4]|[1-4]q", re.IGNORECASE)
_HALF = re.compile(r"h[12]", re.IGNORECASE)
_YEAR_RANGE = re.compile(r"(?:fy)?20\d{2}[-\u2013](?:fy)?(?:20)?\d{2}", re.IGNORECASE)
# Period-like tokens the rules cannot interpret safely, such as "H3", "Q3/2026", or "2026/27".
_UNSUPPORTED_PERIOD = re.compile(r"20\d{2}|^[qh][1-4]", re.IGNORECASE)

# Words that may surround period tokens inside one period expression.
_PERIOD_QUALIFIERS = frozenset({"fiscal", "calendar", "year", "fy"})
_PERIOD_CONNECTORS = frozenset({"to", "through", "and", "or", "-", "\u2013"})
_RANGE_CONNECTORS = frozenset({"to", "through"})
# Words that may precede the period expression of a period-only follow-up.
_FOLLOW_UP_LEAD = frozenset(
    {"and", "also", "then", "or", "what", "about", "how", "same", "for", "in", "of", "the", "from"}
)
# Words that point back to the referent's subject in a period-only follow-up ("How much was it
# in 2027?", "And the same metric for 2028?").
_PERIOD_REFERENCE = frozenset(
    {"it", "was", "is", "much", "same", "metric", "figure", "number", "value", "question"}
)
# Words of a period follow-up that name exactly one earlier subject.
_SINGULAR_REFERENCE = frozenset({"it", "metric", "figure", "number", "value"})
# Words and characters that join several subjects ("sales and EBITDA", "Compare A with B").
_SUBJECT_JOINERS = frozenset({"and", "or", "versus", "vs", "compare", "between", "both"})
_JOINING_CHARACTERS = re.compile(r"[,;/&]")
_RELATIVE_QUARTER = frozenset(
    {("previous", "quarter"), ("prior", "quarter"), ("preceding", "quarter"), ("quarter", "before")}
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
# "this year" names a period; "this" before anything else points back ("What does this mean?").
_TIME_WORDS = frozenset(
    {"year", "quarter", "month", "week", "half", "fiscal", "calendar", "season", "decade"}
)
_REFERRING = _ANAPHORS | _PRONOUNS | {"this", "that", "other", "previous", "prior"}
_SWITCH_WORDS = frozenset({"and", "what", "how", "about"})
_EVENT_VERBS = frozenset(
    {"disclosed", "reported", "announced", "published", "revealed", "confirmed", "released"}
)
_EVENT_TOPIC_LIMIT = 6
_STATEMENT_VERBS = frozenset({"say", "report", "disclose", "describe", "announce", "write"})
_PERIOD_PREPOSITIONS = frozenset({"in", "for", "during"})
_IMPACT_LEADS = frozenset(
    {("what", "does"), ("what", "would"), ("what", "could"), ("what", "might"),
     ("how", "does"), ("how", "did"), ("how", "could"), ("how", "would"), ("how", "will"),
     ("how", "might"), ("how", "can")}
)  # fmt: skip
_IMPACT_LINKS = (("mean", "for"), ("affect",), ("impact",), ("influence",))
_TOPIC_GLUE = frozenset({"the", "a", "an", "of", "to", "in", "for", "on", "and", "or", "new"})
# A ticker counts as a mention only when it cannot be an ordinary short word.
_TICKER_MIN_LENGTH = 3


class _Kind(StrEnum):
    YEAR = "YEAR"
    QUARTER = "QUARTER"
    HALF = "HALF"
    RANGE = "RANGE"


@dataclass(frozen=True, slots=True)
class _Mention:
    company: KnownCompany
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class _Token:
    text: str
    start: int
    end: int
    kind: _Kind | None
    unsupported_period: bool
    # Words of a company name are opaque: they are neither periods nor references.
    in_mention: bool = False

    @property
    def word(self) -> str:
        return self.text.casefold()

    @property
    def in_period_vocabulary(self) -> bool:
        return not self.in_mention and (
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
        """At most one year and one quarter or half, without ranges or connectors."""

        kinds = [token.kind for token in self.tokens if token.kind is not None]
        return (
            _Kind.RANGE not in kinds
            and kinds.count(_Kind.YEAR) <= 1
            and kinds.count(_Kind.QUARTER) + kinds.count(_Kind.HALF) <= 1
            and not any(token.word in _PERIOD_CONNECTORS for token in self.tokens)
        )

    @property
    def is_bare(self) -> bool:
        """A single year, quarter, or half token with nothing else, such as ``2027`` or ``H2``."""

        return len(self.tokens) == 1 and not self.tokens[0].word.startswith("fy")

    @property
    def is_range(self) -> bool:
        return any(
            token.kind is _Kind.RANGE or token.word in _RANGE_CONNECTORS for token in self.tokens
        )


class _Shape(StrEnum):
    STANDALONE = "STANDALONE"
    PERIOD_FOLLOW_UP = "PERIOD_FOLLOW_UP"
    RELATIVE_QUARTER = "RELATIVE_QUARTER"
    UNSUPPORTED_PERIOD = "UNSUPPORTED_PERIOD"
    CONTEXT_DEPENDENT = "CONTEXT_DEPENDENT"


@dataclass(frozen=True, slots=True)
class _Analysis:
    text: str
    tokens: tuple[_Token, ...]
    periods: tuple[_Period, ...]
    shape: _Shape
    mentions: tuple[_Mention, ...]
    # Another company matches the same words equally well; no name may be copied.
    ambiguous_mention: bool = False

    @property
    def has_unsupported_period(self) -> bool:
        return any(token.unsupported_period for token in self.tokens)

    def index(self, token: _Token) -> int:
        return next(index for index, item in enumerate(self.tokens) if item is token)


def _plain(text: str) -> str:
    return text.translate(_TYPOGRAPHY)


def _mentions(text: str, companies: tuple[KnownCompany, ...]) -> tuple[tuple[_Mention, ...], bool]:
    """Non-overlapping, longest-first occurrences of the given company names and tickers.

    Names match case-insensitively on word boundaries; tickers match only as written, and short
    tickers only with a ``$`` prefix, so ordinary words are not mistaken for companies. The flag
    reports an equally long overlapping match of another company, such as one company's ticker
    that equals another company's name: which company is meant is then unknown.
    """

    found: list[_Mention] = []
    for company in companies:
        name = r"\s+".join(re.escape(part) for part in _plain(company.name).split())
        patterns = [re.compile(rf"(?<!\w){name}(?!\w)", re.IGNORECASE)]
        if company.ticker is not None:
            ticker = re.escape(company.ticker.strip())
            plain = len(company.ticker.strip()) >= _TICKER_MIN_LENGTH and any(
                character.isalpha() for character in company.ticker
            )
            prefix = r"\$?" if plain else r"\$"
            patterns.append(re.compile(rf"(?<![\w.$-]){prefix}{ticker}(?![\w-])"))
        for pattern in patterns:
            found.extend(
                _Mention(company, match.start(), match.end()) for match in pattern.finditer(text)
            )
        for alias in map(_plain, company.also_known_as):
            words = r"\s+".join(re.escape(part) for part in alias.split())
            found.extend(
                _Mention(company, match.start(), match.end())
                for match in re.finditer(rf"(?<!\w){words}(?!\w)", text, re.IGNORECASE)
                if alias_is_written(alias, " ".join(match[0].split()))
            )
    chosen: list[_Mention] = []
    ambiguous = False
    for mention in sorted(found, key=lambda item: (item.start - item.end, item.start)):
        overlapping = [
            other for other in chosen if mention.start < other.end and other.start < mention.end
        ]
        if not overlapping:
            chosen.append(mention)
        ambiguous = ambiguous or any(
            other.company.company_id != mention.company.company_id
            and other.end - other.start == mention.end - mention.start
            for other in overlapping
        )
    return tuple(sorted(chosen, key=lambda item: item.start)), ambiguous


def _unresolved_pronoun(tokens: tuple[_Token, ...]) -> bool:
    """Whether the first pronoun lacks a possible antecedent earlier in the same question.

    A company name, or a capitalized word after the first word, before the pronoun ("How did
    Vertiv grow its sales?") may be its antecedent; a later word ("How did they grow AI sales?")
    cannot be.
    """

    for index, token in enumerate(tokens):
        if token.word in _PRONOUNS and not token.in_mention:
            return not any(
                candidate.in_mention
                or (
                    candidate.kind is None
                    and not candidate.unsupported_period
                    and candidate.text[:1].isupper()
                    and candidate.word not in {"i", "fy"}
                    and position > 0
                )
                for position, candidate in enumerate(tokens[:index])
            )
    return False


def _demonstrative_that(tokens: tuple[_Token, ...]) -> bool:
    """Whether "that" points back: as the last word or right after an auxiliary verb.

    "What caused that?" and "What does that mean?" point back; "What did Vertiv say that it
    expects?" uses "that" as a conjunction and does not.
    """

    for index, token in enumerate(tokens):
        if token.word != "that" or token.in_mention:
            continue
        if index == len(tokens) - 1 or (index > 0 and tokens[index - 1].word in _AUXILIARIES):
            return True
    return False


def _demonstrative_this(tokens: tuple[_Token, ...]) -> bool:
    """Whether "this" points back: anywhere except before a time word such as "this year"."""

    for index, token in enumerate(tokens):
        if token.word != "this" or token.in_mention:
            continue
        following = tokens[index + 1] if index + 1 < len(tokens) else None
        if following is None or following.word not in _TIME_WORDS:
            return True
    return False


def _other_one(words: tuple[str, ...]) -> bool:
    """ "The other one" picks from an earlier answer, which is never read."""

    return any(
        words[index - 1 : index + 1] == ("the", "other")
        and (index + 1 == len(words) or words[index + 1] in {"one", "ones"})
        for index in range(1, len(words))
    )


def _pair_reference(words: tuple[str, ...]) -> bool:
    """Distinguish an unnamed pair from explicit comparisons like 'both A and B'."""

    if "both" not in words:
        return False
    if words[-1] == "both":
        return True
    return any(
        word == "both"
        and words[index + 1] in {"companies", "firms", "issuers"}
        and (index + 2 == len(words) or words[index + 2] in {"on", "by", "in", "for"})
        for index, word in enumerate(words[:-1])
    )


def _several_subjects(analysis: _Analysis) -> bool:
    """Whether the question joins several subjects outside its periods and company names."""

    in_period = {id(token) for period in analysis.periods for token in period.tokens}
    text = analysis.text
    for mention in analysis.mentions:
        text = _replace(text, mention.start, mention.end, " " * (mention.end - mention.start))
    return bool(_JOINING_CHARACTERS.search(text)) or any(
        token.word in _SUBJECT_JOINERS
        for token in analysis.tokens
        if id(token) not in in_period and not token.in_mention
    )


def _kind(text: str) -> _Kind | None:
    if _YEAR.fullmatch(text):
        return _Kind.YEAR
    if _QUARTER.fullmatch(text):
        return _Kind.QUARTER
    if _HALF.fullmatch(text):
        return _Kind.HALF
    if _YEAR_RANGE.fullmatch(text):
        return _Kind.RANGE
    return None


def _tokens(text: str, mentions: tuple[_Mention, ...]) -> tuple[_Token, ...]:
    tokens = []
    for match in _TOKEN.finditer(text):
        raw = match.group()
        start = match.start() + (len(raw) - len(raw.lstrip(_EDGE_PUNCTUATION)))
        core = raw.strip(_EDGE_PUNCTUATION)
        if core.casefold().endswith("'s"):
            core = core[:-2]
        if not core:
            continue
        end = start + len(core)
        in_mention = any(mention.start < end and start < mention.end for mention in mentions)
        kind = None if in_mention else _kind(core)
        unsupported = not in_mention and kind is None and bool(_UNSUPPORTED_PERIOD.search(core))
        tokens.append(_Token(core, start, end, kind, unsupported, in_mention))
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


def _analyze(text: str, companies: tuple[KnownCompany, ...] = ()) -> _Analysis:
    mentions, ambiguous_mention = _mentions(text, companies)
    tokens = _tokens(text, mentions)
    periods = _periods(text, tokens)
    words = tuple(token.word for token in tokens if not token.in_mention)
    in_period = {id(token) for period in periods for token in period.tokens}
    rest = [token for token in tokens if id(token) not in in_period]
    plain_rest = [token for token in rest if not token.unsupported_period]
    period_only = all(
        not token.in_mention and token.word in _FOLLOW_UP_LEAD | _PERIOD_REFERENCE
        for token in plain_rest
    )
    last_is_period = bool(tokens) and (id(tokens[-1]) in in_period or tokens[-1].unsupported_period)
    relative = tuple(token.word for token in plain_rest if token.word not in _FOLLOW_UP_LEAD)

    if (
        not periods
        and not mentions
        and len(plain_rest) == len(rest)
        and relative in _RELATIVE_QUARTER
    ):
        shape = _Shape.RELATIVE_QUARTER
    elif period_only and last_is_period and any(token.unsupported_period for token in rest):
        shape = _Shape.UNSUPPORTED_PERIOD
    elif period_only and len(periods) == 1 and id(tokens[-1]) in in_period:
        shape = _Shape.PERIOD_FOLLOW_UP
    elif (
        _starts_with_continuation(words)
        or any(word in _ANAPHORS for word in words)
        or _unresolved_pronoun(tokens)
        or _demonstrative_that(tokens)
        or _demonstrative_this(tokens)
        or _other_one(words)
        or (not mentions and _pair_reference(words))
    ):
        shape = _Shape.CONTEXT_DEPENDENT
    else:
        shape = _Shape.STANDALONE
    return _Analysis(text, tokens, periods, shape, mentions, ambiguous_mention)


# --- Period substitution ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Substitution:
    question: str
    # Where the resolved reporting period comes from.
    origin: FieldOrigin
    topic: FieldOrigin = FieldOrigin.INHERITED


def _replace(text: str, start: int, end: int, value: str) -> str:
    return text[:start] + value + text[end:]


def _substitute(referent: _Analysis, follow_up: _Analysis) -> _Substitution | None:
    """Apply the follow-up's period with the smallest change, or None when that would be a guess.

    A bare year, quarter, or half keeps the rest of the referent's period ("Q3 2026" + "2027"
    gives "Q3 2027"; "H1 2026" + "H2" gives "H2 2026"). Any other expression replaces the
    referent's period verbatim, so ranges and qualifiers such as "fiscal year" keep their
    meaning. "From 2027 to 2029" also replaces the preposition before the referent's period.
    """

    (period,) = follow_up.periods
    in_period = {id(token) for token in period.tokens}
    from_lead = any(
        token.word == "from" for token in follow_up.tokens if id(token) not in in_period
    )
    if from_lead and not period.is_range:
        # "From 2027" may mean "since 2027" or "in 2027".
        return None
    if referent.has_unsupported_period or len(referent.periods) > 1:
        # "A 2026 release forecasting 2027": which period the follow-up replaces is unclear.
        return None
    if not referent.periods:
        body = referent.text.rstrip()
        stripped = body.rstrip("?!.")
        tail = body[len(stripped) :]
        preposition = "from" if from_lead else "in"
        return _Substitution(f"{stripped} {preposition} {period.text}{tail}", FieldOrigin.QUESTION)

    (old,) = referent.periods
    if not old.is_single:
        return None
    text = referent.text
    if from_lead:
        position = referent.index(old.tokens[0])
        before = referent.tokens[position - 1] if position else None
        if before is None or before.word not in _PERIOD_PREPOSITIONS:
            return None
        return _Substitution(
            _replace(text, before.start, old.end, f"from {period.text}"), FieldOrigin.QUESTION
        )
    old_year = old.only(_Kind.YEAR)
    old_quarter, old_half = old.only(_Kind.QUARTER), old.only(_Kind.HALF)
    old_part = old_quarter or old_half
    new = period.tokens[0]
    if period.is_bare and new.kind is _Kind.YEAR:
        if old_year is None:
            assert old_part is not None
            return _Substitution(
                _replace(text, old_part.end, old_part.end, f" {new.text}"), FieldOrigin.COMBINED
            )
        replaced = _replace(text, old_year.end - 4, old_year.end, new.text)
        kept_context = old.tokens != (old_year,) or old_year.word.startswith("fy")
        return _Substitution(
            replaced, FieldOrigin.COMBINED if kept_context else FieldOrigin.QUESTION
        )
    if period.is_bare and new.kind in {_Kind.QUARTER, _Kind.HALF}:
        same, other = (
            (old_quarter, old_half) if new.kind is _Kind.QUARTER else (old_half, old_quarter)
        )
        if other is not None:
            # "Q3 2026" -> "H2": a half-year never replaces a quarter, or the reverse.
            return None
        if same is not None:
            replaced = _replace(text, same.start, same.end, new.text)
            origin = FieldOrigin.QUESTION if old.tokens == (same,) else FieldOrigin.COMBINED
            return _Substitution(replaced, origin)
        return _Substitution(
            _replace(text, old.start, old.start, f"{new.text} "), FieldOrigin.COMBINED
        )
    names_part = any(token.kind in {_Kind.QUARTER, _Kind.HALF} for token in period.tokens)
    if old_part is not None and not period.is_single and not names_part:
        # "Q3 2026" -> "2027 to 2029": whether quarters or whole years are meant is unclear.
        return None
    return _Substitution(_replace(text, old.start, old.end, period.text), FieldOrigin.QUESTION)


def _previous_quarter(referent: _Analysis) -> _Substitution | None:
    """Shift one explicit quarter back by one, rolling Q1 over into Q4 of the year before."""

    if referent.has_unsupported_period or len(referent.periods) != 1:
        return None
    (old,) = referent.periods
    quarter, year = old.only(_Kind.QUARTER), old.only(_Kind.YEAR)
    if not old.is_single or quarter is None:
        return None
    number = int(next(character for character in quarter.text if character.isdigit()))
    edits = [(quarter.start, quarter.end, quarter.text.replace(str(number), str(number - 1)))]
    if number == 1:
        if year is None or int(year.text[-4:]) <= 2000:
            return None
        edits = [
            (quarter.start, quarter.end, quarter.text.replace("1", "4")),
            (year.end - 4, year.end, str(int(year.text[-4:]) - 1)),
        ]
    text = referent.text
    for start, end, value in sorted(edits, reverse=True):
        text = _replace(text, start, end, value)
    return _Substitution(text, FieldOrigin.COMBINED)


# --- Context-dependent rules --------------------------------------------------------------------
#
# Each rule accepts one narrow construction and copies company names only from the caller's
# workspace companies. Anything else stays a clarification.


def _company_switch(
    follow_up: _Analysis, referent: _Analysis, scope: ResearchScope
) -> _Substitution | None:
    """ "What about <company>?" asks the referent's question about one other named company."""

    if len(follow_up.mentions) != 1 or len(referent.mentions) != 1:
        return None
    words = tuple(token.word for token in follow_up.tokens if not token.in_mention)
    if not _starts_with_continuation(words) or not set(words) <= _SWITCH_WORDS:
        return None
    if scope.company_id or scope.company_ids or scope.document_ids or scope.focus_document_ids:
        # Pinned sources or a company filter belong to the previous company.
        return None
    if scope.source_attribution is not None or scope.source_authors or scope.source_handles:
        return None
    (new,), (old,) = follow_up.mentions, referent.mentions
    if new.company.company_id == old.company.company_id or referent.shape is not _Shape.STANDALONE:
        return None
    question = _replace(referent.text, old.start, old.end, _plain(new.company.name))
    return _Substitution(question, FieldOrigin.INHERITED)


def _independent_event(follow_up: _Analysis) -> bool:
    """ "And what about the <topic> disclosed by <company>?" names its own subject and source."""

    tokens = follow_up.tokens
    words = tuple(token.word for token in tokens)
    start = 1 if words[:1] == ("and",) else 0
    if words[start : start + 2] not in {("what", "about"), ("how", "about")}:
        return False
    start += 2
    if words[start : start + 1] == ("the",):
        start += 1
    if len(follow_up.mentions) != 1:
        return False
    for index in range(start + 1, len(tokens) - 2):
        if words[index] not in _EVENT_VERBS or words[index + 1] != "by":
            continue
        topic, source = tokens[start:index], tokens[index + 2 :]
        return (
            bool(source)
            and all(token.in_mention for token in source)
            and len(topic) <= _EVENT_TOPIC_LIMIT
            and not any(
                token.in_mention
                or token.kind is not None
                or token.unsupported_period
                or token.word in _REFERRING
                or token.word in {"and", "or"}
                for token in topic
            )
            and any(token.word not in _TOPIC_GLUE for token in topic)
        )
    return False


def _statement_subject(referent: _Analysis) -> str | None:
    """Turn "What did <company> say about <topic> in <period>?" into a dated subject.

    The result reads "<company>'s <topic> in <period>"; any other referent gives None.
    """

    if (
        referent.shape is not _Shape.STANDALONE
        or len(referent.mentions) != 1
        or referent.has_unsupported_period
        or len(referent.periods) > 1
    ):
        return None
    tokens = referent.tokens
    words = tuple(token.word for token in tokens)
    if len(tokens) < 4 or words[0] not in {"what", "how"} or words[1] not in {"did", "does"}:
        return None
    index = 2
    while index < len(tokens) and tokens[index].in_mention:
        index += 1
    if index == 2 or index >= len(tokens) or words[index] not in _STATEMENT_VERBS:
        return None
    index += 1
    if words[index : index + 1] == ("about",):
        index += 1
    end, period_text = len(tokens), ""
    if referent.periods:
        (period,) = referent.periods
        preposition = referent.index(period.tokens[0]) - 1
        if (
            period.tokens[-1] is not tokens[-1]
            or preposition < index
            or words[preposition] not in _PERIOD_PREPOSITIONS
        ):
            return None
        end = preposition
        period_text = " " + referent.text[tokens[preposition].start : period.end]
    topic = tokens[index:end]
    if not topic or any(
        token.in_mention
        or token.kind is not None
        or token.unsupported_period
        or token.word in _REFERRING
        for token in topic
    ):
        return None
    name = _plain(referent.mentions[0].company.name)
    return f"{name}'s {referent.text[topic[0].start : topic[-1].end]}{period_text}"


def _impact(follow_up: _Analysis, referent: _Analysis) -> _Substitution | None:
    """ "How could that affect <target>?" names the referent's dated subject in place of "that"."""

    tokens = follow_up.tokens
    words = tuple(token.word for token in tokens)
    if follow_up.mentions or len(tokens) < 5 or words[:2] not in _IMPACT_LEADS:
        return None
    if words[2] not in {"that", "this"} or len(follow_up.periods) > 1:
        return None
    link = next((link for link in _IMPACT_LINKS if words[3 : 3 + len(link)] == link), None)
    if link is None:
        return None
    target = tokens[3 + len(link) :]
    if not target or any(token.word in _REFERRING or token.unsupported_period for token in target):
        return None
    subject = _statement_subject(referent)
    if subject is None:
        return None
    question = _replace(follow_up.text, tokens[2].start, tokens[2].end, subject)
    return _Substitution(question, FieldOrigin.COMBINED, FieldOrigin.COMBINED)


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
        and bool(request.scope.selected_companies)
        and (
            inherited_scope is None
            or request.scope.selected_companies != inherited_scope.selected_companies
        )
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


def _referent_text(turn: PriorTurn, companies: tuple[KnownCompany, ...]) -> str | None:
    """Use the recorded standalone question; an unresolved follow-up cannot be chained."""

    if turn.search_question is not None:
        return _plain(turn.search_question)
    if turn.question is not None:
        question = _plain(turn.question)
        if _analyze(question, companies).shape is _Shape.STANDALONE:
            return question
    return None


def _inherits_selection(scope: _ScopeOutcome) -> bool:
    """Whether sources pinned for the previous question would silently carry over."""

    return any(
        scope.origins.get(scope_field) is FieldOrigin.INHERITED
        for scope_field in (
            ScopeField.DOCUMENTS,
            ScopeField.FOCUS,
            ScopeField.COMPANY,
            ScopeField.SOURCE_ATTRIBUTION,
        )
    )


_AMOUNT_REFERENCE = re.compile(
    r"^(?:how (?:is|was|are|were)|where (?:does|did)|what (?:is|was) behind) "
    r"(?:the|this|that)\s*(?:[$€£¥]|(?:usd|eur|gbp)\s+)\s*\d",
    re.IGNORECASE,
)


def _amount_follow_up(
    current: _Analysis, prior: _Analysis, scope: ResearchScope
) -> _Substitution | None:
    """Bind the user's amount to one prior issuer without copying any answer text."""
    if len(prior.mentions) != 1 or prior.ambiguous_mention or current.ambiguous_mention:
        return None
    issuer = prior.mentions[0]
    if scope.selected_companies and issuer.company.company_id not in scope.selected_companies:
        return None
    name = prior.text[issuer.start : issuer.end]
    question = re.sub(r"\b(the|this|that)(?=[$€£¥])", r"\1 ", current.text, flags=re.I)
    return _Substitution(
        f"For {name}, {question[0].lower()}{question[1:]}",
        FieldOrigin.QUESTION if current.periods else FieldOrigin.UNKNOWN,
        FieldOrigin.COMBINED,
    )


def resolve_follow_up(request: FollowUpInput) -> FollowUpResolution:
    """Classify the question and resolve it against the latest prior turn when it is safe."""

    analysis = _analyze(_plain(request.question), request.companies)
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

    standalone = analysis.shape is _Shape.STANDALONE or (
        analysis.shape is _Shape.CONTEXT_DEPENDENT
        and not analysis.ambiguous_mention
        and _independent_event(analysis)
        and not _inherits_selection(scope)
    )
    amount_reference = (
        latest is not None
        and not request.reset_context
        and not analysis.mentions
        and _AMOUNT_REFERENCE.match(analysis.text) is not None
    )
    if standalone and not amount_reference:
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
    if analysis.shape is _Shape.UNSUPPORTED_PERIOD:
        return clarify(ClarificationReason.AMBIGUOUS_PERIOD)
    referent_text = _referent_text(latest, request.companies)
    if referent_text is None:
        return clarify(ClarificationReason.AMBIGUOUS_REFERENCE)
    referent = _analyze(referent_text, request.companies)
    assert scope.scope is not None
    if amount_reference:
        substitution = _amount_follow_up(analysis, referent, scope.scope)
        if substitution is None:
            return clarify(ClarificationReason.AMBIGUOUS_REFERENCE)
    elif analysis.shape is _Shape.CONTEXT_DEPENDENT:
        if analysis.ambiguous_mention or referent.ambiguous_mention:
            # Copying either company's name would be a guess.
            return clarify(ClarificationReason.AMBIGUOUS_REFERENCE)
        substitution = _company_switch(analysis, referent, scope.scope) or _impact(
            analysis, referent
        )
        if (
            substitution is None
            or _analyze(substitution.question, request.companies).shape is not _Shape.STANDALONE
        ):
            return clarify(ClarificationReason.AMBIGUOUS_REFERENCE)
    elif any(token.word in _SINGULAR_REFERENCE for token in analysis.tokens) and (
        _several_subjects(referent)
    ):
        # "How much was it?" after "Compare sales and EBITDA": which one is meant is unclear.
        return clarify(ClarificationReason.AMBIGUOUS_REFERENCE)
    else:
        substitution = (
            _previous_quarter(referent)
            if analysis.shape is _Shape.RELATIVE_QUARTER
            else _substitute(referent, analysis)
        )
        if substitution is None:
            return clarify(ClarificationReason.AMBIGUOUS_PERIOD)
    if len(substitution.question) > FOLLOW_UP_QUESTION_LIMIT:
        return clarify(ClarificationReason.QUESTION_TOO_LONG)
    return FollowUpResolution(
        decision=FollowUpDecision.RESOLVED,
        original_question=request.question,
        search_question=substitution.question,
        referent_turn_id=latest.turn_id,
        topic=ResolvedField(
            None,
            substitution.topic,
            None if substitution.topic is FieldOrigin.QUESTION else latest.turn_id,
        ),
        reporting_period=ResolvedField(
            _period_texts(_analyze(substitution.question, request.companies)),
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
    "KnownCompany",
    "PriorTurn",
    "ResearchScope",
    "ResolvedField",
    "ScopeField",
    "resolve_follow_up",
]
