"""The exported exact API request equals what the OpenAI SDK actually sends, offline."""

import json
from uuid import UUID

import pytest

from investment_research.infrastructure.generation.openai import OpenAIAnswerGenerator
from investment_research.infrastructure.generation.openai_citable_units import (
    OpenAICitableUnitAnswerGenerator,
)
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.research.contracts import (
    AnswerGenerationInput,
    AnswerGenerationSource,
    ResearchModel,
)
from investment_research.modules.research.ports import (
    AnswerGenerationProviderConfigurationError,
    AnswerRequestRenderer,
)
from tests.research_fakes import SYNTHETIC_API_KEY, capturing_openai_client
from tests.unit.test_openai_citable_unit_answer_generator import make_input


def plain_input() -> AnswerGenerationInput:
    return AnswerGenerationInput(
        research_request_id=UUID(int=11),
        question="What was the synthetic FY2025 revenue?",
        sources=(
            AnswerGenerationSource(
                retrieval_candidate_id=UUID(int=12),
                chunk_id=UUID(int=13),
                document_id=UUID(int=14),
                document_version_id=UUID(int=15),
                structure_block_id=UUID(int=16),
                source_locator_kind=SourceLocatorKind.PDF_PAGE,
                page_number=3,
                text="Synthetic FY2025 revenue was $10.0 million.",
            ),
        ),
    )


@pytest.mark.parametrize("citable", [False, True], ids=["m1-generator", "citable-generator"])
def test_rendered_request_equals_the_body_the_sdk_sends(citable: bool) -> None:
    with capturing_openai_client() as (client, captured):
        generator: OpenAIAnswerGenerator
        if citable:
            generator = OpenAICitableUnitAnswerGenerator(
                client=client,
                model=ResearchModel.SOL,
            )
            generation_input: AnswerGenerationInput = make_input()
        else:
            generator = OpenAIAnswerGenerator(
                client=client,
                model=ResearchModel.TERRA,
            )
            generation_input = plain_input()

        rendered = generator.render_request(generation_input)
        with pytest.raises(AnswerGenerationProviderConfigurationError):
            generator.generate(generation_input)

    assert isinstance(generator, AnswerRequestRenderer)
    assert len(captured) == 1
    request = captured[0]
    assert request.url.path.endswith("/responses")
    assert rendered.provider == "openai"
    assert rendered.api == "responses"
    assert rendered.body == json.loads(request.content)
    exported = json.dumps(rendered.model_dump())
    assert SYNTHETIC_API_KEY not in exported
    assert "Authorization" not in exported
    assert "synthetic.invalid" not in exported
    assert "timeout" not in rendered.body
