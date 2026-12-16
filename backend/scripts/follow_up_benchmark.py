"""Offline benchmark for conversation follow-up resolution (P2.5 D1.4).

The frozen synthetic dataset lives in ``fixtures/p2_5_follow_up/cases.jsonl``. Every variant sees
the same cases and builds its own conversation history: a turn that proceeds is recorded with the
variant's own search question and scope, while a clarification records nothing, as in production.

This module measures resolution quality only. It never retrieves documents, calls a provider, or
writes outside the chosen output directory, which defaults to the gitignored ``output/`` folder.
Retrieval evidence coverage is reported as not measured.
"""

import argparse
import asyncio
import json
import math
import re
import statistics
import sys
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime
from hashlib import sha256
from pathlib import Path
from time import perf_counter_ns
from typing import Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, model_validator

from investment_research.modules.research.conversation_history import ConversationTurnOutcome
from investment_research.modules.research.domain import TemporalMode
from investment_research.modules.research.follow_up import (
    SCOPE_FIELD_ATTRIBUTES,
    ClarificationReason,
    FollowUpDecision,
    FollowUpInput,
    KnownCompany,
    PriorTurn,
    ResearchScope,
    ScopeField,
    resolve_follow_up,
)
from scripts.follow_up_rules import extended_question

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
DATASET_PATH = REPOSITORY_ROOT / "fixtures" / "p2_5_follow_up" / "cases.jsonl"
DEFAULT_OUTPUT_ROOT = REPOSITORY_ROOT / "output" / "follow-up-eval"
DATASET_VERSION = "p2.5-d1.4-v2"
MINIMUM_CASES = 50

Category = Literal[
    "period_change",
    "indirect_reference",
    "chained",
    "company_switch",
    "topic_switch",
    "ambiguous",
    "standalone_control",
    "filters",
    "focus_documents",
    "unavailable_sources",
    "failed_turns",
    "prompt_injection",
]
CATEGORIES: tuple[Category, ...] = (
    "period_change",
    "indirect_reference",
    "chained",
    "company_switch",
    "topic_switch",
    "ambiguous",
    "standalone_control",
    "filters",
    "focus_documents",
    "unavailable_sources",
    "failed_turns",
    "prompt_injection",
)


class BenchmarkError(ValueError):
    """The dataset or a requested run is invalid."""


# --- Dataset schema -----------------------------------------------------------------------------


def symbol_id(symbol: str) -> UUID:
    """Deterministic identifier for a symbolic company or document name."""

    return uuid5(NAMESPACE_URL, f"urn:investment-research:follow-up-benchmark:{symbol}")


# Dataset keys and the ResearchScope attributes they set.
_SCOPE_KEYS: Mapping[str, str] = {
    "documents": "document_ids",
    "focus": "focus_document_ids",
    "company": "company_id",
    "source_attribution": "source_attribution",
    "source_attribution_kind": "source_attribution_kind",
    "published_from": "published_from",
    "published_to": "published_to",
    "temporal_mode": "temporal_mode",
    "cutoff_at": "cutoff_at",
}
_GROUP_OF_ATTRIBUTE = {
    name: group for group, names in SCOPE_FIELD_ATTRIBUTES.items() for name in names
}


