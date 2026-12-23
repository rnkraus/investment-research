"""Local preview or explicit upgrade for one searchable SEC HTML version."""

import argparse
import json
from uuid import UUID

from investment_research.infrastructure.database.processing_retry import PostgresProcessingRecovery
from investment_research.infrastructure.database.session import (
    create_database_engine,
    create_session_factory,
)
from investment_research.modules.identity.application import FixedLocalIdentityContextProvider
from investment_research.modules.operations.application import ProviderBudgetPolicy
from investment_research.settings import load_api_settings


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--version-id", required=True, type=UUID)
    cli.add_argument("--confirm-run", type=UUID)
    cli.add_argument("--request-id", type=UUID)
    args = cli.parse_args()
    if (args.confirm_run is None) != (args.request_id is None):
        cli.error("--confirm-run and --request-id are required together")
    settings = load_api_settings(env_file=None)
    limit = settings.provider_monthly_budget_micro_usd
    if (
        settings.environment != "development"
        or settings.sec is None
        or settings.sec.mode != "local_html_chat"
        or not settings.sec.permits_html(settings)
        or limit is None
    ):
        raise SystemExit("Local SEC chat with a monthly budget is required")
    engine = create_database_engine(settings)
    try:
        service = PostgresProcessingRecovery(
            create_session_factory(engine), enabled=True, include_sec_html=True
        )
        context = FixedLocalIdentityContextProvider().resolve()
        budget = ProviderBudgetPolicy(limit)
        if args.confirm_run is None:
            print(json.dumps(service.preview_html(context, args.version_id, budget)))
        else:
            run = service.queue_html(
                context,
                args.version_id,
                budget,
                expected_run=args.confirm_run,
                request_id=args.request_id,
            )
            print(json.dumps({"processing_run_id": str(run)}))
    finally:
        engine.dispose()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("SEC preview or upgrade unavailable") from None
