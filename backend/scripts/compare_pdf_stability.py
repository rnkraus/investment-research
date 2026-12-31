"""Plan or summarize the A.13.7 stability check locally. Live mode is single use."""

import argparse
import json
import os
from typing import Any

from scripts import pdf_diagnostics as audit
from scripts import pdf_stability_probe as probe
from scripts.compare_pdf_hybrid import check_destination
from scripts.compare_pdf_packed import run_probe
from scripts.pdf_comparison_corpus import cohort

REPORT = audit.REPORT.with_name("stability-a137.jsonl")
type Scores = list[int]


def frozen() -> bytes:
    questions = {q.key: q.case.question for q in cohort()[1]}
    bindings = audit.bound_pools()
    raw = probe.POOLS.dump_json(
        {
            name: probe.Pool(question=questions[name.split("-")[0]], hits=bindings[name])
            for name in probe.ARMS
        }
    )
    probe.verify(raw)
    return raw


def collect(rows: list[audit.Row], pools: dict[str, probe.Pool]) -> dict[str, list[Scores]]:
    head, *body, end = rows
    groups = head["groups"]
    required = set(probe.ARMS) | {k + "-reverse" for k in probe.ARMS[:2]}
    names = set(groups)
    calls = probe.ROUNDS * sum(map(len, groups.values()))
    cost = sum(r["cost"] for r in body)
    if (
        head["status"] != "ready"
        or head["version"] != probe.VERSION
        or names not in (required, required | {k + "-last" for k in probe.ARMS[:2]})
        or end["status"] != "complete"
        or not 0 < calls <= probe.MAX_CALLS
        or calls != end["calls"]
        or calls != head["planned"]
        or not 0 <= cost <= head["maximum"] <= probe.CAP
        or cost != end["booked_micro_usd"]
    ):
        raise ValueError("incomplete trial")
    result: dict[str, list[Scores]] = {name: [] for name in names}
    for r in body:
        name = r["name"]
        scores = r["scores"]
        expected = len(pools[name].hits) if name in pools else 20
        if (
            r["status"] != "grades"
            or r["turn"] != len(result[name])
            or not 1 <= len(groups[name]) <= 4
            or any(type(n) is not int or not 1 <= n <= 20 for n in groups[name])
            or (name.startswith("1A57") and groups[name][0] != 20)
            or sum(groups[name]) != expected
            or len(scores) != expected
            or r["cost"] < 0
            or any(type(v) is not int or not 0 <= v <= 3 for v in scores)
        ):
            raise ValueError("invalid grades")
        # Undo each controlled permutation before comparing the same passages.
        if name.endswith("-reverse"):
            scores = [scores[0], *scores[:0:-1]]
        if name.endswith("-last"):
            scores = [scores[-1], *scores[:-1]]
        result[name].append(scores)
    if any(len(series) != probe.ROUNDS for series in result.values()):
        raise ValueError("missing round")
    return result


def repeat_stats(grades: list[Scores]) -> dict[str, int]:
    columns = list(zip(*grades, strict=True))
    return dict(
        passages=len(columns),
        score_varied=sum(min(c) != max(c) for c in columns),
        crossed_cutoff=sum(min(c) == 0 < max(c) for c in columns),
    )


def compare_cutoffs(paired: list[tuple[int, int]]) -> dict[str, int]:
    """Compare how often the same passage passed in each five-round condition."""
    majority = probe.ROUNDS // 2 + 1
    return dict(
        identical=len(paired),
        majority_disagrees=sum((i >= majority) != (j >= majority) for i, j in paired),
        always_opposite=sum(abs(i - j) == probe.ROUNDS for i, j in paired),
    )


def summary(rows: list[audit.Row], raw: bytes) -> dict[str, Any]:
    pools = probe.verify(raw)
    grades = collect(rows, pools)
    shared = {}
    for key in ("1A57", "2A70"):
        base, preview = key + "-baseline", key + "-preview"

        def positions(pool: probe.Pool) -> dict[tuple[object, ...], int]:
            return {
                (h.document, h.version, h.run, h.page, tuple(h.blocks), h.digest): i
                for i, h in enumerate(pool.hits)
            }

        a, b = positions(pools[base]), positions(pools[preview])
        paired = [
            (sum(s[a[k]] > 0 for s in grades[base]), sum(s[b[k]] > 0 for s in grades[preview]))
            for k in a.keys() & b.keys()
        ]
        shared[key] = compare_cutoffs(paired)
    reordered = {}
    for name in sorted(grades.keys() - pools.keys()):
        original = grades[name.rsplit("-", 1)[0]]
        reordered[name] = compare_cutoffs(
            [
                (sum(s[i] > 0 for s in original), sum(s[i] > 0 for s in grades[name]))
                for i in range(20)
            ]
        )
    return dict(
        calls=rows[-1]["calls"],
        booked_micro_usd=rows[-1]["booked_micro_usd"],
        repeats={name: repeat_stats(grades[name]) for name in probe.ARMS},
        target_1A57={
            name: [s[0] for s in series]
            for name, series in sorted(grades.items())
            if name.startswith("1A57")
        },
        page_19_2A70={
            name: [
                [s[i] for s in grades[name]] for i, h in enumerate(pools[name].hits) if h.page == 19
            ]
            for name in probe.ARMS[2:]
        },
        reordered=reordered,
        shared=shared,
        activation="blocked",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--summary", action="store_true")
    mode.add_argument("--live-approved-360000", action="store_true")
    args = parser.parse_args()
    if os.environ.get("CI"):
        parser.error("local only")
    raw = frozen()
    if args.summary:
        rows = [json.loads(line) for line in audit.read(REPORT).splitlines()]
    elif args.live_approved_360000:
        check_destination(REPORT)
        rows = run_probe(raw, "stability-live", REPORT)
    else:
        print(
            json.dumps(
                dict(
                    live=False,
                    calls=0,
                    rounds=probe.ROUNDS,
                    max_calls=probe.MAX_CALLS,
                    cap_micro_usd=probe.CAP,
                )
            )
        )
        return
    print(json.dumps(summary(rows, raw), indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit(
            f"Stability check stopped ({type(error).__name__}). Do not retry."
        ) from None