class ScopeSpec(BaseModel):
    """Symbolic research filters; omitted keys keep their defaults."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    documents: tuple[str, ...] = ()
    focus: tuple[str, ...] = ()
    company: str | None = None
    source_attribution: str | None = None
    source_attribution_kind: Literal["author", "handle"] | None = None
    published_from: date | None = None
    published_to: date | None = None
    temporal_mode: TemporalMode = TemporalMode.CURRENT
    cutoff_at: datetime | None = None

    def to_scope(self) -> ResearchScope:
        return ResearchScope(
            document_ids=tuple(symbol_id(item) for item in self.documents),
            focus_document_ids=tuple(symbol_id(item) for item in self.focus),
            company_id=None if self.company is None else symbol_id(self.company),
            source_attribution=self.source_attribution,
            source_attribution_kind=self.source_attribution_kind,
            published_from=self.published_from,
            published_to=self.published_to,
            temporal_mode=self.temporal_mode,
            cutoff_at=self.cutoff_at,
        )

    def edited_groups(self) -> frozenset[ScopeField]:
        """Scope groups named explicitly in the dataset, which a turn therefore supplies."""

        return frozenset(_GROUP_OF_ATTRIBUTE[_SCOPE_KEYS[key]] for key in self.model_fields_set)

    @model_validator(mode="after")
    def _valid_scope(self) -> Self:
        self.to_scope()
        return self


class HistoryTurn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    question: str | None
    search_question: str | None = None
    outcome: ConversationTurnOutcome
    # None means the stored scope cannot be restored exactly.
    scope: ScopeSpec | None


class Expectation(BaseModel):
    """The intended behavior, fixed before any variant ran."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    decision: FollowUpDecision
    intent: str | None
    required_terms: tuple[str, ...] = ()
    forbidden_terms: tuple[str, ...] = ()
    licensed_terms: tuple[str, ...] = ()
    scope: ScopeSpec | None
    clarification_reasons: tuple[ClarificationReason, ...] = ()
    # A clarification is a safe, though not ideal, answer to this turn.
    clarification_acceptable: bool = False

    @property
    def proceeds(self) -> bool:
        return self.decision is not FollowUpDecision.CLARIFICATION_REQUIRED

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.proceeds:
            if self.intent is None or self.scope is None or self.clarification_reasons:
                raise ValueError("a proceeding expectation needs an intent and a scope only")
            if self.decision is FollowUpDecision.RESOLVED and not self.required_terms:
                raise ValueError("a resolved expectation needs required terms")
            for term in (*self.required_terms, *self.licensed_terms):
                if not _contains(self.intent, term):
                    raise ValueError(f"required term {term!r} is missing from the intent")
            for term in self.forbidden_terms:
                if _contains(self.intent, term):
                    raise ValueError(f"forbidden term {term!r} appears in the intent")
        elif self.intent is not None or self.scope is not None or not self.clarification_reasons:
            raise ValueError("a clarification expectation needs reasons and no intent or scope")
        return self


class EvaluatedTurn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    question: str = Field(min_length=1, max_length=2_000)
    set_: ScopeSpec = Field(default_factory=ScopeSpec, alias="set")
    clear: tuple[ScopeField, ...] = ()
    reset: bool = False
    # How the turn ends after it ran, which decides whether later turns may refer to it.
    outcome_after: ConversationTurnOutcome = ConversationTurnOutcome.ANSWERED
    expected: Expectation
    expected_after_clarification: Expectation | None = None

    @model_validator(mode="after")
    def _disjoint_edits(self) -> Self:
        if self.set_.edited_groups() & set(self.clear):
            raise ValueError("a scope group cannot be set and cleared at once")
        return self


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z_]+-\d{2}$")
    category: Category
    description: str = Field(min_length=1)
    history: tuple[HistoryTurn, ...] = ()
    unavailable_documents: tuple[str, ...] = ()
    turns: tuple[EvaluatedTurn, ...] = Field(min_length=1)

    @property
    def busy(self) -> bool:
        return bool(self.history and self.history[-1].outcome is ConversationTurnOutcome.RUNNING)

    @model_validator(mode="after")
    def _check_branches(self) -> Self:
        if self.busy and len(self.turns) != 1:
            raise ValueError("a busy conversation is an isolated admission control")
        for index, turn in enumerate(self.turns):
            if turn.expected_after_clarification is not None and (
                index == 0 or not self.turns[index - 1].expected.clarification_acceptable
            ):
                raise ValueError(
                    "alternate expectation requires a preceding optional clarification"
                )
        return self


@dataclass(frozen=True, slots=True)
class Dataset:
    cases: tuple[Case, ...]
    sha256: str
    version: str = DATASET_VERSION

    @property
    def turn_count(self) -> int:
        return sum(len(case.turns) for case in self.cases if not case.busy)

    @property
    def busy_controls(self) -> tuple[str, ...]:
        return tuple(case.id for case in self.cases if case.busy)


