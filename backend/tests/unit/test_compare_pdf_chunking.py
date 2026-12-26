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
    assert replay([]) == (0, 0, 0)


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


def test_diagnostics_distinguish_missing_and_replaced_without_returning_text() -> None:
    from scripts.pdf_comparison_corpus import diagnose

    doc = report()
    version = doc.blocks[0].document_version_id
    versions = {version: doc.id, UUID(int=15): uuid4(), UUID(int=16): uuid4()}
    raw = (
        f"{version}|version_replaced\n"
        f"{UUID(int=15)}|document_unavailable\n"
        f"{UUID(int=16)}|eligible\n"
    ).encode()
    report_data = diagnose(raw, versions, [question("Revenue")])
    assert report_data["eligible"] == 1
    assert report_data["affected_questions"] == ["1A01"]
    assert report_data["missing"] == [
        {"position": 1, "reason": "version_replaced"},
        {"position": 2, "reason": "document_unavailable"},
    ]
    assert str(version) not in json.dumps(report_data)
    for invalid in [
        raw + raw,
        b"",
        raw.replace(b"eligible", b"unexpected"),
        raw.replace(str(version).encode(), str(uuid4()).encode()),
    ]:
        with pytest.raises(ValueError):
            diagnose(invalid, versions, [])


def test_metadata_query_preserves_missing_rows_and_checks_workspace() -> None:
    import sqlite3
    from contextlib import closing

    from scripts.pdf_comparison_corpus import diagnostic_query

    version, doc = uuid4(), uuid4()
    sql = diagnostic_query({version: doc})
    assert "READ ONLY" in sql and "ROLLBACK" in sql and ".text" not in sql
    # Exercise the SELECT without PostgreSQL transaction syntax and UUID casts.
    select = sql[sql.index("WITH wanted") : sql.index("ROLLBACK")].replace("::uuid", "")
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE documents(id,workspace_id,current_version_id,lifecycle_state);
            CREATE TABLE document_versions(id,workspace_id,document_id,content_sha256);
            CREATE TABLE original_artifacts(id,workspace_id,document_version_id,checksum_sha256);
            CREATE TABLE chunk_sets(id,workspace_id,document_version_id,is_active,
                lexical_config_version,processing_run_id,chunker_version,chunking_config_version);
            CREATE TABLE processing_runs(id,workspace_id,document_version_id,state,
                chunker_version,chunking_config_version,lexical_config_version);
            CREATE TABLE structure_blocks(workspace_id,document_version_id,processing_run_id);
        """)
        db.execute(
            "INSERT INTO documents VALUES (?,?,?,'ACTIVE')", (str(doc), str(uuid4()), str(version))
        )
        assert db.execute(select).fetchall() == [(str(version), "document_unavailable")]
        db.execute(
            "UPDATE documents SET workspace_id=?,current_version_id=?", (str(SCOPE), str(uuid4()))
        )
        assert db.execute(select).fetchall() == [(str(version), "version_replaced")]
        db.execute("UPDATE documents SET current_version_id=?", (str(version),))
        assert db.execute(select).fetchall() == [(str(version), "version_unavailable")]


def test_paired_cohort_pins_identity_and_preserves_every_alternative(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib

    from scripts import pdf_comparison_corpus as corpus

    versions = {UUID(int=i): uuid4() for i in range(131, 0, -1)}
    identities = "".join(f"{v}:{versions[v]}\n" for v in sorted(versions))
    monkeypatch.setattr(corpus, "_FROZEN_PAIRS", hashlib.sha256(identities.encode()).hexdigest())
    q = question("500 MW")
    paired = corpus.paired_cohort(versions, [q])
    assert len(paired) == 129 and len(versions) == 131
    assert versions.keys() - paired.keys() == {UUID(int=58), UUID(int=100)}
    with pytest.raises(corpus.CorpusMismatchError, match="identities"):
        corpus.paired_cohort(versions | {UUID(int=58): uuid4()}, [q])
    with pytest.raises(corpus.CorpusMismatchError, match="identities"):
        corpus.paired_cohort(paired, [q])
    target = q.case.context_targets[0]
    alternative = target.model_copy(update={"source": "alternative"})
    changed = target.model_copy(update={"alternatives": (alternative,)})
    case = q.case.model_copy(update={"context_targets": (changed,)})
    for i in (58, 100):
        with pytest.raises(corpus.CorpusMismatchError, match="alternative"):
            corpus.paired_cohort(
                versions, [Question(q.key, case, q.aliases | {"alternative": UUID(int=i)})]
            )


def test_fusion_rewards_agreement_and_breaks_exact_ties_by_ordinal() -> None:
    from scripts.compare_pdf_chunking import fuse

    left = [([8, 2, 1], 0.1)]
    right = [([7, 1, 2], 0.4)]
    order, elapsed = fuse(left, right)[0]
    assert order == [1, 2, 7, 8] and elapsed >= 0.5
    assert fuse(right, left)[0][0] == order
    assert fuse([([], 0)], [([*range(20)], 0)])[0][0] == list(range(10))
    with pytest.raises(ValueError):
        fuse(left, [])


def test_rrf_reuses_rankings_and_identifies_losses_beyond_the_cutoff() -> None:
    from unittest.mock import patch

    from scripts import pdf_weighted_or as pg
    from scripts.compare_pdf_chunking import paired_results

    with patch.object(
        pg, "_execute", side_effect=[b'["capac"]', b"[0,[1],2]", b"[0,[1],3]"]
    ) as calls:
        results = compare([report()], [question("500 MW")], weighted_or=True, rrf=True)
    assert calls.call_count == 3
    assert "LIMIT 20" in calls.call_args_list[1].args[0]
    rrf = results["rrf"]
    assert isinstance(rrf, dict) and rrf["k"] == 60 and rrf["per_lane"] == 10
    assert rrf["preview_vs_postgresql"]["gained_at_10"] == ["1A01.1"]
    assert "500 MW" not in json.dumps(results)
    paired = paired_results(({"x": (1, 7)}, {}), ({"x": (15, None)}, {}))
    assert paired["loss_ranks"] == {
        "x.1": {"baseline": 1, "preview": 15},
        "x.2": {"baseline": 7, "preview": None},
    }


def test_member_loss_is_attributed_to_the_catalog_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    from investment_research.modules.research import member_citations
    from scripts.compare_pdf_chunking import evaluate

    monkeypatch.setattr(member_citations, "M1_5_CITABLE_UNIT_LIMIT", 1)
    chunks = list(candidates(report(), False))
    ranks, metrics = evaluate(chunks, [question("500 MW")], False, [([0, 1], 1)])
    assert ranks["1A01"] == (2,)
    assert metrics["context_limits"] == {
        "1A01": {
            "context_chunks": 2,
            "catalog_chunks": 1,
            "units": 1,
            "lost_to_unit_limit": [1],
            "lost_to_character_limit": [],
        }
    }
    assert "recall=0/1" in str(metrics["retained_member_hits"])
