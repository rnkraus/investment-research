"""Offline oracle for the weighted pool. No model calls or answer preflight."""

import json
from collections import Counter

from investment_research.modules.research.luna_reranking import _groups
from investment_research.modules.search.contracts import SelectedRetrievalCandidate
from scripts.luna_pilot import INPUT
from scripts.simulate_luna_context import labels


def main() -> None:
    scores = labels()
    totals: Counter[str] = Counter()
    output = []
    for mode in ("weighted", "luna", "top20", "top30", "oracle"):
        path = INPUT / f"{'weighted' if mode in ('top20', 'top30', 'oracle') else mode}.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        if not rows[-1]["completed"] or [r["id"] for r in rows[1:-1]] != [
            f"C{i:02}" for i in range(1, 51)
        ]:
            raise ValueError("Incomplete matrix")
        for row in rows[1:-1]:
            key = row["id"]
            selection = row["selection"]
            selected = [p["chunk_id"] for p in selection["selected"]]
            groups = []
            if mode in ("top20", "top30", "oracle"):
                cutoff = {"top20": 20, "top30": 30}.get(mode)
                candidates = sorted(
                    selection["candidate_passages"],
                    key=lambda c: (
                        c["ranks"].get("rrf", 41),
                        c["ranks"].get("before_preflight", 99),
                    ),
                )
                pool = {
                    c["passage"]["chunk_id"]: c["passage"]
                    for c in candidates
                    if "before_preflight" in c["ranks"]
                    or ("rrf" in c["ranks"] and (cutoff is None or c["ranks"]["rrf"] <= cutoff))
                }
                if any(p["text_is_truncated"] for p in pool.values()):
                    raise ValueError("Truncated input")
                groups = [
                    n
                    for _, n in _groups(
                        selection["question"],
                        tuple(
                            SelectedRetrievalCandidate.model_construct(
                                text=p["text"], page_number=p["page"]
                            )
                            for p in pool.values()
                        ),
                    )
                ]
                totals[mode + " calls"] += len(groups)
                totals[mode + " pool"] += len(pool)
                if groups:
                    selected = []
                    remaining = 24000
                    for cid in sorted(pool, key=lambda k: -scores[key, k]):
                        size = len(pool[cid]["text"])
                        if size <= remaining:
                            selected.append(cid)
                            remaining -= size
                        if len(selected) == 8:
                            break
                else:
                    totals[mode + " fallback"] += 1
            grades = [scores[key, cid] for cid in selected]
            totals[mode + " direct"] += 3 in grades
            totals[mode + " useful"] += any(g >= 2 for g in grades)
            totals[mode + " useful chunks"] += sum(g >= 2 for g in grades)
            output.append(dict(mode=mode, id=key, selected=selected, grades=grades, groups=groups))
    (INPUT.parent / "pointwise-cutoffs-v1.json").write_text(
        json.dumps(dict(totals=totals, rows=output), indent=2) + "\n"
    )
    print(totals)


if __name__ == "__main__":
    main()