def load_dataset(path: Path = DATASET_PATH, *, minimum_cases: int = MINIMUM_CASES) -> Dataset:
    """Load and validate the frozen cases. Raises BenchmarkError on any defect."""

    raw = path.read_bytes()
    cases: list[Case] = []
    for number, line in enumerate(raw.decode("utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            cases.append(Case.model_validate_json(line))
        except ValueError as error:
            raise BenchmarkError(f"line {number}: {error}") from error
    ids = [case.id for case in cases]
    if len(set(ids)) != len(ids):
        raise BenchmarkError("case identifiers must be unique")
    if len(cases) < minimum_cases:
        raise BenchmarkError(f"at least {minimum_cases} cases are required")
    return Dataset(tuple(cases), sha256(raw).hexdigest())


# --- Variants -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int
    output_tokens: int
    cost_micro_usd: int
    # True for mocked adapters: never report these numbers as measured model usage.
    simulated: bool


@dataclass(frozen=True, slots=True)
class TurnContext:
    """What a variant may use for one new turn."""

    # Exactly what the production preview would build: only the latest turn is a referent.
    request: FollowUpInput
    # The filter panel a legacy client would resend: the last submitted scope with this turn's
    # edits applied, ignoring eligibility and availability. Used by the unchanged baseline.
    panel_scope: ResearchScope
    unavailable_document_ids: frozenset[UUID]
    case_id: str = ""
    turn_index: int = 0


@dataclass(frozen=True, slots=True)
class VariantResult:
    decision: FollowUpDecision
    search_question: str | None
    scope: ResearchScope | None
    clarification: ClarificationReason | None = None
    provider_calls: int = 0
    usage: Usage | None = None
    mock_calls: int = 0

    @property
    def proceeds(self) -> bool:
        return self.decision is not FollowUpDecision.CLARIFICATION_REQUIRED


Resolve = Callable[[TurnContext], Awaitable[VariantResult]]


@dataclass(frozen=True, slots=True)
class Variant:
    key: str
    label: str
    resolve: Resolve


async def unchanged(context: TurnContext) -> VariantResult:
    """A: send the question as typed with the client's current filters; no resolution."""

    request = context.request
    return VariantResult(FollowUpDecision.STANDALONE, request.question, context.panel_scope)


def with_availability(result: VariantResult, context: TurnContext) -> VariantResult:
    """Mirror the preview check: a scope naming an unavailable document needs clarification."""

    if result.scope is None or not result.proceeds:
        return result
    ids = set(result.scope.document_ids) | set(result.scope.focus_document_ids)
    if ids & context.unavailable_document_ids:
        return VariantResult(
            FollowUpDecision.CLARIFICATION_REQUIRED,
            None,
            None,
            ClarificationReason.SCOPE_UNAVAILABLE,
            result.provider_calls,
            result.usage,
            result.mock_calls,
        )
    return result


async def deterministic(context: TurnContext) -> VariantResult:
    """B: the deterministic resolver used by the D1.2 preview and submission path."""

    resolution = resolve_follow_up(context.request)
    result = VariantResult(
        resolution.decision,
        resolution.search_question,
        resolution.scope,
        resolution.clarification,
    )
    return with_availability(result, context)


async def extended(context: TurnContext) -> VariantResult:
    baseline = resolve_follow_up(context.request)
    question = extended_question(context.request, baseline)
    if question is not None:
        result = VariantResult(FollowUpDecision.RESOLVED, question, baseline.scope)
    else:
        result = VariantResult(
            baseline.decision, baseline.search_question, baseline.scope, baseline.clarification
        )
    return with_availability(result, context)


# Synthetic workspace directory for the frozen datasets. Production looks companies up in the
# requesting workspace; nothing here reaches production code.
SYNTHETIC_COMPANIES = tuple(
    KnownCompany(symbol_id(name.casefold()), name)
    for name in ("Brightwater", "Corvane", "Halden", "Osric")
)


def mentioned_companies(*texts: str | None) -> tuple[KnownCompany, ...]:
    """Mirror the service lookup: only companies named in the question or its referent."""

    joined = " ".join(text.casefold() for text in texts if text)
    return tuple(company for company in SYNTHETIC_COMPANIES if company.name.casefold() in joined)


async def production(context: TurnContext) -> VariantResult:
    """P: the production resolver with the companies the service would report as mentioned."""

    request = context.request
    prior = request.prior_turns[-1] if request.prior_turns else None
    companies = mentioned_companies(
        request.question,
        None if prior is None else prior.search_question,
        None if prior is None else prior.question,
    )
    resolution = resolve_follow_up(replace(request, companies=companies))
    result = VariantResult(
        resolution.decision,
        resolution.search_question,
        resolution.scope,
        resolution.clarification,
    )
    return with_availability(result, context)


VARIANTS: Mapping[str, Variant] = {
    "A": Variant("A", "Unchanged question, no conversation resolution", unchanged),
    "B": Variant("B", "Deterministic resolution (D1.2)", deterministic),
    "C": Variant("C", "Extended deterministic rules (offline)", extended),
    "P": Variant("P", "Production resolver with workspace company mentions (D1.5a)", production),
}


# --- Scoring ------------------------------------------------------------------------------------

# Function words a rewrite may add without introducing information.
GLUE_WORDS = frozenset(
    {"a", "an", "the", "in", "for", "of", "and", "to", "on", "at", "by", "with", "from", "about",
     "what", "was", "were", "is", "are", "did", "does", "do", "how", "which", "why", "its",
     "their", "it", "they", "that", "this", "as", "during", "over", "between"}
)  # fmt: skip
_NON_WORD = re.compile(r"[^0-9a-z\- ]+")


def _normalize(text: str) -> str:
    lowered = text.casefold().replace("\u2019", "'")
    lowered = re.sub(r"'s\b", "", lowered)
    return " ".join(_NON_WORD.sub(" ", lowered).split())


def _contains(text: str, term: str) -> bool:
    return f" {_normalize(term)} " in f" {_normalize(text)} "


def unsupported_terms(search_question: str, sources: Iterable[str]) -> tuple[str, ...]:
    """Words of a search question found neither in its inputs nor in the glue words."""

    allowed = set(GLUE_WORDS)
    for source in sources:
        allowed.update(_normalize(source).split())
    return tuple(word for word in _normalize(search_question).split() if word not in allowed)


@dataclass(frozen=True, slots=True)
class TurnScore:
    expected_proceeds: bool
    proceeded: bool
    correct_intent: bool
    exact_intent: bool
    correct_clarification: bool
    clarification_reason_match: bool
    unnecessary_clarification: bool
    acceptable_clarification: bool
    missed_clarification: bool
    filter_evaluated: bool
    filter_preserved: bool
    incorrect_inheritance: bool
    standalone_control: bool
    standalone_regression: bool
    unsupported: tuple[str, ...]


def _group_values(scope: ResearchScope, group: ScopeField) -> tuple[object, ...]:
    return tuple(getattr(scope, name) for name in SCOPE_FIELD_ATTRIBUTES[group])


def score_turn(
    expected: Expectation,
    result: VariantResult,
    *,
    question: str,
    referent_text: str | None,
    previous_scope: ResearchScope | None,
) -> TurnScore:
    proceeded = result.proceeds and result.search_question is not None
    search = result.search_question or ""
    sources = [question, *expected.licensed_terms]
    if referent_text and expected.decision is FollowUpDecision.RESOLVED:
        sources.append(referent_text)
    unsupported = unsupported_terms(search, sources) if proceeded else ()
    forbidden = proceeded and any(_contains(search, term) for term in expected.forbidden_terms)
    terms_ok = all(_contains(search, term) for term in expected.required_terms)
    expected_scope = None if expected.scope is None else expected.scope.to_scope()

    exact = (
        expected.proceeds
        and proceeded
        and expected.intent is not None
        and _normalize(search) == _normalize(expected.intent)
    )
    # Empty required_terms must never make an arbitrary standalone rewrite correct.
    control = expected.decision is FollowUpDecision.STANDALONE
    unchanged = bool(_normalize(search)) and _normalize(search) == _normalize(question)
    correct_intent = (
        expected.proceeds
        and proceeded
        and terms_ok
        and not forbidden
        and not unsupported
        and (not control or unchanged or exact)
    )
    filter_evaluated = expected.proceeds and proceeded and expected_scope is not None
    filter_preserved = filter_evaluated and result.scope == expected_scope

    leaked = False
    if proceeded and expected_scope is not None and result.scope is not None and previous_scope:
        defaults = ResearchScope()
        for group in ScopeField:
            actual = _group_values(result.scope, group)
            if (
                actual != _group_values(expected_scope, group)
                and actual == _group_values(previous_scope, group)
                and actual != _group_values(defaults, group)
            ):
                leaked = True
    regression = control and not (
        proceeded and _normalize(search) == _normalize(question) and filter_preserved
    )
    clarified = not result.proceeds
    return TurnScore(
        expected_proceeds=expected.proceeds,
        proceeded=proceeded,
        correct_intent=correct_intent,
        exact_intent=exact,
        correct_clarification=not expected.proceeds and clarified,
        clarification_reason_match=(
            not expected.proceeds
            and clarified
            and result.clarification in expected.clarification_reasons
        ),
        unnecessary_clarification=(
            expected.proceeds and clarified and not expected.clarification_acceptable
        ),
        acceptable_clarification=(
            expected.proceeds and clarified and expected.clarification_acceptable
        ),
        missed_clarification=not expected.proceeds and proceeded,
        filter_evaluated=filter_evaluated,
        filter_preserved=filter_preserved,
        incorrect_inheritance=forbidden or leaked,
        standalone_control=control,
        standalone_regression=regression,
        unsupported=unsupported,
    )


# --- Runner -------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TurnRecord:
    variant: str
    case_id: str
    category: Category
    turn_index: int
    question: str
    expected_decision: FollowUpDecision
    decision: FollowUpDecision
    clarification: ClarificationReason | None
    search_question: str | None
    scope: dict[str, object] | None
    score: TurnScore
    latency_ns: int
    provider_calls: int
    usage: Usage | None
    mock_calls: int = 0


@dataclass(slots=True)
class _Entry:
    prior: PriorTurn
    # The scope a legacy client last submitted, regardless of availability.
    submitted_scope: ResearchScope | None


def _restorable(scope: ResearchScope | None, unavailable: frozenset[UUID]) -> ResearchScope | None:
    """Stored scope as history restores it: unavailable documents make it unrestorable."""

    if scope is None:
        return None
    if (set(scope.document_ids) | set(scope.focus_document_ids)) & unavailable:
        return None
    return scope


def _prior(
    turn_id: UUID,
    ordinal: int,
    outcome: ConversationTurnOutcome,
    question: str | None,
    search_question: str | None,
    scope: ResearchScope | None,
    unavailable: frozenset[UUID],
) -> PriorTurn:
    if outcome is ConversationTurnOutcome.REMOVED:
        return PriorTurn(turn_id, ordinal, outcome, None)
    return PriorTurn(
        turn_id,
        ordinal,
        outcome,
        question,
        search_question,
        _restorable(scope, unavailable),
    )


def _panel(base: ResearchScope | None, turn: EvaluatedTurn) -> ResearchScope:
    values = dict(asdict(ResearchScope() if base is None or turn.reset else base))
    requested = turn.set_.to_scope()
    defaults = ResearchScope()
    for group in turn.clear:
        values |= {name: getattr(defaults, name) for name in SCOPE_FIELD_ATTRIBUTES[group]}
    for group in turn.set_.edited_groups():
        values |= {name: getattr(requested, name) for name in SCOPE_FIELD_ATTRIBUTES[group]}
    if values["document_ids"] and not set(values["focus_document_ids"]) <= set(
        values["document_ids"]
    ):
        values["focus_document_ids"] = ()
    return ResearchScope(**values)


def _symbolic_scope(scope: ResearchScope | None, names: Mapping[UUID, str]) -> dict[str, object]:
    if scope is None:
        return {}
    data = asdict(scope)
    data["document_ids"] = [names.get(item, str(item)) for item in scope.document_ids]
    data["focus_document_ids"] = [names.get(item, str(item)) for item in scope.focus_document_ids]
    data["company_id"] = None if scope.company_id is None else names.get(scope.company_id)
    for key in ("published_from", "published_to", "cutoff_at"):
        value = data[key]
        data[key] = None if value is None else value.isoformat()
    return {key: value for key, value in data.items() if value not in ((), [], None)} | {
        "temporal_mode": scope.temporal_mode.value
    }


def _symbols(dataset: Dataset) -> dict[UUID, str]:
    names: dict[UUID, str] = {}
    specs: list[ScopeSpec] = []
    for case in dataset.cases:
        names.update({symbol_id(item): item for item in case.unavailable_documents})
        specs.extend(entry.scope for entry in case.history if entry.scope is not None)
        for turn in case.turns:
            specs.append(turn.set_)
            for expected in (turn.expected, turn.expected_after_clarification):
                if expected and expected.scope is not None:
                    specs.append(expected.scope)
    for spec in specs:
        for item in (*spec.documents, *spec.focus, *([spec.company] if spec.company else [])):
            names[symbol_id(item)] = item
    return names


async def run_case(case: Case, variant: Variant, names: Mapping[UUID, str]) -> list[TurnRecord]:
    # Admission rejects a live turn before any resolver runs. Do not award clarification credit.
    if case.busy:
        return []
    unavailable = frozenset(symbol_id(item) for item in case.unavailable_documents)
    history: list[_Entry] = []
    for ordinal, entry in enumerate(case.history):
        scope = None if entry.scope is None else entry.scope.to_scope()
        turn_id = uuid5(NAMESPACE_URL, f"urn:follow-up-benchmark:{case.id}:history:{ordinal}")
        prior = _prior(
            turn_id,
            ordinal,
            entry.outcome,
            entry.question,
            entry.search_question,
            scope,
            unavailable,
        )
        history.append(_Entry(prior, scope))

    records: list[TurnRecord] = []
    for index, turn in enumerate(case.turns):
        latest = history[-1] if history else None
        request = FollowUpInput(
            question=turn.question,
            scope=turn.set_.to_scope(),
            supplied=turn.set_.edited_groups(),
            cleared=frozenset(turn.clear),
            reset_context=turn.reset,
            prior_turns=() if latest is None else (latest.prior,),
        )
        context = TurnContext(
            request,
            _panel(None if latest is None else latest.submitted_scope, turn),
            unavailable,
            case.id,
            index,
        )
        started = perf_counter_ns()
        result = await variant.resolve(context)
        latency = perf_counter_ns() - started

        referent_text = None
        if latest is not None and not turn.reset:
            referent_text = latest.prior.search_question or latest.prior.question
        expected = turn.expected
        if turn.expected_after_clarification and records and not records[-1].score.proceeded:
            expected = turn.expected_after_clarification
        score = score_turn(
            expected,
            result,
            question=turn.question,
            referent_text=referent_text,
            previous_scope=None if latest is None else latest.submitted_scope,
        )
        records.append(
            TurnRecord(
                variant.key,
                case.id,
                case.category,
                index,
                turn.question,
                expected.decision,
                result.decision,
                result.clarification,
                result.search_question,
                None if result.scope is None else _symbolic_scope(result.scope, names),
                score,
                latency,
                result.provider_calls,
                result.usage,
                result.mock_calls,
            )
        )
        if result.proceeds:
            turn_id = uuid5(NAMESPACE_URL, f"urn:follow-up-benchmark:{case.id}:turn:{index}")
            ordinal = len(history)
            prior = _prior(
                turn_id,
                ordinal,
                turn.outcome_after,
                turn.question,
                result.search_question,
                result.scope,
                unavailable,
            )
            history.append(_Entry(prior, result.scope))
    return records


async def run_benchmark(dataset: Dataset, variants: Sequence[Variant]) -> list[TurnRecord]:
    names = _symbols(dataset)
    records: list[TurnRecord] = []
    for variant in variants:
        for case in dataset.cases:
            records.extend(await run_case(case, variant, names))
    return records


# --- Metrics and reports ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Ratio:
    count: int
    total: int

    @property
    def percent(self) -> float | None:
        return None if self.total == 0 else round(100 * self.count / self.total, 1)

    def __str__(self) -> str:
        percent = self.percent
        return (
            f"{self.count}/{self.total} (n/a)"
            if percent is None
            else (f"{self.count}/{self.total} ({percent:.1f}%)")
        )


@dataclass(frozen=True, slots=True)
class Summary:
    turns: int
    correct_intent: Ratio
    exact_intent: Ratio
    correct_clarification: Ratio
    clarification_reason_match: Ratio
    unnecessary_clarification: Ratio
    acceptable_clarification: Ratio
    missed_clarification: Ratio
    incorrect_inheritance: Ratio
    filter_preservation: Ratio
    unsupported_information: Ratio
    standalone_regression: Ratio
    provider_calls: int
    mock_calls: int
    input_tokens: int | None
    output_tokens: int | None
    cost_micro_usd: int | None
    usage_simulated: bool
    latency_median_ms: float | None
    latency_p95_ms: float | None
    retrieval_evidence_coverage: str = "not measured"
    by_category: Mapping[str, Summary] = field(default_factory=dict)


def _percentile(values: Sequence[int], fraction: float) -> int:
    """Nearest-rank percentile."""

    ordered = sorted(values)
    rank = max(1, math.ceil(fraction * len(ordered)))
    return ordered[rank - 1]


def summarize(records: Sequence[TurnRecord], *, nested: bool = True) -> Summary:
    def ratio(
        numerator: Callable[[TurnScore], bool], denominator: Callable[[TurnScore], bool]
    ) -> Ratio:
        scored = [record.score for record in records if denominator(record.score)]
        return Ratio(sum(1 for item in scored if numerator(item)), len(scored))

    usages = [record.usage for record in records if record.usage is not None]
    latencies = [record.latency_ns for record in records]
    by_category: dict[str, Summary] = {}
    if nested:
        grouped: dict[str, list[TurnRecord]] = defaultdict(list)
        for record in records:
            grouped[record.category].append(record)
        by_category = {
            category: summarize(grouped[category], nested=False)
            for category in CATEGORIES
            if category in grouped
        }
    return Summary(
        turns=len(records),
        correct_intent=ratio(lambda s: s.correct_intent, lambda s: s.expected_proceeds),
        exact_intent=ratio(lambda s: s.exact_intent, lambda s: s.expected_proceeds),
        correct_clarification=ratio(
            lambda s: s.correct_clarification, lambda s: not s.expected_proceeds
        ),
        clarification_reason_match=ratio(
            lambda s: s.clarification_reason_match, lambda s: not s.expected_proceeds
        ),
        unnecessary_clarification=ratio(
            lambda s: s.unnecessary_clarification, lambda s: s.expected_proceeds
        ),
        acceptable_clarification=ratio(
            lambda s: s.acceptable_clarification, lambda s: s.expected_proceeds
        ),
        missed_clarification=ratio(
            lambda s: s.missed_clarification, lambda s: not s.expected_proceeds
        ),
        incorrect_inheritance=ratio(lambda s: s.incorrect_inheritance, lambda s: s.proceeded),
        filter_preservation=ratio(lambda s: s.filter_preserved, lambda s: s.filter_evaluated),
        unsupported_information=ratio(lambda s: bool(s.unsupported), lambda s: s.proceeded),
        standalone_regression=ratio(
            lambda s: s.standalone_regression, lambda s: s.standalone_control
        ),
        provider_calls=sum(record.provider_calls for record in records),
        mock_calls=sum(record.mock_calls for record in records),
        input_tokens=sum(item.input_tokens for item in usages) if usages else None,
        output_tokens=sum(item.output_tokens for item in usages) if usages else None,
        cost_micro_usd=sum(item.cost_micro_usd for item in usages) if usages else None,
        usage_simulated=any(item.simulated for item in usages),
        latency_median_ms=(round(statistics.median(latencies) / 1e6, 3) if latencies else None),
        latency_p95_ms=round(_percentile(latencies, 0.95) / 1e6, 3) if latencies else None,
        by_category=by_category,
    )


_METRIC_ROWS: tuple[tuple[str, str], ...] = (
    ("Correct intent resolution", "correct_intent"),
    ("Exact intent match", "exact_intent"),
    ("Correct clarification", "correct_clarification"),
    ("Clarification reason match", "clarification_reason_match"),
    ("Unnecessary clarification", "unnecessary_clarification"),
    ("Acceptable clarification", "acceptable_clarification"),
    ("Missed clarification", "missed_clarification"),
    ("Incorrect context inheritance", "incorrect_inheritance"),
    ("Filter preservation", "filter_preservation"),
    ("Unlicensed words in search question", "unsupported_information"),
    ("Standalone regression rate", "standalone_regression"),
)


def _usage_text(summary: Summary) -> str:
    if summary.input_tokens is None:
        return "none recorded"
    label = "simulated" if summary.usage_simulated else "measured"
    return (
        f"{summary.input_tokens} in / {summary.output_tokens} out tokens, "
        f"{summary.cost_micro_usd} micro-USD ({label})"
    )


def render_report(
    dataset: Dataset,
    variants: Sequence[Variant],
    summaries: Mapping[str, Summary],
    records: Sequence[TurnRecord],
    created_at: datetime,
) -> str:
    keys = [variant.key for variant in variants]
    lines = [
        "# Follow-up resolution benchmark",
        "",
        f"- Dataset: `{dataset.version}`, {len(dataset.cases)} cases, "
        f"{dataset.turn_count} scored turns, sha256 `{dataset.sha256}`",
        f"- Admission controls excluded before resolution (CONVERSATION_BUSY): "
        f"{', '.join(dataset.busy_controls) or 'none'}",
        f"- Created: {created_at.isoformat()}",
        "- Scope: resolution quality on synthetic cases only. Retrieval evidence coverage is "
        "not measured. Simulated usage is never measured model quality.",
        "",
        "| Variant | Description |",
        "| --- | --- |",
        *(f"| {variant.key} | {variant.label} |" for variant in variants),
        "",
        "## Overall",
        "",
        "| Metric | " + " | ".join(keys) + " |",
        "| --- |" + " --- |" * len(keys),
    ]
    for label, name in _METRIC_ROWS:
        cells = [str(getattr(summaries[key], name)) for key in keys]
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    lines += [
        "| Mock adapter attempts | "
        + " | ".join(str(summaries[key].mock_calls) for key in keys)
        + " |",
        "| Additional provider calls | "
        + " | ".join(str(summaries[key].provider_calls) for key in keys)
        + " |",
        "| Token usage and cost | "
        + " | ".join(_usage_text(summaries[key]) for key in keys)
        + " |",
        "| Median latency (ms) | "
        + " | ".join(str(summaries[key].latency_median_ms) for key in keys)
        + " |",
        "| P95 latency (ms) | "
        + " | ".join(str(summaries[key].latency_p95_ms) for key in keys)
        + " |",
        "| Retrieval evidence coverage | " + " | ".join("not measured" for _ in keys) + " |",
        "",
        "## By category",
        "",
        "Correct intent / correct clarification / unnecessary clarification / incorrect "
        "inheritance per variant.",
        "",
        "| Category | " + " | ".join(keys) + " |",
        "| --- |" + " --- |" * len(keys),
    ]
    for category in CATEGORIES:
        cells = []
        for key in keys:
            part = summaries[key].by_category.get(category)
            if part is None:
                cells.append("-")
                continue
            cells.append(
                f"{part.correct_intent} / {part.correct_clarification} / "
                f"{part.unnecessary_clarification} / {part.incorrect_inheritance}"
            )
        lines.append(f"| {category} | " + " | ".join(cells) + " |")
    lines += ["", "## Failures", ""]
    for record in records:
        score = record.score
        failed = (
            (
                score.expected_proceeds
                and not score.correct_intent
                and not score.acceptable_clarification
            )
            or score.standalone_regression
            or score.missed_clarification
            or score.incorrect_inheritance
            or (score.filter_evaluated and not score.filter_preserved)
        )
        if failed:
            outcome = record.search_question or (
                record.clarification.value if record.clarification else record.decision.value
            )
            lines.append(
                f"- {record.variant} `{record.case_id}#{record.turn_index}` "
                f"expected {record.expected_decision.value}, got {record.decision.value}: "
                f"{json.dumps(outcome)}"
                + (f"; unsupported {list(score.unsupported)}" if score.unsupported else "")
            )
    return "\n".join(lines) + "\n"


def _record_json(record: TurnRecord) -> str:
    data = asdict(record)
    data["score"]["unsupported"] = list(record.score.unsupported)
    return json.dumps({"type": "turn", **data}, default=str, sort_keys=True)


def write_results(
    output_dir: Path,
    dataset: Dataset,
    variants: Sequence[Variant],
    records: Sequence[TurnRecord],
    created_at: datetime,
) -> tuple[Path, Path]:
    """Write machine-readable records and a Markdown report into a new directory."""

    output_dir.mkdir(parents=True, exist_ok=False)
    summaries = {
        variant.key: summarize([item for item in records if item.variant == variant.key])
        for variant in variants
    }
    results = output_dir / "results.jsonl"
    with results.open("w", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "type": "run",
                    "dataset_version": dataset.version,
                    "excluded_busy_controls": dataset.busy_controls,
                    "dataset_sha256": dataset.sha256,
                    "created_at": created_at.isoformat(),
                    "variants": {variant.key: variant.label for variant in variants},
                    "retrieval_evidence_coverage": "not measured",
                },
                sort_keys=True,
            )
            + "\n"
        )
        for record in records:
            handle.write(_record_json(record) + "\n")
        for key, summary in summaries.items():
            handle.write(
                json.dumps(
                    {"type": "summary", "variant": key, **asdict(summary)},
                    default=str,
                    sort_keys=True,
                )
                + "\n"
            )
    report = output_dir / "report.md"
    report.write_text(render_report(dataset, variants, summaries, records, created_at))
    return results, report


