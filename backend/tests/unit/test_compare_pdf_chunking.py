"""Synthetic retrieval replay only. No local archive required."""

import json
from uuid import UUID, uuid4

import pytest

from scripts.compare_pdf_chunking import candidates, compare, hit, replay
from scripts.pdf_comparison_corpus import SCOPE, Document, Question, decode, query
from scripts.score_portfolio_retrieval import Case, Target
from tests.unit.test_chunk_layout import item


def report() -> Document:
    blocks = tuple(
        item(i, page, text).block.model_copy(update={"workspace_id": SCOPE})
        for i, (page, text) in enumerate(
            [(1, "Revenue increased."), (1, "Capacity reached 500 MW."), (2, "Revenue was stable.")]
        )
    )
    return Document(uuid4(), "earnings_brief", blocks)


def question(*markers: str) -> Question:
    target = Target(id="capacity", source="report", pages=(1,), markers=markers)
    case = Case(
        id="A01", kind="answer", question="Capacity", expected="500 MW", context_targets=(target,)
    )
    return Question("1A01", case, {"report": UUID(int=12)})


def test_paired_search_replays_citations_without_exposing_source_text() -> None:
    doc = report()
    result = compare([doc], [question("500 MW")])
    for key, count in (("baseline", 3), ("preview", 2)):
        stats = result[key]
        assert isinstance(stats, dict)
        assert stats["vectors"] == count
        assert stats["citation_units_replayed"] >= 1
        assert "recall=1/1" in stats["numeric_marker_targets"]
        assert "MRR=1.0000" in stats["direct"][0]
    assert "Capacity" not in json.dumps(result)
    assert result["unsupported_claims"] is None and result["activation"] == "blocked"


def test_repacking_does_not_create_cross_member_or_wrong_page_credit() -> None:
    first, second = candidates(report(), True)
    q = question("Revenue", "500 MW")
    assert not hit(q, q.case.context_targets[0], first)
    q = question("Revenue")
    assert not hit(q, q.case.context_targets[0], second)
    assert replay([]) == (0, 0)


def test_joint_rank_changes_are_reported_by_case_and_target_number() -> None:
    result = compare([report()], [question("Revenue")])
    assert result["gained_at_5"] == ["1A01.1"]
    assert result["lost_at_10"] == []


def test_read_only_snapshot_requires_complete_scoped_single_block_output() -> None:
    doc = report()
    versions = {doc.blocks[0].document_version_id: doc.id}
    sql = query(versions)
    assert "READ ONLY" in sql and "ROLLBACK" in sql and str(SCOPE) in sql
    rows = [
        json.dumps(
            [str(doc.id), doc.category, "application/pdf", b.model_dump(mode="json"), True]
        ).encode()
        for b in doc.blocks
    ]
    assert decode(b"\n".join(rows), versions) == [doc]
    for invalid in [
        [],
        rows[1:],
        rows + rows,
        [rows[0].replace(str(SCOPE).encode(), str(uuid4()).encode())],
        [rows[0].replace(b"true]", b"false]")],
    ]:
        with pytest.raises(ValueError):
            decode(b"\n".join(invalid), versions)
