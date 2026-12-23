"""One opt-in Luna ranking of fixed synthetic SEC layout cases. No parser write path."""

import argparse
import json
import os
from datetime import UTC, datetime
from functools import partial
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict, Field

from investment_research.bootstrap import ApiContainer, build_api_container
from investment_research.infrastructure.generation.openai_luna_reranker import OpenAILunaReranker
from investment_research.modules.operations.application import ProviderOperationAttempt
from investment_research.modules.operations.domain import (
    ProviderOperationErrorCode,
    ProviderOperationKind,
    ProviderUsage,
)
from investment_research.modules.research.contracts import ResearchRetrievalInput
from investment_research.modules.research.domain import ResearchRequest
from investment_research.modules.research.persistence import SqlAlchemyResearchRepository
from investment_research.settings import load_api_settings

VERSION = "sec-css-rank-pilot-v1"
LIMIT = 50000
PROMPT = """Rank the safest handling rule for each independent abstract CSS layout.
Return one answer for every case ID. All units are px. Assume ordinary visible text
and no other styles unless stated. Choose keep for clearly visible ordinary text,
raise for a clearly superscript digit that must remain separated from an amount,
exclude for invisible text or struck amounts, and review for uncertain visibility
or ambiguous number placement. Never infer the meaning of a financial value."""
# Each tuple gives abstract features and a predeclared label. Send only features.
CASES = (
    ("relative top -3, digit immediately after amount, vertical-align super", "raise"),
    ("relative top -3, ordinary letters, line-height 20, no clipping", "keep"),
    ("relative top -3, ordinary letters, parent height 0 overflow hidden", "exclude"),
    ("relative top -3, digit adjacent to amount, parent layout unknown", "review"),
    ("indent -12, padding-left 12, width 300, no clipping", "keep"),
    ("indent -12, padding-left 0, parent clips, glyph widths unknown", "review"),
    ("position absolute left -9999, parent width 300 overflow hidden, width 100", "exclude"),
    ("position relative top -2, parent display none", "exclude"),
    ("indent -20, parent padding unknown, overflow unknown", "review"),
    ("amount with text-decoration line-through", "exclude"),
    ("superscript digit immediately after percentage, no clipping", "raise"),
    ("position relative top 0, plain text, white on black", "keep"),
)


# Separate evaluation set from the two offline censuses. Only categorical
# descriptions cross the provider boundary. No raw attribute values or text.
OBSERVED = (
    (
        "small relative upward shift, isolated trademark or copyright glyph, no clipping flags",
        "keep",
    ),
    (
        "small relative upward shift, English ordinal suffix following a digit, no clipping flags",
        "keep",
    ),
    (
        "relative upward shift, one to three digits, no explicit superscript, context unresolved",
        "review",
    ),
    ("relative upward shift, mixed digits and punctuation, meaning unresolved", "review"),
    ("relative upward shift, letters of unspecified length, baseline context missing", "review"),
    ("relative upward shift, other symbol sequence, contents unknown", "review"),
    ("relative upward shift with height or clipping or transform flags, extent unknown", "review"),
    ("negative indent with padding or margin, compensation unresolved", "review"),
    ("negative indent without local spacing, parent geometry unknown", "review"),
    ("indent outside accepted range, geometry unknown", "review"),
    ("negative positioned offset, axis and clipping unknown", "review"),
    ("struck text in a financial statement, potential number", "exclude"),
)
if len(OBSERVED) != len(CASES):
    raise ValueError("Unexpected pilot size")


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    case: int = Field(ge=1, le=len(CASES))
    rule: Literal["keep", "raise", "exclude", "review"]


