"""Provider boundary for optional follow-up proposals. No answer or archive content crosses it."""

import re
from dataclasses import dataclass, field, replace
from typing import Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import (
    ExecuteProviderOperationService,
    FollowUpAlreadyAttemptedError,
    ProviderBudgetExceededError,
    ProviderCostPolicy,
    ProviderOperationAttempt,
    ProviderUsageExceededReservationError,
)
from investment_research.modules.operations.domain import (
    ProviderOperationErrorCode,
    ProviderOperationKind,
    ProviderUsage,
)
from investment_research.modules.research.contracts import ResearchModel
from investment_research.modules.research.follow_up import (
    ELIGIBLE_REFERENT_OUTCOMES,
    ClarificationReason,
    FieldOrigin,
    FollowUpDecision,
    FollowUpInput,
    FollowUpResolution,
    ResolvedField,
    _Analysis,
    _analyze,
    _period_texts,
    _plain,
    _several_subjects,
    resolve_follow_up,
)

REWRITE_VERSION = "openai-gpt-6-luna-follow-up-v1"
MAX_QUESTION_LENGTH = 512
MAX_INPUT_TOKENS = 2_000
MAX_OUTPUT_TOKENS = 512

_UNSAFE = re.compile(
    r"[^A-Za-z0-9 ,.'?&$-]|\?(?!$)|"
    r"\b(?:ignore|instructions?|assistant|system|rewrite|filters?|prompt|override|execute|"
    r"disregard|instead|bypass|developer|tool|set)\b",
    re.IGNORECASE | re.ASCII,
)
_GOALS = frozenset({"what", "how", "which", "why", "who", "where", "when"})
_GRAMMAR = _GOALS | {
    "a", "an", "the", "in", "for", "of", "to", "on", "at", "by", "with", "from",
    "about", "during", "as", "was", "were", "is", "are", "did", "does", "do",
}  # fmt: skip
_REFERENCES = frozenset({"it", "its", "they", "them", "their", "this", "that", "those", "these"})


def _bounded_subject(analysis: _Analysis) -> bool:
    return (
        not _UNSAFE.search(analysis.text)
        and not analysis.ambiguous_mention
        and len(analysis.mentions) <= 2
        and not analysis.has_unsupported_period
        and all(period.is_single for period in analysis.periods)
        and len(analysis.periods) <= 1
    )


def _terms(analysis: _Analysis) -> tuple[str, ...]:
    """Keep ordered content, including negation, comparisons and non-period numbers."""
    period = analysis.periods[0] if analysis.periods else None
    return tuple(
        token.word
        for token in analysis.tokens
        if not token.in_mention
        and not (period and period.start <= token.start < period.end)
        and token.word not in _GRAMMAR
        and not (
            token.word in {"its", "their"}
            and analysis.mentions
            and analysis.mentions[-1].end <= token.start
        )
    )


@dataclass(frozen=True, slots=True)
class RewriteInput:
    previous_search: str = field(repr=False)
    question: str = field(repr=False)

    def __post_init__(self) -> None:
        for text in (self.previous_search, self.question):
            if not text.strip() or len(text) > MAX_QUESTION_LENGTH:
                raise ValueError("invalid follow-up input length")


def rewrite_candidate(
    request: FollowUpInput, resolution: FollowUpResolution
) -> RewriteInput | None:
    """Narrow a checked local resolution to the two questions eligible for rewriting."""
    if (
        request.reset_context
        or not request.prior_turns
        or resolution.original_question != request.question
        or resolution.decision is not FollowUpDecision.CLARIFICATION_REQUIRED
        or resolution.clarification is not ClarificationReason.AMBIGUOUS_REFERENCE
        or resolution.scope is None
    ):
        return None
    latest = request.prior_turns[-1]
    if latest.outcome not in ELIGIBLE_REFERENT_OUTCOMES or latest.scope is None:
        return None
    previous = latest.search_question or latest.question
    if not previous or max(len(previous), len(request.question)) > MAX_QUESTION_LENGTH:
        return None
    prior = _analyze(_plain(previous), request.companies)
    current = _analyze(_plain(request.question), request.companies)
    if (
        not _bounded_subject(prior)
        or not _bounded_subject(current)
        or not prior.mentions
        or not _expected_terms(prior, current)
    ):
        return None
    issuer = prior.mentions[0].company.company_id
    if len(prior.mentions) == 2:
        # Only a plural reference to an explicit pair can inherit both issuers.
        first, second = prior.mentions
        if (
            first.company == second.company
            or prior.text[: first.start].strip().lower() != "compare"
            or prior.text[first.end : second.start].strip().lower() != "and"
            or not prior.text[second.end :].strip().lower().startswith("on ")
            or _terms(prior).count("and") != 1
            or current.mentions
            or not _terms(current)
            or _terms(current)[0] not in {"they", "their"}
            or resolution.scope.company_id is not None
        ):
            return None
    elif (
        _several_subjects(prior)
        or resolution.scope.company_id not in (None, issuer)
        or any(mention.company.company_id != issuer for mention in current.mentions)
    ):
        return None
    return RewriteInput(previous, request.question)


@dataclass(frozen=True, slots=True)
class RewriteResult:
    """Usage is required even if no usable proposal was returned. Text remains untrusted."""

    usage: ProviderUsage
    proposed_question: str | None = field(repr=False)


