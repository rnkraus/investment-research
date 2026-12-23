"""One paired offline PDF benchmark. Never publish candidates or invoke providers."""

import argparse
import json
import re
import sqlite3
import subprocess
from collections.abc import Iterator
from contextlib import closing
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
from scripts.pdf_comparison_corpus import (
    SCOPE,
    CorpusMismatchError,
    Document,
    Question,
    cohort,
    fingerprint,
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


def search(db: sqlite3.Connection, question: str) -> list[int]:
    # Only escaped word tokens, never user-supplied FTS operators.
    words = dict.fromkeys(re.findall(r"[^\W_]+", question.casefold()))
    if not words:
        return []
    query = " OR ".join(f'"{w}"' for w in words)
    return [
        row[0] - 1
        for row in db.execute(
            "SELECT rowid FROM passages WHERE passages MATCH ? ORDER BY rank,rowid LIMIT 10",
            (query,),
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


def replay(hits: list[BoundCandidate]) -> tuple[int, int]:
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
    return len(catalog.units), int(catalog.reduced_coverage)


type Scores = dict[str, tuple[int | None, ...]]


def evaluate(
    documents: list[Document], questions: list[Question], preview: bool
) -> tuple[Scores, dict[str, object]]:
    chunks = [c for d in documents for c in candidates(d, preview)]
    inputs = sum(len(c.source.text.encode()) for c in chunks)
    ranks: Scores = {}
    elapsed = []
    numeric: list[tuple[int | None, ...]] = []
    units = reduced = 0
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("CREATE VIRTUAL TABLE passages USING fts5(body)")
        db.executemany("INSERT INTO passages(body) VALUES (?)", ((c.source.text,) for c in chunks))
        db.commit()
        for q in questions:
            start = perf_counter()
            top = [chunks[i] for i in search(db, q.case.question)]
            elapsed.append((perf_counter() - start) * 1000)
            count, limited = replay(top)
            units += count
            reduced += limited
            row = []
            for target in q.case.context_targets:
                rank = next((i for i, c in enumerate(top, 1) if hit(q, target, c)), None)
                row.append(rank)
                if any(re.search(r"\d", marker) for marker in target.markers):
                    numeric.append((rank,))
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
        "direct": [rank_summary(list(ranks.values()), k) for k in (5, 10)],
        "numeric_marker_targets": rank_summary(numeric, 10) if numeric else None,
    }


def compare(documents: list[Document], questions: list[Question]) -> dict[str, object]:
    before, baseline = evaluate(documents, questions, False)
    after, candidate = evaluate(documents, questions, True)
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
    return {
        "policy": "pdf-fts5-bm25-v1",
        "sqlite": sqlite3.sqlite_version,
        "corpus": fingerprint(documents),
        "versions": len(documents),
        "questions": len(questions),
        "baseline": baseline,
        "preview": candidate,
        **changes,
        "provider_cost_micro_usd": 0,
        "answer_numeric_accuracy": None,
        "unsupported_claims": None,
        "activation": "blocked",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--local-archive", action="store_true", required=True)
    parser.parse_args()
    versions, questions = cohort()
    documents = read_archive(versions)
    print(json.dumps(compare(documents, questions), indent=2))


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
