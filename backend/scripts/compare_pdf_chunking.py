"""One paired offline PDF benchmark. Never publish candidates or invoke providers."""

import argparse
import json
import re
import sqlite3
import subprocess
from collections.abc import Iterator
from contextlib import closing
from fractions import Fraction
from math import ceil
from statistics import median
from time import perf_counter
from uuid import uuid4

from investment_research.infrastructure.search.openai import (
    OPENAI_EMBEDDING_INPUT_MICRO_USD_PER_MILLION_TOKENS,
)
from investment_research.modules.evidence.contracts import BoundCandidate, BoundMember
from investment_research.modules.processing.application import M1_PROCESSING_PROFILE
from investment_research.modules.processing.chunk_layout import Member, PackedChunk
from investment_research.modules.processing.preview_layout import PREVIEW_CHUNKER, plan_preview
from investment_research.modules.research.contracts import CanonicalCandidateSource
from investment_research.modules.research.member_citations import build_member_catalog
from investment_research.modules.search.contracts import (
    M1_CONTEXT_CHARACTER_LIMIT,
    M1_CONTEXT_CHUNK_LIMIT,
)
from investment_research.modules.search.fusion_contracts import RRF_RANK_CONSTANT
from scripts import pdf_weighted_or
from scripts.pdf_comparison_corpus import (
    EXCLUDED_POSITIONS,
    SCOPE,
    CorpusMismatchError,
    Document,
    Question,
    cohort,
    diagnose_archive,
    fingerprint,
    paired_cohort,
    read_archive,
)
from scripts.retrieval_benchmark import rank_summary
from scripts.score_portfolio_retrieval import Target, matches_target, normalized


def candidates(doc: Document, preview: bool) -> Iterator[BoundCandidate]:
    blocks = doc.blocks
    plans = (
        plan_preview(
            blocks, locator=blocks[0].source_locator_kind, document_type=doc.category
        ).chunks
        if preview
        else tuple(PackedChunk(b.text, (Member(b.id, 0, len(b.text)),)) for b in blocks)
    )
    if [m.block_id for p in plans for m in p.members] != [b.id for b in blocks]:
        raise ValueError("incomplete preview")
    by_id = {b.id: b for b in blocks}
    for plan in plans:
        members = tuple(
            BoundMember(i, m.start, by_id[m.block_id]) for i, m in enumerate(plan.members)
        )
        first = members[0].block
        source = CanonicalCandidateSource(
            retrieval_candidate_id=uuid4(),
            chunk_id=uuid4(),
            document_id=doc.id,
            document_version_id=first.document_version_id,
            structure_block_id=first.id,
            source_locator_kind=first.source_locator_kind,
            page_number=first.page_number,
            text=plan.text,
        )
        yield BoundCandidate(source, members)


def search(db: sqlite3.Connection, question: str, limit: int = 10) -> list[int]:
    # Only escaped word tokens, never user-supplied FTS operators.
    words = dict.fromkeys(re.findall(r"[^\W_]+", question.casefold()))
    if not words:
        return []
    query = " OR ".join(f'"{w}"' for w in words)
    return [
        row[0] - 1
        for row in db.execute(
            "SELECT rowid FROM passages WHERE passages MATCH ? ORDER BY rank,rowid LIMIT ?",
            (query, limit),
        )
    ]


def hit(q: Question, target: Target, chunk: BoundCandidate) -> bool:
    # Joining two unrelated members must not manufacture a new marker match.
    return any(
        q.aliases[p.source] == chunk.source.document_version_id
        and matches_target(p, chunk.source.page_number, normalized(m.block.text))
        for p in target.passages
        for m in chunk.members
    )


def replay(hits: list[BoundCandidate]) -> tuple[int, int, int]:
    direct = []
    remaining = M1_CONTEXT_CHARACTER_LIMIT
    for hit_chunk in hits[:M1_CONTEXT_CHUNK_LIMIT]:
        remaining -= len(hit_chunk.source.text)
        if remaining < 0:
            break
        direct.append(hit_chunk)
    catalog = build_member_catalog(SCOPE, uuid4(), uuid4(), tuple(direct))
    for unit in catalog.units:
        (ref,) = catalog.resolve((unit.id,))
        if ref.exact_text != unit.proposal.exact_text:
            raise ValueError("citation mismatch")
    return len(catalog.units), len(direct), len(catalog.candidates)


type Scores = dict[str, tuple[int | None, ...]]


