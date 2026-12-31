"""Small synthetic checks for report selection, rescoring and target accounting."""

import json
from dataclasses import replace
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest

from investment_research.modules.documents.domain import DocumentCategory
from scripts import compare_pdf_reports as trial
from scripts import pdf_comparison_corpus as corpus
from scripts import pdf_hybrid_replay as ranks
from scripts import pdf_weighted_or as pg
from scripts.compare_pdf_chunking import candidates
from tests.unit.test_compare_pdf_chunking import question, report

ISSUER = trial.Issuer(uuid4(), "north platforms", "NORTH")
SECOND = trial.Issuer(uuid4(), "delta", "DEL")
CALL = trial.Report(
    uuid4(), "North Q3 2026 Earnings Call Transcript", DocumentCategory.TRANSCRIPT, (ISSUER,)
)
QUERY = "What did North mention in its Q3 2026 earnings call?"


def test_company_format_and_title_period_must_agree() -> None:
    reports = [
        replace(CALL, version=uuid4(), title="Q3 2026 earnings release"),
        replace(CALL, version=uuid4(), title="Q2 2026 earnings call"),
        replace(CALL, version=uuid4(), issuers=(SECOND,)),
        CALL,
    ]
    assert trial.resolve(QUERY, reports) == ("resolved", CALL.version)
    assert trial.resolve("What was stated in NORTH's Q3 2026 earnings call?", reports) == (
        "resolved",
        CALL.version,
    )
    assert trial.resolve(QUERY, reports[:-1]) == ("missing_report", None)
    assert trial.resolve(QUERY, [CALL, replace(CALL, version=uuid4())]) == (
        "ambiguous_report",
        None,
    )
    assert trial.resolve(QUERY, [replace(CALL, issuers=(ISSUER, SECOND))])[1] is None
    assert trial.resolve(QUERY, [replace(CALL, issuers=())])[1] is None
    assert (
        trial.resolve(
            QUERY, [CALL, replace(CALL, issuers=(trial.Issuer(uuid4(), "north", None),))]
        )[1]
        is None
    )


@pytest.mark.parametrize(
    "query",
    [
        "What did North say in its Q3 earnings call?",
        "What did North say about Q3 2026?",
        "What did North say in its Q3 2026 earnings call and release?",
        "What did North and Delta say in the Q3 2026 earnings call?",
        "What did Delta report in NORTH's Q3 2026 earnings call?",
        "What was stated in the Q3 2026 earnings call?",
        "What did North say in its Q3 2026 revenue forecast?",
    ],
)
def test_incomplete_or_ambiguous_request_skips_local_search(query: str) -> None:
    assert (
        trial.resolve(query, [CALL, replace(CALL, version=uuid4(), issuers=(SECOND,))])[1] is None
    )


def test_snapshot_scopes_metadata_with_the_same_active_block_snapshot() -> None:
    doc = report()
    version = doc.blocks[0].document_version_id
    versions = {version: doc.id}
    lines = [
        json.dumps([str(doc.id), doc.category, "application/pdf", b.model_dump(mode="json"), True])
        for b in doc.blocks
    ]

    def data(v: UUID) -> bytes:
        return "\n".join(
            [
                json.dumps([str(v), CALL.title, [[str(ISSUER.id), ISSUER.name, ISSUER.ticker]]]),
                *lines,
            ]
        ).encode()

    with patch.object(corpus, "_execute", return_value=data(version)) as execute:
        docs, reports = trial.read_snapshot(versions)
        assert docs == [doc] and reports[0].issuers == (ISSUER,)
        sql = execute.call_args.args[0]
        assert sql.count("BEGIN TRANSACTION") == 1 and sql.count("ROLLBACK;") == 1
        assert "dc.review_status='REVIEWED'" in sql and "c.workspace_id=dc.workspace_id" in sql
        assert (
            "dc.workspace_id=v.workspace_id" in sql and sql.count("d.current_version_id=v.id") >= 1
        )
        assert "document_companies" not in corpus.query(versions)
    with (
        patch.object(corpus, "_execute", return_value=data(uuid4())),
        pytest.raises(ValueError, match="metadata drift"),
    ):
        trial.read_snapshot(versions)


def test_weighted_or_recomputes_frequencies_on_only_the_resolved_version() -> None:
    doc = report()
    other = replace(
        doc, blocks=tuple(b.model_copy(update={"document_version_id": uuid4()}) for b in doc.blocks)
    )
    chunks = [*candidates(other, False), *candidates(doc, False)]
    q = question("500 MW")
    with (
        patch.object(pg, "prepare", return_value=(["SQL"], [])),
        patch.object(pg, "rankings", return_value=[([1, 0], 1.0)]) as run,
    ):
        result = trial.local_rankings(chunks, {q.key: doc.blocks[0].document_version_id}, [q])
        assert result == {q.key: [4, 3]}
        run.assert_called_once_with(chunks[3:], ["SQL"], ranks.DEPTH)
    with patch.object(pg, "_execute", side_effect=AssertionError):
        assert trial.local_rankings(chunks, {}, [q]) == {}


