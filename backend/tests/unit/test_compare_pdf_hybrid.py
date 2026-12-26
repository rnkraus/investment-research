"""Offline-only checks for A.9.4 capture, persistence, and weighted replay."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from investment_research.modules.search.contracts import EmbeddingPurpose
from scripts import compare_pdf_dense as dense
from scripts import compare_pdf_hybrid as hybrid
from scripts import pdf_embedding_probe as probe
from scripts import pdf_hybrid_replay as replay
from scripts.compare_pdf_chunking import Rows, bm25, candidates, evaluate, fuse
from scripts.pdf_comparison_corpus import SCOPE
from tests.unit.test_compare_pdf_chunking import question, report


def layout() -> replay.Layout:
    case = replay.CaseRanks(
        key="1A01",
        numeric=[True],
        bm25=[2, 3, 1],
        postgres=[1, 3, 2],
        dense=list(range(20)),
        matches=[[1]],
    )
    return replay.Layout(
        chunker="sample",
        sizes={i: replay.Size(characters=100, units=1) for i in range(20)},
        cases=[case],
    )


def snapshot(data: replay.Layout) -> replay.Snapshot:
    return replay.Snapshot(
        schema_version="paired-129-hybrid-v1",
        corpus=dense.CORPUS,
        questions=dense.QUESTIONS,
        embedding=probe.PROFILE,
        sqlite="test",
        postgres="postgres-weighted-or-v1",
        fallback=[],
        cost_micro_usd=123,
        baseline=data,
        preview=data,
    )


def test_weighted_fusion_respects_depth_and_reproduces_lexical_control() -> None:
    case = layout().cases[0]
    assert replay.merge(case, (1, 1, 0), 10) == fuse([(case.bm25, 0)], [(case.postgres, 0)])[0][0]
    assert replay.merge(case, (1, 1, 1), 1) == [0, 1, 2]
    assert replay.merge(case, (2, 1, 0), 1) == [2, 1]
    assert replay.merge(case, (4, 2, 0), 1) == [2, 1]
    assert replay.merge(case, (0, 0, 1), 5) == list(range(5))
    for weights in [(0, 0, 0), (-1, 1, 1), (1001, 1, 1)]:
        with pytest.raises(ValueError):
            replay.merge(case, weights, 10)
    with pytest.raises(ValueError):
        replay.merge(case, (1, 1, 1), 21)


def test_context_costs_and_equal_budget() -> None:
    data = layout()
    data.sizes[0] = replay.Size(characters=100, units=256)
    ranks, metrics = replay.score(data, (0, 0, 1), 10)
    assert ranks["1A01"] == (2,)
    assert metrics["reduced_catalogs"] == 1 and "recall=0/1" in str(metrics["retained"])
    data.sizes[0] = replay.Size(characters=24000, units=1)
    result = replay.compare(data, (1, 2, 3), None)
    for name, depth in (("dense", 18), ("postgres+dense", 9), ("all", 6), ("custom", 6)):
        row = result[name]
        assert isinstance(row, dict) and row["depth_per_lane"] == depth
    row = result["dense"]
    assert isinstance(row, dict) and "recall=0/1" in row["retained"] and not row["reduced_catalogs"]


def test_private_snapshot_is_complete_and_cannot_be_overwritten(tmp_path: Path) -> None:
    path = tmp_path.resolve() / "rankings.json"
    frozen = snapshot(layout())
    replay.save(path, frozen)
    assert path.stat().st_mode & 0o077 == 0
    assert replay.load(path) == frozen
    with pytest.raises(FileExistsError):
        replay.save(path, frozen)
    with pytest.raises(dense.TrialStoppedError):
        hybrid.check_destination(path)
    path.write_text(path.read_text().replace('"cost_micro_usd":123', '"cost_micro_usd":124'))
    with pytest.raises(ValueError, match="damaged"):
        replay.load(path)
    with pytest.raises(dense.TrialStoppedError):
        hybrid.check_snapshot(frozen)


def test_invalid_or_incomplete_ranking_rejected() -> None:
    for bad in ([1, 1], [-1], list(range(21)), [21]):
        raw = layout().model_dump()
        raw["cases"][0]["bm25"] = bad
        with pytest.raises(ValueError):
            replay.Layout.model_validate(raw)
    raw = layout().model_dump()
    raw["cases"][0]["dense"] = [0]
    with pytest.raises(ValueError):
        replay.Layout.model_validate(raw)


def test_capture_matches_archived_scoring_without_storing_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(replay, "DEPTH", 3)
    chunks = list(candidates(report(), False))
    q = question("500 MW")
    rows = [([0, 1, 2], 0.0)]
    frozen = hybrid.layout_recording(
        "test", chunks, [q], hybrid.verified_sizes(chunks), rows, rows, rows
    )
    raw = frozen.model_dump_json()
    assert "Capacity" not in raw and "500 MW" not in raw and str(SCOPE) not in raw
    old, metrics = evaluate(chunks, [q], False, rows)
    ranks, summary = replay.score(frozen, (1, 1, 1), 3)
    assert ranks == old and summary["direct"] == metrics["direct"]
    assert summary["retained"] == metrics["retained_member_hits"]


def test_replay_never_starts_collection_or_reads_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path.resolve() / "rankings.json"
    monkeypatch.setattr(replay, "CACHE", path)
    monkeypatch.setattr("sys.argv", ["replay", "--weights", "1", "2", "3"])
    with (
        patch.object(hybrid, "collect") as capture,
        patch.object(hybrid, "read_archive") as archive,
        patch.object(dense, "channel") as channel,
        patch.object(hybrid, "check_snapshot"),
    ):
        with pytest.raises(dense.TrialStoppedError, match="no local"):
            hybrid.main()
        replay.save(path, snapshot(layout()))
        hybrid.main()
        result = json.loads(capsys.readouterr().out)
        assert result["custom_weights"] == [1, 2, 3] and result["replay_cost_micro_usd"] == 0
        capture.assert_not_called()
        archive.assert_not_called()
        channel.assert_not_called()


def test_hybrid_cost_gate_and_identity_are_separate(monkeypatch: pytest.MonkeyPatch) -> None:
    role = EmbeddingPurpose.QUERY
    assert probe.correlation_for(SCOPE, role) != probe.correlation_for(SCOPE, role, hybrid=True)
    assert probe.correlation_for(SCOPE, role, hybrid=True, pdf_only=True) not in {
        probe.correlation_for(SCOPE, role, hybrid=True),
        probe.correlation_for(SCOPE, role),
    }
    assert probe.HYBRID_CAP == 100000
    monkeypatch.delenv("CI", raising=False)
    doc = report()
    layouts = list(candidates(doc, False)), list(candidates(doc, True))
    with patch.object(dense, "channel") as channel:
        monkeypatch.setattr(probe, "HYBRID_CAP", 1)
        with pytest.raises(ValueError, match="live gate"):
            dense.compare_dense(layouts, [question("500 MW")], live=True, hybrid_rows=[])
        channel.assert_not_called()


@pytest.mark.parametrize("only_pdf", [False, True])
def test_mocked_hybrid_embeddings_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, only_pdf: bool
) -> None:
    from collections.abc import Iterator
    from contextlib import contextmanager
    from uuid import UUID

    from investment_research.modules.search.contracts import EmbeddingRequest, EmbeddingResult
    from tests.unit.test_compare_pdf_dense import response

    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(replay, "DEPTH", 3)
    calls = []

    @contextmanager
    def fake(
        service: str, allowance: int, hybrid: bool, pdf_only: bool, *, document_cache: bool = False
    ) -> Iterator[dense.Channel]:
        assert not document_cache
        assert pdf_only == only_pdf
        assert hybrid and 0 < allowance <= 100000

        def send(owner: UUID | None, request: EmbeddingRequest) -> EmbeddingResult:
            calls.append(service)
            return response(request)

        yield send

    chunks = list(candidates(report(), False))
    q = question("500 MW")
    semantic: list[Rows] = []
    with patch.object(dense, "channel", fake):
        usage = dense.compare_dense(
            (chunks, chunks), [q], live=True, hybrid_rows=semantic, pdf_only=only_pdf
        )
    assert usage["cap_micro_usd"] == 100000 and calls == ["api", "worker"]
    assert len(semantic) == 2 and semantic[0][0][0] == semantic[1][0][0] == [1, 0, 2]
    bm = list(bm25(chunks, [q], 3))
    pg = [([0, 1], 1.0)]
    layout_data = hybrid.layout_recording(
        "test", chunks, [q], hybrid.verified_sizes(chunks), bm, pg, semantic[0]
    )
    path = tmp_path.resolve() / "rankings.json"
    replay.save(path, snapshot(layout_data))
    data = replay.load(path)
    ranks, _ = replay.score(data.preview, (1, 1, 1), 3)
    assert ranks == {"1A01": (1,)}


@pytest.mark.parametrize(
    "extra", [["--fixed-budget"], ["--weights", "1", "1", "1"], ["--depth", "1"]]
)
def test_pdf_only_rejects_strategy_changes_before_any_collection(extra: list[str]) -> None:
    with (
        patch("sys.argv", ["compare", "--collect-pdf-only-approved-100000", *extra]),
        patch.object(hybrid, "collect") as collect,
        pytest.raises(SystemExit) as exc,
    ):
        hybrid.main()
    assert exc.value.code == 2
    collect.assert_not_called()
