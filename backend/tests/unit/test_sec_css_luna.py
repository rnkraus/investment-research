"""Offline contract checks for the one-shot SEC layout pilot."""

from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from investment_research.infrastructure.generation.openai_luna_reranker import OpenAILunaReranker
from scripts.sec_css_luna import CASES, Choice, Ranking, run, score


def test_grades_are_complete_and_do_not_confuse_review_with_release() -> None:
    ranking = Ranking.model_validate(
        {"choices": [{"case": i, "rule": rule} for i, (_, rule) in enumerate(CASES, 1)]}
    )
    assert score(ranking) == dict(cases=12, correct=12, unsafe=0, missed_markers=0)
    ranking.choices[0] = Choice(case=1, rule="keep")
    assert score(ranking)["unsafe"] == score(ranking)["missed_markers"] == 1
    ranking.choices[0] = ranking.choices[1]
    with pytest.raises(ValueError, match="duplicate"):
        score(ranking)
    with pytest.raises(ValidationError):
        Choice.model_validate(dict(case=1, rule="keep", text="invented"))


def test_dry_run_and_cost_limit_cannot_create_a_request_or_call_provider() -> None:
    app = MagicMock()
    luna = app.retrieve_research_service._luna_reranker
    luna.model = "gpt-6-luna"
    client = MagicMock()
    luna.provider = OpenAILunaReranker(client, luna.model)
    luna.cost_policy.cost_for.return_value = 815
    assert run(app, live=False)["maximum_micro_usd"] == 815
    luna.cost_policy.cost_for.return_value = 50001
    with pytest.raises(ValueError, match="ceiling"):
        run(app, live=True)
    app.session_factory.begin.assert_not_called()
    luna.executor.execute.assert_not_called()
    client.with_options.assert_not_called()
