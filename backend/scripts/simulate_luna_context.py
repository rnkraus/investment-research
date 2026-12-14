"""Offline sensitivity analysis. The grading labels also drive selection, so this is an oracle."""

import hashlib
import json
from collections import Counter
from statistics import mean

from scripts.luna_panel import INSTRUCTIONS, VERSION, panel, payload
from scripts.luna_pilot import INPUT, ROOT


def labels() -> dict[tuple[str, str], int]:
    digest, batches, _ = panel()
    signature = hashlib.sha256(
        (digest + INSTRUCTIONS + "".join(payload(b) for b in batches)).encode()
    ).hexdigest()
    scores = {}
    seen: set[int] = set()
    with (ROOT / f"{VERSION}.jsonl").open() as stream:
        for line in stream:
            row = json.loads(line)
            if row["signature"] != signature:
                raise ValueError("panel changed")
            if "grades" not in row:
                continue
            index = row["batch"]
            if index in seen:
                raise ValueError("duplicate batch")
            seen.add(index)
            for grade, (key, _, _, p) in zip(row["grades"], batches[index], strict=True):
                if grade["chunk_id"] != str(p.chunk_id) or grade["score"] not in range(4):
                    raise ValueError("invalid grade")
                if key.startswith("C"):
                    scores[key, grade["chunk_id"]] = grade["score"]
    if seen != set(range(len(batches))) or len(scores) != 2164:
        raise ValueError("incomplete panel")
    return scores


def main() -> None:
    scores = labels()
    rows = [json.loads(line) for line in (INPUT / "always-luna.jsonl").read_text().splitlines()]
    if not rows[-1]["completed"] or len(rows) != 52:
        raise ValueError("incomplete run")
    for mode, limit, budget in [
        ("A", 8, 24000),
        ("before", 8, 24000),
        ("top20", 8, 24000),
        ("B", 8, 24000),
        ("C", 10, 24000),
        ("D", 12, 24000),
        ("E", 12, 24000),
        ("F", 12, 32000),
    ]:
        counts: Counter[int] = Counter()
        covered, direct, empty, misses, sizes, recalls = [], [], [], [], [], []
        for row in rows[1:-1]:
            key = row["id"]
            selection = row["selection"]
            candidates = selection["candidate_passages"]
            pool = {i["passage"]["chunk_id"]: i["passage"]["text"] for i in candidates}
            ranks = {i["passage"]["chunk_id"]: i["ranks"] for i in candidates}
            relevant = {k for k in pool if scores[key, k] >= 2}
            selected = []
            remaining = budget
            if mode == "A":
                selected = [p["chunk_id"] for p in selection["selected"]]
            elif mode == "before":
                selected = [k for k in pool if "before_preflight" in ranks[k]]
            else:
                for k in sorted(pool, key=lambda k: (-scores[key, k], ranks[k].get("rrf", 41), k)):
                    if (
                        mode == "top20"
                        and ranks[k].get("rrf", 41) > 20
                        and "structured" not in ranks[k]
                    ):
                        continue
                    if mode in ("E", "F") and k not in relevant:
                        continue
                    if len(pool[k]) <= remaining:
                        selected.append(k)
                        remaining -= len(pool[k])
                    if len(selected) == limit:
                        break
            sizes.append(sum(len(pool[k]) for k in selected))
            if sizes[-1] > budget or len(selected) > limit:
                raise ValueError("budget exceeded")
            counts.update(scores[key, k] for k in selected)
            hits = relevant.intersection(selected)
            if relevant:
                recalls.append(len(hits) / len(relevant))
            if hits:
                covered.append(key)
            if any(scores[key, k] == 3 for k in selected):
                direct.append(key)
            if not selected:
                empty.append(key)
            if relevant - hits:
                misses.append((key, len(relevant - hits)))
        print(
            mode,
            counts.total(),
            counts[2] + counts[3],
            counts[3],
            len(covered),
            len(direct),
            round(mean(recalls) * 100, 2),
            sum(sizes),
            len(empty),
            misses if len(misses) < 10 else len(misses),
        )
        if mode in ("A", "B", "top20"):
            print("No hit:", [r["id"] for r in rows[1:-1] if r["id"] not in covered])


if __name__ == "__main__":
    main()