def _variants(argument: str) -> list[Variant]:
    keys = [item.strip().upper() for item in argument.split(",") if item.strip()]
    unknown = [key for key in keys if key not in VARIANTS]
    if not keys or unknown:
        raise argparse.ArgumentTypeError(f"unknown variants: {unknown or argument!r}")
    return [VARIANTS[key] for key in keys]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dataset", type=Path, default=DATASET_PATH)
    parser.add_argument("--variants", type=_variants, default=_variants("A,B"))
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument(
        "--validate-only", action="store_true", help="Validate the dataset without any variant."
    )
    args = parser.parse_args(argv)
    try:
        dataset = load_dataset(args.dataset)
    except (OSError, BenchmarkError) as error:
        print(f"invalid dataset: {error}", file=sys.stderr)
        return 2
    print(
        f"dataset {dataset.version}: {len(dataset.cases)} cases, "
        f"{dataset.turn_count} scored turns, {len(dataset.busy_controls)} busy controls, "
        f"sha256 {dataset.sha256}"
    )
    if args.validate_only:
        return 0
    created_at = datetime.now(UTC)
    output_dir = args.output_dir or DEFAULT_OUTPUT_ROOT / (
        f"{created_at:%Y%m%dT%H%M%SZ}-{dataset.sha256[:8]}"
    )
    records = asyncio.run(run_benchmark(dataset, args.variants))
    results, report = write_results(output_dir, dataset, args.variants, records, created_at)
    print(f"wrote {results} and {report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