def bm25(
    chunks: list[BoundCandidate], questions: list[Question], limit: int = 10
) -> Iterator[tuple[list[int], float]]:
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("CREATE VIRTUAL TABLE passages USING fts5(body)")
        db.executemany("INSERT INTO passages(body) VALUES (?)", ((c.source.text,) for c in chunks))
        db.commit()
        for q in questions:
            start = perf_counter()
            ids = search(db, q.case.question, limit)
            yield ids, (perf_counter() - start) * 1000


type Rows = list[tuple[list[int], float]]


def fuse(left: Rows, right: Rows) -> Rows:
    """Compare two lexical lanes at a fixed 20-slot input budget."""
    output = []
    for (a, ams), (b, bms) in zip(left, right, strict=True):
        start = perf_counter()
        scores: dict[int, Fraction] = {}
        for lane in (a, b):
            for rank, idx in enumerate(lane[:10], 1):
                scores[idx] = scores.get(idx, Fraction()) + Fraction(1, RRF_RANK_CONSTANT + rank)
        order = sorted(scores, key=lambda idx: (-scores[idx], idx))
        output.append((order, ams + bms + (perf_counter() - start) * 1000))
    return output


def evaluate(
    chunks: list[BoundCandidate],
    questions: list[Question],
    preview: bool,
    rows: Rows,
) -> tuple[Scores, dict[str, object]]:
    reductions = {}
    retained_rows = []
    inputs = sum(len(c.source.text.encode()) for c in chunks)
    ranks: Scores = {}
    elapsed = []
    numeric: list[tuple[int | None, ...]] = []
    units = reduced = 0
    reduced_cases = []
    for q, (ids, ms) in zip(questions, rows, strict=True):
        top = [chunks[i] for i in ids]
        elapsed.append(ms)
        count, direct, retained = replay(top)
        limited = retained < direct
        units += count
        reduced += limited
        if limited:
            reduced_cases.append(q.key)
        row = []
        for target in q.case.context_targets:
            rank = next((i for i, c in enumerate(top, 1) if hit(q, target, c)), None)
            row.append(rank)
            if any(re.search(r"\d", marker) for marker in target.markers):
                numeric.append((rank,))
        retained_rows.append(tuple(r if r and r <= retained else None for r in row))
        if limited or direct < min(M1_CONTEXT_CHUNK_LIMIT, len(top)):
            reductions[q.key] = {
                "context_chunks": direct,
                "catalog_chunks": retained,
                "units": count,
                "lost_to_unit_limit": [
                    i for i, r in enumerate(row, 1) if r and retained < r <= direct
                ],
                "lost_to_character_limit": [
                    i for i, r in enumerate(row, 1) if r and direct < r <= M1_CONTEXT_CHUNK_LIMIT
                ],
            }
        ranks[q.key] = tuple(row)
    return ranks, {
        "chunker": PREVIEW_CHUNKER if preview else M1_PROCESSING_PROFILE.chunker_version,
        "vectors": len(chunks),
        "embedding_bytes": inputs,
        "embedding_reservation_micro_usd": ceil(
            inputs * OPENAI_EMBEDDING_INPUT_MICRO_USD_PER_MILLION_TOKENS / 1_000_000
        ),
        "median_search_ms": round(median(elapsed), 3),
        "citation_units_replayed": units,
        "reduced_catalogs": reduced,
        "reduced_cases": reduced_cases,
        "context_limits": reductions,
        "retained_member_hits": rank_summary(retained_rows, M1_CONTEXT_CHUNK_LIMIT),
        "direct": [rank_summary(list(ranks.values()), k) for k in (5, 10)],
        "numeric_marker_targets": rank_summary(numeric, 10) if numeric else None,
    }


def changes_between(before: Scores, after: Scores) -> dict[str, list[str]]:
    changes: dict[str, list[str]] = {}
    for cutoff in (5, 10):
        lost: list[str] = []
        gained: list[str] = []
        for key, row in before.items():
            for i, (old, new) in enumerate(zip(row, after[key], strict=True), 1):
                was = old is not None and old <= cutoff
                now = new is not None and new <= cutoff
                if was != now:
                    (lost if was else gained).append(f"{key}.{i}")
        changes[f"lost_at_{cutoff}"] = lost
        changes[f"gained_at_{cutoff}"] = gained
    return changes


