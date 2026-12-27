"""Synthetic B.2.2o controls. Never contact providers or PostgreSQL."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import UUID

import pytest

from investment_research.modules.search.contracts import EmbeddingRequest, EmbeddingResult
from scripts import compare_pdf_dense as dense
from scripts import compare_pdf_layout_v3 as trial
from scripts import pdf_embedding_probe as probe
from scripts import pdf_hybrid_replay as ranks
from scripts import pdf_parser_audit as review
from scripts import pdf_weighted_or as lexical
from tests.unit.test_compare_pdf_chunking import question
from tests.unit.test_compare_pdf_dense import response
from tests.unit.test_pdf_parser_audit import record


def test_same_page_merge_preserves_offsets_and_strict_citation_scope() -> None:
    doc = record("Net\n\nloss", "Net\n\nloss", [])
    doc.outputs["layout"] = doc.outputs["pdfium"]
    a, b, c = trial.build([doc])
    assert len(a) == 2
    for arm in (b, c):
        assert len(arm) == 1
        block = arm[0].members[0].block
        assert (block.text, block.page_number, block.start_character, block.end_character) == (
            "Net\n\nloss",
            1,
            0,
            9,
        )


@pytest.mark.parametrize(
    ("a", "b"),
    [("12.5%", "125%"), ("-500", "500"), ("50", "500"), ("5%", "5"), ("$1,250", "$1250")],
)
def test_numeric_diagnostic_preserves_numeric_boundaries(a: str, b: str) -> None:
    assert trial.numeric_key(a) not in trial.numeric_key(b)
    assert trial.numeric_key(b) not in trial.numeric_key(a)
    assert trial.numeric_key("Net loss \u2212 500") == trial.numeric_key("Netloss -500")


def test_mocked_trial_reuses_inputs_preserves_separate_scores_and_replays(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = record("Capacity 500 MW", "Capacity -500 MW", [])
    doc.outputs["layout"] = doc.outputs["pdfium"]
    owner = doc.archived[0].processing_run_id
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(ranks, "DEPTH", 1)
    monkeypatch.setattr(trial, "OUTPUT", tmp_path / "test.json")
    monkeypatch.setattr(trial, "check_destination", Mock())
    monkeypatch.setattr(
        dense,
        "diagnose",
        lambda **kw: {
            "accounting": {
                "succeeded": 423,
                "failed": 1,
                "pending": 0,
                "recorded_micro_usd": 33746,
            }
        },
    )
    monkeypatch.setattr(trial, "publish", lambda p, data: p.write_bytes(data))
    monkeypatch.setattr(review, "parser_versions", lambda: {owner: doc.parser})
    monkeypatch.setattr(lexical, "prepare", lambda qs, n: ([], []))
    monkeypatch.setattr(lexical, "rankings", lambda arm, sql, n: [([0], 1.0)])
    calls = []

    @contextmanager
    def fake(
        service: str, allowance: int, *args: bool, **kwargs: object
    ) -> Iterator[dense.Channel]:
        assert kwargs["parser_trial"] == "b22o2" and not any(args)

        def send(key: UUID | None, req: EmbeddingRequest) -> EmbeddingResult:
            assert key == (None if service == "api" else owner)
            calls.append((service, len(req.inputs)))
            return response(req)

        yield send

    q = question("Capacity 500 MW")
    digest = "b" * 64
    with patch.object(dense, "channel", fake):
        plan = trial.compare([doc], [q], digest, live=False)
        assert not calls and plan["unique_inputs"] == 3
        result = trial.compare([doc], [q], digest, live=True)
    assert calls == [("api", 1), ("worker", 2)]
    assert result == trial.replay(digest)
    assert "Capacity" not in trial.OUTPUT.read_text()
    assert "recall=0/1" in result["strict"]["pdfium-3000"][trial.HYBRID]["retained"]
    assert "recall=1/1" in result["loose"]["pdfium-3000"][trial.HYBRID]["retained"]
    assert "recall=0/1" in result["numeric_guard"]["pdfium-3000"][trial.HYBRID]["retained"]
    with pytest.raises(ValueError, match="wrong recording"):
        trial.replay("a" * 64)
    trial.OUTPUT.write_bytes(trial.OUTPUT.read_bytes().replace(b"b" * 64, b"a" * 64))
    with pytest.raises(ValueError, match="damaged"):
        trial.replay(digest)


def test_three_arm_gate_rejects_over_budget_before_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = record("Cost", "Cost", [])
    doc.outputs["layout"] = doc.outputs["pdfium"]
    monkeypatch.setattr(probe, "RESTART_CAP", 1)
    assert probe.ceiling(True, "b22f") == 170000
    assert probe.ceiling(True, "b22l") == 170000
    with patch.object(lexical, "prepare") as pg, pytest.raises(ValueError, match="live gate"):
        trial.compare([doc], [question("Cost")], "b" * 64, live=True)
    pg.assert_not_called()


def test_layout_trial_refuses_cross_page_and_wrong_document_matches() -> None:
    from tests.unit.test_compare_pdf_parsers import parsed

    doc = record("First", "First", [])
    for engine in ("pypdf", "pdfium", "layout"):
        doc.outputs[engine] = parsed("First", "500 MW")
    for arm in trial.build([doc]):
        assert [c.source.page_number for c in arm] == [1, 2]
        q = question("500 MW")
        case = ranks.CaseRanks(
            key=q.key, numeric=[True], bm25=[], postgres=[0, 1], dense=[0, 1], matches=[[]]
        )
        with patch.object(ranks, "DEPTH", 2):
            layout = ranks.Layout(
                chunker="sample",
                cases=[case],
                sizes={i: ranks.Size(characters=6, units=1) for i in range(2)},
            )
            for transform in (trial.compact, trial.numeric_key):
                assert trial.diagnostic(layout, [q], arm, transform).cases[0].matches == [[]]
                other = question("First")
                other.aliases["report"] = UUID(int=99)
                assert trial.diagnostic(layout, [other], arm, transform).cases[0].matches == [[]]


def test_b22o_accounting_is_separate_and_requires_three_layouts() -> None:
    from investment_research.modules.search.contracts import EmbeddingPurpose
    from scripts.pdf_comparison_corpus import SCOPE

    assert (
        len(
            {
                probe.correlation_for(SCOPE, purpose, parser_trial=name)
                for purpose in (EmbeddingPurpose.QUERY, EmbeddingPurpose.DOCUMENT)
                for name in ("b22f", "b22l", "b22o", "b22o2")
            }
        )
        == 8
    )
    with pytest.raises(ValueError, match="arm count"):
        dense.compare_dense(
            ([], []), [], live=False, parser_trial="b22o", parser_owners={}, hybrid_rows=[]
        )


def test_restart_transient_allowance_is_shared_by_api_and_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(dense, "sleep", Mock())
    doc = record("Revenue", "Revenue", [])
    doc.outputs["layout"] = doc.outputs["pdfium"]
    owner = doc.archived[0]
    calls = []
    allowances = []

    @contextmanager
    def flaky(
        service: str, allowance: int, *args: bool, **kwargs: object
    ) -> Iterator[dense.Channel]:
        allowances.append(allowance)

        def send(key: UUID | None, req: EmbeddingRequest) -> EmbeddingResult:
            calls.append(service)
            if calls == ["api", "api"]:
                return response(req)
            raise dense.TransientBatchError("transient")

        yield send

    with patch.object(dense, "channel", flaky), pytest.raises(dense.TransientBatchError):
        dense.compare_dense(
            trial.build([doc]),
            [question("Revenue")],
            live=True,
            parser_trial="b22o2",
            parser_owners={owner.document_version_id: owner.processing_run_id},
            hybrid_rows=[],
        )
    assert calls == ["api", "api", "worker", "worker"]
    assert sum(allowances) <= probe.RESTART_CAP
