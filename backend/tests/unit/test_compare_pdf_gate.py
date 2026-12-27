"""Synthetic gate 5 controls. Never contact providers or PostgreSQL."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import UUID

import pytest

from investment_research.modules.search.contracts import EmbeddingRequest, EmbeddingResult
from scripts import compare_pdf_dense as dense
from scripts import compare_pdf_gate as gate
from scripts import pdf_embedding_probe as probe
from scripts import pdf_hybrid_replay as ranks
from scripts import pdf_parser_audit as review
from scripts import pdf_weighted_or as lexical
from tests.unit.test_compare_pdf_chunking import question
from tests.unit.test_compare_pdf_dense import response
from tests.unit.test_pdf_parser_audit import record

DIGESTS = "b" * 64, "c" * 64


def test_interval_matches_the_known_trial_and_rejects_impossible_pairs() -> None:
    assert gate.interval(8, 11, 176) == (-6.6, 3.23)
    low, high = gate.interval(5, 5, 400)
    assert low == -high
    with pytest.raises(ValueError, match="pairs"):
        gate.interval(-1, 0, 10)


def test_controls_bind_sources_by_markers_and_skip_known_questions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = record("Capacity 500 MW", "Capacity 500 MW", [])
    text = next(b for b in doc.archived if b.page_number)
    case = question(text.text).case.model_dump(mode="json")
    case["context_targets"][0]["pages"] = [text.page_number]
    lost = json.loads(json.dumps(case)) | {"id": "A02", "question": "Unmapped"}
    lost["context_targets"][0] |= {"source": "missing", "markers": ["absent words"]}
    catalog = {"version": 1, "sources": {"report": "r", "missing": "m"}, "cases": [case, lost]}
    for number in range(1, 6):
        (tmp_path / f"rag-ultimate-v{number}.json").write_text(json.dumps(catalog))
    monkeypatch.setattr(gate, "CATALOGS", tmp_path.resolve())
    result = gate.controls([doc], set())
    assert [q.key for q in result] == [f"{n}R01" for n in range(1, 6)]
    assert result[0].aliases == {"report": doc.archived[0].document_version_id}
    assert gate.controls([doc], {case["question"]}) == []


def test_mocked_run_is_paired_replayable_and_gated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = record("Capacity 500 MW", "Capacity 500MW", [])
    version = doc.archived[0].document_version_id
    owner = doc.archived[0].processing_run_id
    native = {version: doc.outputs["pdfium"]}
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(ranks, "DEPTH", 1)
    monkeypatch.setattr(gate, "OUTPUT", tmp_path.resolve() / "gate.json")
    monkeypatch.setattr(gate, "check_destination", Mock())
    monkeypatch.setattr(gate, "publish", lambda path, data: path.write_bytes(data))
    monkeypatch.setattr(review, "parser_versions", lambda: {owner: doc.parser})
    monkeypatch.setattr(lexical, "prepare", lambda qs, n: ([], []))
    monkeypatch.setattr(lexical, "rankings", lambda arm, sql, n: [([0], 1.0)])
    calls = []

    @contextmanager
    def fake(
        service: str, allowance: int, *args: bool, **kwargs: object
    ) -> Iterator[dense.Channel]:
        assert kwargs["parser_trial"] == "b22r" and not any(args)

        def send(key: UUID | None, req: EmbeddingRequest) -> EmbeddingResult:
            calls.append(service)
            return response(req)

        yield send

    questions = [question("500 MW")]
    with patch.object(dense, "channel", fake):
        plan = gate.compare([doc], questions, native, DIGESTS, live=False)
        assert not calls and plan["questions"] == 1
        result = gate.compare([doc], questions, native, DIGESTS, live=True)
        with monkeypatch.context() as blocked:
            blocked.setattr(probe, "CAP", 1)
            with pytest.raises(ValueError, match="live gate"):
                gate.compare([doc], questions, native, DIGESTS, live=True)
    assert calls == ["api", "worker"]
    assert result["primary_strict"]["reference"]["complete"] == [1, 0]
    assert result["primary_strict"]["combined"]["above_margin"] is False
    assert result["gate_passed"] is False
    assert result["secondary_loose"]["reference"]["complete"] == [1, 1]
    assert result == gate.replay(DIGESTS[0])
    assert "Capacity" not in gate.OUTPUT.read_text()
    with pytest.raises(ValueError, match="different"):
        gate.replay("a" * 64)
