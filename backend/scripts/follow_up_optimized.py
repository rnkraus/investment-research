"""Offline regression comparison for the final follow-up rules. No provider dispatch."""

import asyncio
import re
from dataclasses import replace
from datetime import UTC, datetime

from investment_research.modules.research.follow_up import (
    ClarificationReason,
    FollowUpDecision,
    resolve_follow_up,
)
from scripts import follow_up_benchmark as bench
from scripts import follow_up_holdout as holdout
from scripts.follow_up_validation import (
    Reason,
    impact_question,
    independent_event,
    previous_quarter,
    review_text,
)

_THIS = re.compile(
    r"^(?:what|how|why|when|where) (?:does|did|would|could|will|can|is|was) this"
    r"(?:[?!.]| (?:mean|affect|impact|influence|change|happen|work|cost|matter|lead|imply)\b|$)",
    re.I,
)
_OTHER = re.compile(r"\bthe other ones?\b", re.I)
_RANGE = re.compile(r"(?:and )?from (20[0-9]{2}) to (20[0-9]{2})\??", re.I)


async def optimized(context: bench.TurnContext) -> bench.VariantResult:
    request = context.request
    q = request.question.strip()
    base = await bench.extended(context)
    if base.decision is FollowUpDecision.STANDALONE and (_THIS.search(q) or _OTHER.search(q)):
        # Reuse the resolver's checks for unavailable history, conflicting issuers and reset.
        dependent = (
            _OTHER.sub("it", q)
            if _OTHER.search(q)
            else re.sub(r"\bthis\b", "that", q, count=1, flags=re.I)
        )
        guarded = resolve_follow_up(replace(request, question=dependent))
        if guarded.decision is not FollowUpDecision.CLARIFICATION_REQUIRED:
            return bench.VariantResult(
                FollowUpDecision.CLARIFICATION_REQUIRED,
                None,
                base.scope,
                ClarificationReason.AMBIGUOUS_REFERENCE,
            )
        base = bench.VariantResult(guarded.decision, None, guarded.scope, guarded.clarification)
    if base.clarification is not ClarificationReason.AMBIGUOUS_REFERENCE or base.scope is None:
        return base
    if _OTHER.search(q):
        return base
    if independent_event(q, base.scope, expanded=True):
        return bench.with_availability(
            bench.VariantResult(FollowUpDecision.STANDALONE, request.question, base.scope), context
        )
    prior = request.prior_turns[-1]
    previous = prior.search_question or prior.question
    if not previous or max(len(q), len(previous)) > 512:
        return base
    candidate = previous_quarter(previous, q) or impact_question(previous, q)
    period = _RANGE.fullmatch(q)
    if period and period[1] < period[2] and len(re.findall(r"\b\d+\b", previous)) == 1:
        candidate = re.sub(r"\bin 20[0-9]{2}(?=\??$)", f"from {period[1]} to {period[2]}", previous)
    if candidate:
        review = review_text(candidate, previous, q, None)
        if review.reason is Reason.ACCEPTED:
            return bench.with_availability(
                bench.VariantResult(FollowUpDecision.RESOLVED, review.accepted, base.scope), context
            )
    return base


def main() -> None:
    variants = [
        bench.VARIANTS["B"],
        bench.VARIANTS["C"],
        bench.Variant("C+", "Earlier topic rules with simulated clarification", holdout.dry_route),
        bench.Variant("E", "Revised local rules only", optimized),
    ]
    for dataset in (bench.load_dataset(), holdout.dataset()):
        now = datetime.now(UTC)
        root = bench.DEFAULT_OUTPUT_ROOT / f"regression-{now:%Y%m%dT%H%M%S%fZ}-{dataset.sha256[:8]}"
        records = asyncio.run(bench.run_benchmark(dataset, variants))
        _, report = bench.write_results(root, dataset, variants, records, now)
        print(report)


if __name__ == "__main__":
    main()