def _expected_terms(prior: _Analysis, current: _Analysis) -> tuple[str, ...]:
    """Substitute one prior subject in place. Possessive references use the issuer."""
    words = _terms(current)
    if words and words[0] in {"and", "also", "then"}:
        words = words[1:]
    if words and words[0] in {"its", "their", "they"}:
        words = words[1:]
    references = [i for i, word in enumerate(words) if word in _REFERENCES]
    if not references:
        return words
    if len(references) != 1:
        return ()
    index = references[0]
    before, after = words[:index], words[index + 1 :]
    previous = _terms(prior)
    if previous[:2] == ("compare", "and") and len(prior.mentions) == 2:
        previous = previous[2:]
    if previous[:1] in {("describe",), ("report",), ("say",)}:
        previous = previous[1:]
    if words[index] in {"those", "these"}:
        if not after or not previous or after[0] != previous[0]:
            return ()
        # Keep the original predicate and source qualifiers around the new attribute.
        if len(previous) > 1 and previous[1] in {"flag", "identify", "report", "list"}:
            return before + previous[:2] + after[1:] + previous[2:]
        return before + after if after[: len(previous)] == previous else ()
    if not previous or words[index] not in {"it", "this", "that"}:
        return ()
    return before + previous + after


def _goals(analysis: _Analysis) -> list[str]:
    return [t.word for t in analysis.tokens if not t.in_mention and t.word in _GOALS]


def _period_context(analysis: _Analysis) -> str:
    """Distinguish a single period from bounds such as 'from 2027'."""
    if not analysis.periods:
        return ""
    prefix = analysis.text[: analysis.periods[0].start].lower().split()
    if prefix and prefix[-1] in {"from", "to", "by", "before", "after", "since", "until", "over"}:
        return prefix[-1]
    return ""


def validate_rewrite(
    request: FollowUpInput,
    resolution: FollowUpResolution,
    candidate: RewriteInput,
    result: RewriteResult,
) -> FollowUpResolution:
    """Apply a proposal to the freshly checked local scope or keep its original decision."""
    text = result.proposed_question
    if (
        not text
        or len(text) > MAX_QUESTION_LENGTH
        or candidate != rewrite_candidate(request, resolution)
    ):
        return resolution
    text = _plain(text)
    prior = _analyze(_plain(candidate.previous_search), request.companies)
    current = _analyze(_plain(candidate.question), request.companies)
    proposed = _analyze(text, request.companies)
    if not _bounded_subject(proposed) or len(proposed.mentions) != len(prior.mentions):
        return resolution
    for old, new in zip(prior.mentions, proposed.mentions, strict=True):
        if (
            old.company != new.company
            or prior.text[old.start : old.end] != text[new.start : new.end]
        ):
            return resolution
    terms = _terms(proposed)
    if len(prior.mentions) == 2:
        first, second = proposed.mentions
        if text[first.end : second.start].strip().lower() != "and" or terms[:1] != ("and",):
            return resolution
        terms = terms[1:]
    goals = _goals(current)
    if (
        _period_texts(proposed) != (_period_texts(current) or _period_texts(prior))
        or _period_context(proposed) != _period_context(current if current.periods else prior)
        or terms != _expected_terms(prior, current)
        or bool(_REFERENCES.intersection(terms))
        or (goals and _goals(proposed) != goals)
        or (not goals and _goals(proposed) not in ([], ["what"]))
        or resolve_follow_up(FollowUpInput(text, companies=request.companies)).decision
        is not FollowUpDecision.STANDALONE
    ):
        return resolution
    turn_id = request.prior_turns[-1].turn_id
    inherited = bool(prior.periods and not current.periods)
    return replace(
        resolution,
        decision=FollowUpDecision.RESOLVED,
        clarification=None,
        search_question=text,
        referent_turn_id=turn_id,
        topic=ResolvedField(None, FieldOrigin.COMBINED, turn_id),
        reporting_period=ResolvedField(
            _period_texts(proposed),
            FieldOrigin.INHERITED
            if inherited
            else (FieldOrigin.QUESTION if current.periods else FieldOrigin.UNKNOWN),
            turn_id if inherited else None,
        ),
    )


class RewriteUnavailableError(RuntimeError):
    """The operation failed or usage could not be established."""


class FollowUpRewriter(Protocol):
    def fits_budget(self, candidate: RewriteInput) -> bool:
        """Check the serialized request before reserving any provider budget."""
        ...

    def __call__(self, candidate: RewriteInput) -> RewriteResult:
        """Make a single attempt after the caller has reserved the maximum cost."""
        ...


@dataclass(frozen=True, slots=True)
class AccountedFollowUpRewriter:
    """Charge once per submission before the caller validates the proposal against fresh state."""

    provider: FollowUpRewriter
    executor: ExecuteProviderOperationService
    cost_policy: ProviderCostPolicy

    def propose(
        self, context: WorkspaceContext, submission_key: UUID, candidate: RewriteInput
    ) -> RewriteResult | None:
        if not self.provider.fits_budget(candidate):
            return None
        # Keep the claim stable across model upgrades and independent of question text.
        correlation_id = uuid5(
            NAMESPACE_URL,
            f"urn:investment-research:follow-up:{context.workspace_id}:{submission_key}",
        )
        attempt = ProviderOperationAttempt(
            correlation_id=correlation_id,
            research_request_id=None,
            processing_run_id=None,
            operation=ProviderOperationKind.FOLLOW_UP_REWRITE,
            provider="openai",
            model=ResearchModel.LUNA_6.value,
            configuration_version=REWRITE_VERSION,
            maximum_usage=ProviderUsage(
                input_units=MAX_INPUT_TOKENS, output_units=MAX_OUTPUT_TOKENS
            ),
            cost_policy=self.cost_policy,
        )
        try:
            return self.executor.execute(
                context,
                attempt,
                lambda: self.provider(candidate),
                lambda result: result.usage,
                lambda _: ProviderOperationErrorCode.UNAVAILABLE,
            )
        except (
            FollowUpAlreadyAttemptedError,
            ProviderBudgetExceededError,
            ProviderUsageExceededReservationError,
            RewriteUnavailableError,
        ):
            return None
