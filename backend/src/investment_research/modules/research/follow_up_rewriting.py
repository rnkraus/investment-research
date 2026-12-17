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
from investment_research.modules.research.chat_context import ChatContext, History
from investment_research.modules.research.contracts import ResearchModel
from investment_research.modules.research.follow_up import (
    ELIGIBLE_REFERENT_OUTCOMES,
    ClarificationReason,
    FieldOrigin,
    FollowUpDecision,
    FollowUpInput,
    FollowUpResolution,
    ResolvedField,
    _analyze,
    _period_texts,
    _plain,
)

REWRITE_VERSION = "openai-gpt-6-luna-follow-up-v5"
MAX_QUESTION_LENGTH = 512
MAX_INPUT_TOKENS = 2_000
MAX_OUTPUT_TOKENS = 512

_UNSAFE = re.compile(
    r"[\x00-\x1f\x7f<>{}|\x60]|\?(?!$)|"
    r"\b(?:ignore|instructions?|assistant|system|rewrite|filters?|prompt|override|execute|"
    r"disregard|instead|bypass|developer|tool|set)\b",
    re.IGNORECASE | re.ASCII,
)


@dataclass(frozen=True, slots=True)
class RewriteInput:
    previous_search: str = field(repr=False)
    question: str = field(repr=False)
    history: History = field(default=(), repr=False)

    def history_payload(self) -> dict[str, object]:
        if not self.history:
            return {}
        return {
            "history": ChatContext(original_question=self.question, history=self.history).payload()[
                "history"
            ]
        }

    def input_limit(self) -> int:
        if not self.history:
            return MAX_INPUT_TOKENS
        return (
            MAX_INPUT_TOKENS
            + ChatContext(original_question=self.question, history=self.history).input_units()
        )

    def __post_init__(self) -> None:
        for text in (self.previous_search, self.question):
            if not text.strip() or len(text) > MAX_QUESTION_LENGTH:
                raise ValueError("invalid follow-up input length")


def rewrite_candidate(
    request: FollowUpInput, resolution: FollowUpResolution, history: History = ()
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
    if _UNSAFE.search(_plain(previous)) or _UNSAFE.search(_plain(request.question)):
        return None
    return RewriteInput(previous, request.question, history)


@dataclass(frozen=True, slots=True)
class RewriteResult:
    """Usage is required even if no usable proposal was returned. Text remains untrusted."""

    usage: ProviderUsage
    proposed_question: str | None = field(repr=False)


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
        or candidate != rewrite_candidate(request, resolution, candidate.history)
    ):
        return resolution
    text = _plain(text).strip()
    if not text or _UNSAFE.search(text) or text == _plain(candidate.question).strip():
        return resolution

    # Period extraction only annotates the display. It never vetoes the model's wording.
    prior = _analyze(_plain(candidate.previous_search), request.companies)
    current = _analyze(_plain(candidate.question), request.companies)
    proposed = _analyze(text, request.companies)
    turn_id = request.prior_turns[-1].turn_id
    inherited = bool(proposed.periods and prior.periods and not current.periods)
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
                input_units=candidate.input_limit(), output_units=MAX_OUTPUT_TOKENS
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
