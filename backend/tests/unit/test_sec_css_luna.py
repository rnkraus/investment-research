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


def test_observed_labels_and_offline_guard(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json
    from types import SimpleNamespace

    from investment_research.infrastructure.parsing import sec_html
    from scripts.sec_css_luna import OBSERVED
    from scripts.verify_sec_corpus import CENSUS, simulation_rules

    ranking = Ranking(
        choices=[
            Choice.model_validate(dict(case=i, rule=r)) for i, (_, r) in enumerate(OBSERVED, 1)
        ]
    )
    report = score(ranking, observed=True)
    codes = "".join(str(report[f"choice_{i}"]) for i in range(1, 13))
    assert codes == "110000000003"
    assert simulation_rules("1" * 12) == simulation_rules(codes)
    for invalid in ("1" * 11, "1" * 13, "x" * 12):
        with pytest.raises(ValueError):
            simulation_rules(invalid)

    def lifted(item: str) -> str:
        return f'<span style="position:relative;top:-2pt">{item}</span>'

    original = (
        f"<html><body><p>abc{lifted('®')}</p><p>1{lifted('st')}</p>"
        f"<p>abc{lifted('12')}</p><p>abc{lifted('™')}{lifted('ab')}</p>"
        f'<p style="height:5pt">abc{lifted("®")}</p><p>normal</p></body></html>'
    ).encode()
    # Recreate the historical v3.9 baseline for this simulation only.
    monkeypatch.setattr(sec_html, "_lifted_marker", lambda *_: False)
    for choices, n in [(None, 0), (codes, 2), ("1" * 12, 2)]:
        namespace = dict(
            original=original, json=json, result=SimpleNamespace(status="SUCCESS_WITH_WARNINGS")
        )
        previous = vars(sec_html)["fingerprint"]
        try:
            exec(simulation_rules(choices) + CENSUS, namespace)
        finally:
            vars(sec_html)["fingerprint"] = previous
        counts = json.loads(capsys.readouterr().out)
        assert counts["recovered_blocks"] == n
        assert counts["recovered_characters"] == (7 if n else 0)