class Ranking(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    choices: list[Choice] = Field(min_length=len(CASES), max_length=len(CASES))


def score(ranking: Ranking, *, observed: bool = False) -> dict[str, int]:
    cases = OBSERVED if observed else CASES
    answers = {row.case: row.rule for row in ranking.choices}
    if set(answers) != set(range(1, len(CASES) + 1)):
        raise ValueError("Incomplete or duplicate case IDs")
    return dict(
        **(
            {
                f"choice_{i}": ("review", "keep", "raise", "exclude").index(rule)
                for i, rule in answers.items()
            }
            if observed
            else {}
        ),
        cases=len(CASES),
        correct=sum(answers[i] == label for i, (_, label) in enumerate(cases, 1)),
        unsafe=sum(
            answers[i] in {"keep", "raise"} and answers[i] != label
            for i, (_, label) in enumerate(cases, 1)
        ),
        missed_markers=sum(
            answers[i] != "raise" and label == "raise" for i, (_, label) in enumerate(cases, 1)
        ),
    )


def judge(
    provider: OpenAILunaReranker, payload: str, *, observed: bool = False
) -> tuple[Ranking, ProviderUsage]:
    response = provider.client.with_options(max_retries=0).responses.parse(
        model=provider.model,
        instructions=PROMPT if observed else PROMPT.replace("abstract CSS", "synthetic CSS"),
        input=payload,
        text_format=Ranking,
        reasoning={"effort": "none"},
        max_output_tokens=600,
        store=False,
        background=False,
        tools=[],
        truncation="disabled",
        timeout=30,
    )
    if response.status != "completed" or response.output_parsed is None or response.usage is None:
        raise ValueError("Incomplete ranking")
    return response.output_parsed, ProviderUsage(
        input_units=response.usage.input_tokens, output_units=response.usage.output_tokens
    )


def run(app: ApiContainer, *, live: bool, observed: bool = False) -> dict[str, int]:
    cases = OBSERVED if observed else CASES
    version = "sec-css-observed-v1" if observed else VERSION
    ctx = app.identity_context_provider.resolve()
    luna = app.retrieve_research_service._luna_reranker
    if (
        luna is None
        or not isinstance(luna.provider, OpenAILunaReranker)
        or luna.model != "gpt-6-luna"
        or luna.provider.model != luna.model
    ):
        raise ValueError("Luna unavailable")
    payload = json.dumps(
        [dict(case=i, features=features) for i, (features, _) in enumerate(cases, 1)]
    )
    maximum = ProviderUsage(input_units=len(payload.encode()) + 4096, output_units=600)
    ceiling = luna.cost_policy.cost_for(maximum)
    if not 0 < ceiling <= LIMIT:
        raise ValueError("Pilot ceiling exceeded")
    if not live:
        return dict(cases=len(CASES), maximum_micro_usd=ceiling)
    # A stable primary key makes a second invocation fail before another paid call.
    question = "SEC CSS diagnostic v1: rank handling rules for synthetic layout cases."
    if observed:
        question = (
            "SEC CSS diagnostic: rank rules for abstract layout classes from the local census."
        )
    request = ResearchRequest(
        id=uuid5(NAMESPACE_URL, f"{version}/{ctx.workspace_id}"),
        workspace_id=ctx.workspace_id,
        question=question,
        temporal_mode=ResearchRetrievalInput(question=question).temporal_mode,
        created_at=datetime.now(UTC),
    )
    with app.session_factory.begin() as session:
        SqlAlchemyResearchRepository(session).add_request(ctx, request)
    ranking, usage = luna.executor.execute(
        ctx,
        ProviderOperationAttempt(
            correlation_id=request.id,
            research_request_id=request.id,
            processing_run_id=None,
            operation=ProviderOperationKind.RERANKING,
            provider="openai",
            model=luna.model,
            configuration_version=version,
            maximum_usage=maximum,
            cost_policy=luna.cost_policy,
        ),
        partial(judge, luna.provider, payload, observed=observed),
        lambda result: result[1],
        lambda _: ProviderOperationErrorCode.UNAVAILABLE,
    )
    return dict(
        **score(ranking, observed=observed),
        cost_micro_usd=luna.cost_policy.cost_for(usage),
        input_tokens=usage.input_units,
        output_tokens=usage.output_units,
    )


def main() -> None:
    cli = argparse.ArgumentParser(allow_abbrev=False)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--live", action="store_true")
    cli.add_argument("--observed", action="store_true")
    args = cli.parse_args()
    if os.environ.get("CI"):
        raise SystemExit(2)
    settings = load_api_settings(env_file=None)
    if (
        settings.environment != "development"
        or settings.runtime_location != "container"
        or settings.research_profile != "m1-5-citable-units"
        or not settings.provider_monthly_budget_micro_usd
    ):
        raise SystemExit("Local budgeted M1.5 required")
    app = build_api_container(settings)
    try:
        print(json.dumps(run(app, live=args.live, observed=args.observed)))
    finally:
        app.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(type(exc).__name__) from None
