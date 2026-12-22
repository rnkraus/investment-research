"""Local metadata-only preview for one searchable SEC HTML version."""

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
    args = cli.parse_args()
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
        print(
            json.dumps(
                service.preview_html(
                    FixedLocalIdentityContextProvider().resolve(),
                    args.version_id,
                    ProviderBudgetPolicy(limit),
                )
            )
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("SEC preview unavailable") from None
