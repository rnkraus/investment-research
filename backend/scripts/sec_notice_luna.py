"""Budgeted SEC review via the existing research pilot ledger. No publication."""

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from functools import partial
from uuid import NAMESPACE_URL, uuid5

from investment_research.bootstrap import ApiContainer, build_api_container
from investment_research.infrastructure.generation.openai_luna_reranker import (
    OpenAILunaReranker,
)
from investment_research.infrastructure.generation.sec_notice import PROMPT
from investment_research.modules.operations.application import ProviderOperationAttempt
from investment_research.modules.operations.domain import (
    ProviderOperationErrorCode,
    ProviderOperationKind,
    ProviderUsage,
)
from investment_research.modules.processing.html_notice_review import (
    MAX_BLOCKS,
    MAX_BYTES,
    MODEL,
    PROFILE,
    Ranking,
)
from investment_research.modules.research.contracts import ResearchRetrievalInput
from investment_research.modules.research.domain import ResearchRequest
from investment_research.modules.research.persistence import (
    SqlAlchemyResearchRepository,
)
from investment_research.settings import load_api_settings

VERSION = PROFILE + "-holdout"
LIMIT = 100_000


def judge(provider: OpenAILunaReranker, payload: str) -> tuple[Ranking, ProviderUsage]:
    response = provider.client.with_options(max_retries=0).responses.parse(
        model=provider.model,
        instructions=PROMPT,
        input=payload,
        text_format=Ranking,
        reasoning={"effort": "none"},
        max_output_tokens=2304,
        store=False,
        background=False,
        tools=[],
        truncation="disabled",
        timeout=60,
    )
    if response.status != "completed" or response.output_parsed is None or response.usage is None:
        raise ValueError("Incomplete ranking")
    return response.output_parsed, ProviderUsage(
        input_units=response.usage.input_tokens,
        output_units=response.usage.output_tokens,
    )


def run(app: ApiContainer) -> None:
    remaining = LIMIT
    ctx = app.identity_context_provider.resolve()
    luna = app.retrieve_research_service._luna_reranker
    if (
        not luna
        or not isinstance(luna.provider, OpenAILunaReranker)
        or luna.provider.model != luna.model
        or luna.model != MODEL
    ):
        raise ValueError("Luna unavailable")
    print("READY", flush=True)
    for index, line in enumerate(sys.stdin, 1):
        if index > 20 or len(line) > 180000:
            raise ValueError("Invalid batch")
        item = json.loads(line)
        rows = item["input"]["blocks"]
        if not 1 <= len(rows) <= MAX_BLOCKS:
            raise ValueError("Invalid block count")
        payload = json.dumps(item["input"], ensure_ascii=False)
        if len(payload.encode()) > MAX_BYTES:
            raise ValueError("Payload limit")
        maximum = ProviderUsage(input_units=len(payload.encode()) + 8192, output_units=2304)
        ceiling = luna.cost_policy.cost_for(maximum)
        if not 0 < ceiling <= remaining:
            print("BUDGET_STOP", flush=True)
            return
        version = VERSION
        question = "SEC notice holdout v2: classify public filing excerpts."
        request = ResearchRequest(
            id=uuid5(NAMESPACE_URL, f"{version}/{ctx.workspace_id}/{item['digest']}"),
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
            partial(judge, luna.provider, payload),
            lambda result: result[1],
            lambda _: ProviderOperationErrorCode.UNAVAILABLE,
        )

        cost = luna.cost_policy.cost_for(usage)
        remaining -= cost
        answers = {c.case: c.rule for c in ranking.choices}
        if (
            cost > ceiling
            or len(ranking.choices) != len(rows)
            or set(answers) != {r["case"] for r in rows}
        ):
            raise ValueError("Invalid response")
        print(
            json.dumps(
                dict(
                    labels=answers,
                    micro_usd=cost,
                    inputs=usage.input_units,
                    outputs=usage.output_units,
                )
            ),
            flush=True,
        )


def main() -> None:
    cli = argparse.ArgumentParser(allow_abbrev=False)
    mode = cli.add_mutually_exclusive_group(required=True)

    mode.add_argument("--live", action="store_true")
    cli.parse_args()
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
        run(app)
    finally:
        app.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(type(exc).__name__, flush=True)
        sys.exit(1)
