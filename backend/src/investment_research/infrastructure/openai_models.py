"""Versioned, allowlisted OpenAI research-model prices and identifiers."""

from dataclasses import dataclass
from types import MappingProxyType

from investment_research.modules.research.contracts import ResearchModel


@dataclass(frozen=True, slots=True)
class ResearchModelPrice:
    """Standard short-context USD prices in micro-dollars per million tokens."""

    input_micro_usd_per_million_tokens: int
    output_micro_usd_per_million_tokens: int


RESEARCH_MODEL_PRICES = MappingProxyType(
    {
        ResearchModel.SOL: ResearchModelPrice(2_000_000, 10_000_000),
        ResearchModel.TERRA: ResearchModelPrice(2_000_000, 12_000_000),
        ResearchModel.TERRA_6_1: ResearchModelPrice(1_000_000, 5_000_000),
        ResearchModel.LUNA: ResearchModelPrice(200_000, 1_200_000),
        ResearchModel.LUNA_6: ResearchModelPrice(100_000, 500_000),
    }
)


def answer_config_version(model: ResearchModel) -> str:
    """Give each answer model an independently traceable configuration version."""

    revision = 2 if model is ResearchModel.TERRA else 1
    return f"openai-{model.value}-low-answer-v{revision}"


def support_config_version(model: ResearchModel) -> str:
    """Give each support model an independently traceable configuration version."""

    return f"openai-{model.value}-low-support-v1"
