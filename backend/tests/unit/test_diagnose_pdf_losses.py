"""Small synthetic cases for the two-question A.13.6 diagnostic."""

from hashlib import sha256
from unittest.mock import patch

import pytest

from investment_research.modules.evidence.contracts import BoundCandidate
from scripts import diagnose_pdf_losses as loss
from scripts import pdf_weighted_or as pg
from scripts.compare_pdf_chunking import candidates
from scripts.pdf_hybrid_replay import CaseRanks
from scripts.pdf_product_probe import Hit
from tests.unit.test_compare_pdf_chunking import question, report


def binding(chunk: BoundCandidate) -> Hit:
    return Hit(
        document=chunk.source.document_id,
        version=chunk.source.document_version_id,
        run=chunk.members[0].block.processing_run_id,
        blocks=[m.block.id for m in chunk.members],
        page=chunk.source.page_number,
        digest=sha256(chunk.source.text.encode()).hexdigest(),
        separators="\n" * (len(chunk.members) - 1),
        grade=3,
    )


def test_diagnostic_expands_only_the_fixed_temporary_ranking() -> None:
    with patch.object(pg, "_execute", return_value=b'["capac"]'):
        statements, _ = pg.prepare([question("500 MW")], 20)
    chunks = list(candidates(report(), False))
    with patch.object(loss, "_execute", return_value=b"[[1,2.0],[0,1.0]]") as execute:
        assert loss.scores(chunks, statements) == [{1: 2.0, 0: 1.0}]
    sql = execute.call_args.args[0]
    assert "CREATE TEMP TABLE chunks" in sql and "LIMIT ALL" in sql
    assert sql.endswith("ROLLBACK;") and "LIMIT 20" in statements[0]
    with pytest.raises(ValueError, match="unexpected weighted"):
        loss.exhaustive_sql("SELECT id FROM data LIMIT 20")


@pytest.mark.parametrize("data", [b"", b"[[1,1],[1,1]]", b"[[2,1],[1,2]]", b"[[3,1]]"])
def test_invalid_or_unordered_scores_are_rejected(data: bytes) -> None:
    with patch.object(loss, "_execute", return_value=data), pytest.raises(ValueError):
        loss.scores(list(candidates(report(), False)), ["scoped_lexeme_matches LIMIT 20)"])


def test_same_passage_can_have_different_group_context() -> None:
    chunks = list(candidates(report(), False))
    pools = [binding(c) for c in chunks]
    first = loss.groups("Capacity?", chunks, pools)[0]
    other = loss.groups("Capacity?", chunks[:2], pools[:2])[0]
    assert first.position == other.position == 1 and first.payload_digest != other.payload_digest
    with pytest.raises(ValueError, match="binding drift"):
        loss.groups("Capacity?", chunks, pools[::-1])


def test_cutoff_changes_require_identical_source_and_text() -> None:
    a, b, c = [binding(chunk) for chunk in candidates(report(), False)]
    zero = a.model_copy(update={"grade": 0})
    changed = c.model_copy(update={"grade": 0, "digest": "0" * 64})
    assert loss.grade_changes([a, b, c], [b, zero, changed]) == {
        "identical": 2,
        "score_changed": 1,
        "lost_eligibility": 1,
        "gained_eligibility": 0,
    }
    with pytest.raises(ValueError, match="duplicate passage"):
        loss.grade_changes([a, a], [zero])


def test_lost_target_still_exists_and_has_no_reranker_grade() -> None:
    chunks = list(candidates(report(), True))
    q = question("500 MW")
    q.aliases["report"] = chunks[0].source.document_version_id
    saved = CaseRanks(
        key=q.key, bm25=[1, 0], postgres=[1], dense=[1], matches=[[0]], numeric=[True]
    )
    args = (q, chunks, saved, [binding(chunks[1])])
    block = chunks[0].members[1].block.id
    info, target, group = loss.inspect_target(*args, {1: 1.0}, [1, 0], block)
    assert target is chunks[0] and group is None
    assert info["members"] == 2 and info["bm25"] == 2
    assert info["grade"] is info["dense_top20"] is info["postgres"] is None
    with pytest.raises(ValueError, match="recording drift"):
        loss.inspect_target(*args, {0: 2, 1: 1}, [1, 0], block)
