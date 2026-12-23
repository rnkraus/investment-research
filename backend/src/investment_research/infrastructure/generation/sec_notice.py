"""One stateless Luna classification of an eligible SEC processing window."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from openai import OpenAI

from investment_research.infrastructure.openai_models import RESEARCH_MODEL_PRICES
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import (
    ExecuteProviderOperationService,
    ProviderCostPolicy,
    ProviderOperationAttempt,
)
from investment_research.modules.operations.domain import (
    ProviderOperationErrorCode,
    ProviderOperationKind,
    ProviderUsage,
)
from investment_research.modules.processing.html_notice_review import (
    MODEL,
    PROFILE,
    NoticeMetadata,
    Ranking,
    Window,
)
from investment_research.modules.research.contracts import ResearchModel

PROMPT = Path(__file__).with_name("sec_notice_prompt_v2.txt").read_text(encoding="utf-8")
OUTPUT_LIMIT = 2304


def create_notice_client(key: str) -> OpenAI:
    return OpenAI(api_key=key, timeout=60, max_retries=0)


@dataclass(frozen=True, slots=True)
class AccountedNoticeReview:
    client: OpenAI
    executor: ExecuteProviderOperationService

    def __call__(
        self,
        context: WorkspaceContext,
        run_id: UUID,
        metadata: NoticeMetadata,
        window: Window,
        check_source: Callable[[], None],
    ) -> Ranking:
        payload = metadata.payload(window)
        price = RESEARCH_MODEL_PRICES[ResearchModel.LUNA_6]
        attempt = ProviderOperationAttempt(
            correlation_id=uuid4(),
            processing_run_id=run_id,
            research_request_id=None,
            operation=ProviderOperationKind.SEC_NOTICE_REVIEW,
            provider="openai",
            model=MODEL,
            configuration_version=PROFILE,
            maximum_usage=ProviderUsage(
                input_units=len(payload.encode()) + 8192, output_units=OUTPUT_LIMIT
            ),
            cost_policy=ProviderCostPolicy(
                input_micro_usd_per_million_units=price.input_micro_usd_per_million_tokens,
                output_micro_usd_per_million_units=price.output_micro_usd_per_million_tokens,
            ),
        )

        def request() -> tuple[Ranking, ProviderUsage]:
            # The budget lock may have waited. Check ownership again before disclosure.
            check_source()
            response = self.client.with_options(max_retries=0).responses.parse(
                model=MODEL,
                instructions=PROMPT,
                input=payload,
                text_format=Ranking,
                reasoning={"effort": "none"},
                max_output_tokens=OUTPUT_LIMIT,
                store=False,
                background=False,
                tools=[],
                truncation="disabled",
                timeout=60,
            )
            if (
                response.status != "completed"
                or response.output_parsed is None
                or response.usage is None
            ):
                raise ValueError("Incomplete SEC review")
            return response.output_parsed, ProviderUsage(
                input_units=response.usage.input_tokens, output_units=response.usage.output_tokens
            )

        result, _ = self.executor.execute(
            context,
            attempt,
            request,
            lambda pair: pair[1],
            lambda _: ProviderOperationErrorCode.UNAVAILABLE,
        )
        return result
