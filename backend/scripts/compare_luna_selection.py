"""Offline proxy comparison using recorded Sol citations, never new model requests."""

import json
from collections import Counter
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from investment_research.modules.research.luna_reranking import _fit_reranking_input
from scripts.luna_pilot import INPUT, ROOT
from scripts.simulate_luna_context import labels

type Row = dict[str, Any]


def recording(mode: str) -> dict[str, Row]:
    with (INPUT / f"{mode}.jsonl").open() as stream:
        metadata, *rows, end = map(json.loads, stream)
    if not end["completed"] or len(rows) != 50 or metadata["plan"]["generates_answers"]:
        raise ValueError("incomplete retrieval")
    return {r["id"]: r for r in rows}


def passages(row: Row) -> dict[str, Row]:
    return {c["passage"]["chunk_id"]: c for c in row["selection"]["candidate_passages"]}


def hybrid(pool: dict[str, Row]) -> dict[str, int]:
    return {k: x["ranks"]["rrf"] for k, x in pool.items() if "rrf" in x["ranks"]}


def main() -> None:
    grades = labels()
    standard, luna = recording("weighted"), recording("luna")
    stats: dict[str, Counter[str]] = {}
    checks: Counter[str] = Counter()
    agreement: Counter[int] = Counter()
    with (ROOT / "baseline-20261214/results.jsonl").open() as stream:
        baseline = list(map(json.loads, stream))
    if len({r["id"] for r in baseline}) != 50:
        raise ValueError("incomplete baseline")
    for record in baseline:
        key = record["id"]
        ref, trial = standard[key], luna[key]
        question = record["request"]["question"]
        if not question == ref["selection"]["question"] == trial["selection"]["question"]:
            raise ValueError("mismatched question")
        pool = passages(ref)
        ranks = hybrid(pool)
        if ranks != hybrid(passages(trial)):
            checks["changed ranking"] += 1
            continue
        if any(g["failed_attempts"] for g in trial["usage"]["groups"]):
            checks["failed provider"] += 1
            continue
        checks["matched"] += 1
        protected = {k for k, x in pool.items() if "before_preflight" in x["ranks"]}
        ids = protected.copy()
        for k in sorted(ranks, key=lambda k: ranks[k])[:20]:
            if len(ids) < 24:
                ids.add(k)
        ordered = sorted(ids, key=lambda k: ranks.get(k, 41))
        candidates: Any = tuple(
            SimpleNamespace(chunk_id=UUID(k), text=pool[k]["passage"]["text"]) for k in ordered
        )
        fitted = _fit_reranking_input(
            question, candidates, protected_chunk_ids=frozenset(UUID(k) for k in protected)
        )
        if fitted is None:
            raise ValueError("empty pool")
        small = {str(x.chunk_id) for x in fitted[0]}
        actual = {
            x["passage"]["chunk_id"]
            for x in passages(trial).values()
            if "before_preflight" in x["ranks"]
        }
        if not actual <= small:
            raise ValueError("pool reconstruction mismatch")
        if record["status"] != "answer.completed":
            continue
        sources = next(e["sources"] for e in record["events"] if e["event"] == "research.context")
        cited = set()
        for e in record["events"]:
            if e["event"] == "answer.citation":
                rank = e["retrieval_rank"]
                if not 1 <= rank <= len(sources):
                    raise ValueError("invalid citation")
                source = sources[rank - 1]
                k = source["chunk_id"]
                if k in pool and pool[k]["passage"]["text"] != source["text"]:
                    raise ValueError("changed passage")
                cited.add(k)
        if not cited:
            raise ValueError("missing citations")
        checks["answers"] += 1
        checks["cited"] += len(cited)
        agreement.update(grades.get((key, k), -1) for k in cited)
        variants = {"small available": small, "all available": set(pool), "A": actual}
        for name, scope in [("C", small), ("D", set(pool))]:
            for threshold in (0, 1, 2):
                kept: set[str] = set()
                remaining = 24000
                for k in sorted(scope, key=lambda k: (-grades[key, k], ranks.get(k, 41), k)):
                    size = len(pool[k]["passage"]["text"])
                    if size <= remaining and grades[key, k] >= threshold:
                        kept.add(k)
                        remaining -= size
                    if len(kept) == 8:
                        break
                variants[f"{name}-{threshold}"] = kept
        for label, chosen in variants.items():
            hits = cited & chosen
            stats.setdefault(label, Counter()).update(
                hits=len(hits), any=int(bool(hits)), all=int(hits == cited), chunks=len(chosen)
            )
    print(checks, agreement)
    for name, val in stats.items():
        print(name, val)


if __name__ == "__main__":
    main()
