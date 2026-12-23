"""One approval-scoped monthly reservation for the disposable 9.6 worker.

Only aggregate usage crosses this pipe. The existing API never receives text.
"""

import os
import sys
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid5

from investment_research.bootstrap import build_api_container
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


def receipt() -> ProviderUsage:
    print("RESERVED", flush=True)
    return ProviderUsage.model_validate_json(sys.stdin.readline(256))


def main() -> None:
    if os.environ.get("CI") or sys.argv[1:] != ["--notice-live"]:
        raise SystemExit(2)
    settings = load_api_settings(env_file=None)
    if (
        settings.environment != "development"
        or settings.runtime_location != "container"
        or settings.research_profile != "m1-5-citable-units"
    ):
        raise SystemExit(2)
    app = build_api_container(settings)
    try:
        ctx = app.identity_context_provider.resolve()
        luna = app.retrieve_research_service._luna_reranker
        maximum = ProviderUsage(input_units=56192, output_units=2304)
        if (
            luna is None
            or luna.model != "gpt-6-luna"
            or not 0 < luna.cost_policy.cost_for(maximum) <= 10000
        ):
            raise SystemExit(2)
        version = "sec-notice-meta-v2-acceptance-9.6"
        question = "Technical SEC notice acceptance 9.6 (isolated import)."
        request = ResearchRequest(
            id=uuid5(NAMESPACE_URL, f"{version}/{ctx.workspace_id}"),
            workspace_id=ctx.workspace_id,
            question=question,
            temporal_mode=ResearchRetrievalInput(question=question).temporal_mode,
            created_at=datetime.now(UTC),
        )
        with app.session_factory.begin() as session:
            SqlAlchemyResearchRepository(session).add_request(ctx, request)
        usage = luna.executor.execute(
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
            receipt,
            lambda value: value,
            lambda _: ProviderOperationErrorCode.UNAVAILABLE,
        )
        print(luna.cost_policy.cost_for(usage), flush=True)
    finally:
        app.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(type(exc).__name__) from None
