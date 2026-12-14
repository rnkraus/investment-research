"""Replay the seven exploratory archive searches. Source matches are not relevance labels."""

import argparse
import csv
import json
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[2]
TARGETS = {
    "C08": ("Micron-FY2026-Q4-",),
    "C15": ("META-Q3-2026-Earnings-Call-",),
    "C17": ("NVDA-3Q27-Earnings-Transcript",),
    "C20": ("Dell-FY2027-Q2-Earnings-Call-",),
    "C25": ("asml_transcript_q3_2026", "ASML-2026-Q3-"),
    "C29": ("SpaceX-Third-Quarter-2026-", "SpaceX-Reports-Third-Quarter-2026-"),
    "C44": ("asml_transcript_q3_2026", "ASML-2026-Q3-"),
}


def fuse(lists: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    scores: dict[str, float] = defaultdict(float)
    pool: dict[str, dict[str, Any]] = {}
    for hits in lists:
        seen = set()
        for rank, hit in enumerate(hits, 1):
            key = hit["chunk_id"]
            if key in seen:
                raise ValueError("Duplicate chunk in a single list")
            seen.add(key)
            if pool.setdefault(key, hit) != hit:
                raise ValueError("Inconsistent chunk across search lists")
            scores[key] += 1 / (60 + rank)
    return [pool[k] for k in sorted(pool, key=lambda k: (-scores[k], k))]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--collect-missing",
        action="store_true",
        help="Run missing local hybrid searches. Embedding and vector charges may apply.",
    )
    parser.add_argument("--confirm-public-synthetic", action="store_true")
    args = parser.parse_args()
    if args.collect_missing and not args.confirm_public_synthetic:
        parser.error("Live searches require a reviewed public or synthetic archive")
    folder = ROOT / "outputs/expansion-pilot"
    with (ROOT / "eval/query-expansion-pilot.csv").open() as stream:
        cases = list(csv.DictReader(stream))
    if [case["id"] for case in cases] != list(TARGETS):
        raise ValueError("Unexpected pilot cases")
    if args.collect_missing:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    rows = []
    for case in cases:
        key = case["id"]
        lists = []
        for i, col in enumerate(("original", "expansion_1", "expansion_2")):
            path = folder / f"{key}-Q{i}.json"
            if args.collect_missing and not path.exists():
                start = time.monotonic()
                response = httpx.post(
                    "http://127.0.0.1:8000/api/v1/archive-search",
                    json={"query": case[col], "mode": "hybrid", "lexical_strategy": "weighted_or"},
                    timeout=60,
                    trust_env=False,
                )
                response.raise_for_status()
                with path.open("x") as stream:
                    json.dump(
                        dict(response.json(), query=case[col], seconds=time.monotonic() - start),
                        stream,
                    )
            data = json.loads(path.read_text())
            if data["query"] != case[col]:
                raise ValueError("Query mismatch")
            lists.append(data["items"])
        baseline = {x["chunk_id"] for x in lists[0]}
        for mode in ("0", "1", "2", "01", "02", "012"):
            ranked = fuse([lists[int(i)] for i in mode])
            selected = []
            remaining = 24000
            for hit in ranked:
                size = len(hit["passage"])
                if size <= remaining:
                    selected.append(hit)
                    remaining -= size
                if len(selected) == 8:
                    break
            matches = [
                x["chunk_id"]
                for x in ranked
                if x["title"].lower().startswith(tuple(t.lower() for t in TARGETS[key]))
            ]
            ids = [x["chunk_id"] for x in selected]
            rows.append(
                dict(
                    case=key,
                    mode="Q" + "+Q".join(mode),
                    pool=len(ranked),
                    target_pool=len(matches),
                    target_selected=len(set(ids) & set(matches)),
                    new_target_selected=len((set(ids) & set(matches)) - baseline),
                    selected=ids,
                )
            )
    (folder / "comparison.json").write_text(json.dumps(rows, indent=2))
    with (folder / "comparison.csv").open("w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=list(rows[0])[:-1], extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