def test_lexical_budget_and_position_changes_do_not_use_answer_labels() -> None:
    global_ids = list(range(20))
    assert trial.supplement(global_ids, []) == global_ids
    assert trial.supplement(global_ids, list(range(20, 40))) == [
        *range(4),
        *range(20, 28),
        *range(4, 12),
    ]
    assert trial.supplement(global_ids, [1, 24, 7]) == [0, 1, 2, 3, 24, 7, 4, 5, 6, *range(8, 19)]
    chunks = list(candidates(report(), False))
    chunks = [chunks[0]] * 20 + [chunks[1]]
    q = question("500 MW")
    case = ranks.CaseRanks(
        key=q.key, bm25=[], postgres=global_ids, dense=global_ids, matches=[[]], numeric=[True]
    )
    layout = ranks.Layout(
        chunker="offline",
        cases=[case],
        sizes={i: ranks.Size(characters=1, units=1) for i in global_ids},
    )
    with patch.object(trial, "local_rankings", return_value={q.key: [20]}):
        result = trial.compare(layout, chunks, [q], {q.key: UUID(int=12)})
    assert result["pool"]["gained"] == ["1A01.1"] and not result["pool"]["lost"]
    assert result["cases"][q.key]["local"] == (1,)
    assert case.postgres == global_ids and case.dense == global_ids
    assert "500 MW" not in json.dumps(result)


def test_displaced_marker_is_counted_even_if_the_report_is_correct() -> None:
    chunks = list(candidates(report(), False))
    chunks = [chunks[0]] * 19 + [chunks[1], chunks[2]]
    q = question("500 MW")
    case = ranks.CaseRanks(
        key=q.key,
        bm25=[],
        postgres=list(range(20)),
        dense=[*range(19), 20],
        matches=[[19]],
        numeric=[True],
    )
    layout = ranks.Layout(
        chunker="offline",
        cases=[case],
        sizes={i: ranks.Size(characters=1, units=1) for i in range(21)},
    )
    with patch.object(trial, "local_rankings", return_value={q.key: [20]}):
        result = trial.compare(layout, chunks, [q], {q.key: UUID(int=12)})
    assert result["pool"]["lost"] == ["1A01.1"]
    assert result["cases"][q.key]["displaced"] == 1


def test_explicit_earnings_call_does_not_select_a_follow_up_or_break_real_ties() -> None:
    follow = replace(CALL, version=uuid4(), title="North-Q3-2026-Follow-Up-Call-Transcript")
    assert trial.resolve(QUERY, [follow, CALL]) == ("ambiguous_report", None)
    assert trial.resolve(QUERY, [follow, CALL], distinguish_calls=True) == (
        "resolved",
        CALL.version,
    )
    assert trial.resolve(QUERY, [follow], distinguish_calls=True) == ("missing_report", None)
    assert (
        trial.resolve(QUERY, [CALL, replace(CALL, version=uuid4())], distinguish_calls=True)[1]
        is None
    )
    assert (
        trial.resolve(
            QUERY.replace("earnings call", "call"), [follow, CALL], distinguish_calls=True
        )[1]
        is None
    )


def test_single_report_maps_local_ids_back_to_global_ranks_and_rejects_drift() -> None:
    from tests.unit.test_diagnose_pdf_losses import binding

    chunks = list(candidates(report(), False))
    q = question("500 MW")
    ids = [0, 1, 2, 3, 4, 10]
    case = ranks.CaseRanks(
        key=q.key, bm25=[], postgres=ids, dense=ids, matches=[[]], numeric=[True]
    )
    other = binding(chunks[0]).model_copy(update={"version": uuid4()})
    saved = [other] * 5 + [binding(chunks[0])]
    with patch.object(trial, "local_rankings", return_value={q.key: [1]}):
        result = trial.single_report(q, chunks, case, saved)
        assert result == dict(local=(1,), before=(None,), after=(6,))
        with pytest.raises(ValueError, match="anchor"):
            trial.single_report(q, chunks, case, [other] * 6)
        with pytest.raises(ValueError):
            trial.single_report(
                q,
                chunks,
                case,
                [other] * 5 + [binding(chunks[0]).model_copy(update={"digest": "0" * 64})],
            )


def test_report_supplement_verifies_unseen_chunks_without_changing_the_recording() -> None:
    from scripts.compare_pdf_answers import arm
    from scripts.compare_pdf_hybrid import verified_sizes

    chunks = []
    for _ in range(21):
        doc = report()
        doc = replace(doc, blocks=(doc.blocks[0].model_copy(update={"id": uuid4()}),))
        chunks.append(next(candidates(doc, False)))
    ids = list(range(20))
    q = question("500 MW")
    layout = ranks.Layout(
        chunker="offline",
        cases=[
            ranks.CaseRanks(
                key=q.key, bm25=[], postgres=ids, dense=ids, matches=[[]], numeric=[True]
            )
        ],
        sizes=dict(enumerate(verified_sizes(chunks[:20]))),
    )
    result = arm(
        layout, chunks, q.key, q.case.question, pointwise=True, lexical=trial.supplement(ids, [20])
    )
    assert len(result.pool) == 21
    assert any(p.document == chunks[20].source.document_id for p in result.pool)
    assert 20 not in layout.sizes and layout.cases[0].postgres == ids