def paired_results(
    old: tuple[Scores, dict[str, object]], new: tuple[Scores, dict[str, object]]
) -> dict[str, object]:
    before, baseline = old
    after, preview = new
    changes = changes_between(before, after)
    losses = {}
    for key in sorted(set(changes["lost_at_5"] + changes["lost_at_10"])):
        case, index = key.rsplit(".", 1)
        pos = int(index) - 1
        losses[key] = {"baseline": before[case][pos], "preview": after[case][pos]}
    return {"baseline": baseline, "preview": preview, **changes, "loss_ranks": losses}


def compare(
    documents: list[Document],
    questions: list[Question],
    *,
    weighted_or: bool = False,
    rrf: bool = False,
) -> dict[str, object]:
    if rrf and not weighted_or:
        raise ValueError("fusion requires both lexical lanes")
    depth = 20 if rrf else 10
    statements, fallback = pdf_weighted_or.prepare(questions, depth) if weighted_or else ([], [])
    sqlite_results = []
    postgres_results = []
    fused = []
    for preview in (False, True):
        chunks = [c for d in documents for c in candidates(d, preview)]
        left = list(bm25(chunks, questions, depth))
        sqlite_results.append(evaluate(chunks, questions, preview, left))
        if weighted_or:
            right = pdf_weighted_or.rankings(chunks, statements, depth)
            postgres_results.append(evaluate(chunks, questions, preview, right))
            if rrf:
                fused.append(evaluate(chunks, questions, preview, fuse(left, right)))
    before, after = sqlite_results
    result: dict[str, object] = {}
    if weighted_or:
        old, new = postgres_results
        result["postgresql"] = {
            "policy": "postgres-weighted-or-v1",
            "weighted_questions": len(questions) - len(fallback),
            "websearch_fallback": fallback,
            **paired_results(old, new),
            "baseline_vs_bm25": changes_between(before[0], old[0]),
            "preview_vs_bm25": changes_between(after[0], new[0]),
        }
        if rrf:
            result["rrf"] = {
                "policy": "pdf-lexical-rrf-v1",
                "k": RRF_RANK_CONSTANT,
                "per_lane": 10,
                **paired_results(fused[0], fused[1]),
                "preview_vs_bm25": changes_between(after[0], fused[1][0]),
                "preview_vs_postgresql": changes_between(new[0], fused[1][0]),
            }
    return {
        "policy": "pdf-fts5-bm25-v1",
        "sqlite": sqlite3.sqlite_version,
        "corpus": fingerprint(documents),
        "versions": len(documents),
        "questions": len(questions),
        "single_lane_depth": depth,
        **paired_results(before, after),
        **result,
        "provider_cost_micro_usd": 0,
        "answer_numeric_accuracy": None,
        "unsupported_claims": None,
        "activation": "blocked",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--local-archive", action="store_true", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--paired-129",
        action="store_true",
        help="Recompute both arms on the fixed 129-version cohort",
    )
    mode.add_argument("--diagnose", action="store_true", help="Check eligibility metadata only")
    parser.add_argument(
        "--weighted-or",
        action="store_true",
        help="Also rank both layouts in temporary PostgreSQL tables",
    )
    parser.add_argument(
        "--rrf",
        action="store_true",
        help="Fuse two lexical top tens, probe single lanes to rank 20",
    )
    args = parser.parse_args()
    if args.rrf and not args.weighted_or:
        parser.error("--rrf requires --weighted-or")
    if args.weighted_or and not args.paired_129:
        parser.error("--weighted-or requires --paired-129")
    versions, questions = cohort()
    if args.diagnose:
        print(json.dumps(diagnose_archive(versions, questions), indent=2))
        return
    if args.paired_129:
        versions = paired_cohort(versions, questions)
    documents = read_archive(versions)
    report = compare(documents, questions, weighted_or=args.weighted_or, rrf=args.rrf)
    report["cohort"] = "paired-129-v1" if args.paired_129 else "frozen-131"
    report["excluded_positions"] = EXCLUDED_POSITIONS if args.paired_129 else ()
    report["targets"] = sum(len(q.case.context_targets) for q in questions)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    try:
        main()
    except CorpusMismatchError as mismatch:
        raise SystemExit(f"Archive mismatch ({mismatch}). No partial comparison.") from None
    except subprocess.CalledProcessError as failure:
        cause = "PostgreSQL query" if failure.returncode == 3 else "Docker or database access"
        raise SystemExit(f"{cause} failed. No comparison started.") from None
    except Exception as error:
        raise SystemExit(
            f"PDF comparison stopped ({type(error).__name__}). No automatic retry."
        ) from None
