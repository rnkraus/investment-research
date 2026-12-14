import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from scripts import expansion_de as de
from scripts.expansion_pilot import fuse


def test_planner_inputs_isolate_initial_passages() -> None:
    hits = [dict(title="Doc", page_number=i, passage="x" * 1000) for i in range(10)]
    assert json.loads(de.payload("question", hits, "D")) == {"question": "question"}
    excerpts = json.loads(de.payload("question", hits, "E"))["excerpts"]
    assert [item["page"] for item in excerpts] == list(range(4))
    assert all(len(item["text"]) == 600 for item in excerpts)
    with pytest.raises(ValidationError):
        de.Plan.model_validate({"expansions": [{"keyword_query": "a", "semantic_query": "b"}] * 3})


def test_comparison_keeps_baseline_and_deduplicates(tmp_path: Path) -> None:
    app = MagicMock()
    hits = [{"chunk_id": "first"}, {"chunk_id": "second"}]
    original = app.search_archive_service.search.return_value
    original.items = [MagicMock(), MagicMock()]
    for obj, hit in zip(original.items, hits, strict=True):
        obj.model_dump.return_value = hit
    exp = de.Expansion(keyword_query="keyword", semantic_query="description")
    with (
        patch.object(de, "questions", return_value={"C08": "question"}),
        patch.object(de, "inventory", return_value=[]),
        patch.object(de, "inventory_digest", return_value="same"),
        patch.object(de, "payload", return_value="payload"),
        patch.object(
            de, "expand", side_effect=[de.Plan(expansions=[]), de.Plan(expansions=[exp, exp])]
        ),
        patch.object(de, "search", return_value=[hits[1], {"chunk_id": "third"}]) as search,
    ):
        trials = de.collect(app, tmp_path)
    assert [t[0] for t in trials] == ["C08-Q0", "C08-D", "C08-E"]
    assert trials[0][2] == trials[1][2] == hits
    assert [h["chunk_id"] for h in trials[2][2]] == ["second", "first", "third"]
    search.assert_called_once_with(app, exp)
    app.search_archive_service.search.assert_called_once()


def test_rrf_rejects_duplicate_and_inconsistent_candidates() -> None:
    hit = {"chunk_id": "one", "passage": "original"}
    with pytest.raises(ValueError, match="Duplicate"):
        fuse([[hit, hit]])
    with pytest.raises(ValueError, match="Inconsistent"):
        fuse([[hit], [dict(hit, passage="different")]])


def test_resume_replays_stable_ties_and_both_limits() -> None:
    from scripts.expansion_pointwise import Trial, verified_results

    pool = [
        {"chunk_id": str(i), "passage": "x" * n} for i, n in enumerate([3999] * 6 + [4000, 1, 1, 1])
    ]
    plans: list[Trial] = [("test", "question", pool)]
    scores = {str(i): 2 for i in range(10)}
    result: dict[str, object] = {"trial": "test", "scores": scores, "selected": list("01234578")}
    assert verified_results([{"trial": "test", "reserve": 12}, result], plans) == {"test": result}
    with pytest.raises(ValueError, match="duplicate"):
        verified_results([result, result], plans)
    with pytest.raises(ValueError, match="scores"):
        verified_results([dict(result, scores=scores | {"0": 4})], plans)
    with pytest.raises(ValueError, match="selection"):
        verified_results([dict(result, selected=list("01234567"))], plans)


def test_live_pilot_requires_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import expansion_pilot

    monkeypatch.setattr("sys.argv", ["expansion_pilot", "--collect-missing"])
    with pytest.raises(SystemExit) as error:
        expansion_pilot.main()
    assert error.value.code == 2
