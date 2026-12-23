"""Score two frozen whole-archive recordings without provider or database access."""

import argparse
from dataclasses import dataclass
from statistics import median

from scripts.evaluate_portfolio import compare_saved
from scripts.evaluation_run_artifacts import SavedRun, load_run
from scripts.portfolio_snapshots import RecordedSelection, corpus_digest, evidence_ranks
from scripts.score_portfolio_retrieval import Case

BASELINE = (
    "outputs/portfolio-live/retrieval-100-v1-20261203-final-standard",
    "outputs/portfolio-live/retrieval-100-holdout-v1-20261203-ranked-report-full",
)
CATALOGS = (
    "7ef1a9df572f4c4d1b84cf51ec80567224476f2480185e59da6ee29a0c0373c9",
    "e1618fa1b72ee460dc262de8f70e7c27c8ee61c3302fc94843f0c23312ab30f1",
)
# These are retrospective diagnostics, including known misses, not an unseen test set.
GROUPS = {
    "financial facts": "1A04 1A27 2A03 2A04 2A71",
    "demand and outlook": "1A11 1A82 2A13 2A59 2A61",
    "risks and constraints": "1A06 1A44 1A68 2A16 2A70",
    "adjacent page probes": "1A26 1A33 2A27 2A35 2A54",
    "comparisons": "1A01 1A23 1A30 2A02 2A33",
    "insufficient evidence": "1U01 1U02 2U01 2U02 2U06",
}


@dataclass(frozen=True)
class Result:
    targets: frozenset[str]
    found: frozenset[str]
    previous: frozenset[str]
    following: frozenset[str]
    fused: frozenset[str]
    preflight: frozenset[str]

    chunks: int
    characters: int
    elapsed_ms: int
    page_anchored: bool
    final_ranks: tuple[int | None, ...]
    rrf_ranks: tuple[int | None, ...]

    @property
    def adjacent_misses(self) -> frozenset[str]:
        return self.previous | self.following


def score(case: Case, row: RecordedSelection, elapsed_ms: int) -> Result:
    characters = sum(len(p.text) for p in row.selected)
    if (
        row.case != case.id
        or row.stage != "final_generation_context"
        or characters > 24_000
        or len(row.selected) > 8
        or row.repetition != 1
        or case.kind == "discovery"
    ):
        raise ValueError("expected a single bounded final research context")
    # Negative cases may contain partial evidence. Finding it cannot establish abstention.
    ranks = evidence_ranks(case, row) if case.kind == "answer" else {}
    if case.kind == "answer" and not ranks:
        raise ValueError("answerable case has no targets")
    found = frozenset(key for key, hits in ranks.items() if hits)
    stages = row.candidate_evidence_ranks
    if ranks and (stages is None or stages.keys() != ranks.keys()):
        raise ValueError("missing candidate rank diagnostics")
    stages = stages or {}

    def missing_on(offset: int) -> frozenset[str]:
        return frozenset(
            t.id
            for t in case.context_targets
            if t.id in ranks and t.id not in found
            for locator in t.passages
            for page in locator.pages
            for p in row.selected
            if p.source == locator.source
            and page is not None
            and p.page is not None
            and page == p.page + offset
        )

    return Result(
        targets=frozenset(ranks),
        found=found,
        previous=missing_on(-1),
        following=missing_on(1),
        fused=frozenset(k for k in ranks if stages[k].get("rrf")),
        preflight=frozenset(k for k in ranks if stages[k].get("before_preflight")),
        chunks=len(row.selected),
        characters=characters,
        elapsed_ms=elapsed_ms,
        page_anchored=bool(ranks)
        and all(
            locator.chunk_id is None and locator.pages and None not in locator.pages
            for target in case.context_targets
            for locator in target.passages
        ),
        final_ranks=tuple(min(hits, default=None) for hits in ranks.values()),
        rrf_ranks=tuple(min(stages[key].get("rrf", ()), default=None) for key in ranks),
    )


def measure(pair: tuple[SavedRun, SavedRun]) -> dict[str, Result]:
    results: dict[str, Result] = {}
    digests = set()
    for i, run in enumerate(pair, 1):
        saved = run.scored
        if (
            saved is None
            or run.manifest.status != "completed"
            or run.manifest.catalog_sha256 != CATALOGS[i - 1]
            or run.definition.profile.mode != "retrieval_live"
            or saved.snapshot.settings.scope != "whole_archive"
            or saved.snapshot.settings.rag.context.chunk_limit != 8
            or saved.snapshot.settings.rag.context.character_limit != 24_000
            or len(saved.rows) != 100
            or any(o.status != "retrieved" for o in run.observations)
        ):
            raise ValueError("expected both complete retrieval benchmark catalogs in order")
        digests.add(corpus_digest(saved.snapshot))
        cases = {case.id: case for case in run.definition.cases}
        timings = {o.case: o.elapsed_ms for o in run.observations}
        for row in saved.rows:
            results[f"{i}{row.case}"] = score(cases[row.case], row, timings[row.case])
    if len(digests) != 1 or len(results) != 200:
        raise ValueError("expected 200 unique observations on one corpus")
    return results


def report(label: str, rows: list[Result]) -> None:
    answers = [r for r in rows if r.targets]
    complete = sum(r.targets == r.found for r in answers)
    hits = sum(len(r.found) for r in answers)
    total = sum(len(r.targets) for r in answers)
    adjacent = sum(len(r.adjacent_misses) for r in answers)
    fused = sum(len(r.fused) for r in answers)
    preflight = sum(len(r.preflight) for r in answers)
    quality = (
        f"{complete}/{len(answers)} | {fused} | {preflight} | {hits}/{total}"
        if answers
        else "manual | n/a | n/a | n/a"
    )
    print(
        f"{label} | {len(rows)} | {quality} | {adjacent} | "
        f"{median(r.chunks for r in rows):g} | {median(r.characters for r in rows):g} | "
        f"{median(r.elapsed_ms for r in rows):g}"
    )


def rank_summary(rows: list[tuple[int | None, ...]], cutoff: int) -> str:
    """Micro recall over targets and first relevant hit per question, including misses."""
    if not rows or any(not row for row in rows):
        raise ValueError("expected answerable cases with targets")
    hits = complete = total = 0
    reciprocal = 0.0
    for row in rows:
        found = [rank for rank in row if rank is not None and rank <= cutoff]
        hits += len(found)
        total += len(row)
        complete += len(found) == len(row)
        if found:
            reciprocal += 1 / min(found)
    return (
        f"@{cutoff} recall={hits}/{total} ({hits / total:.2%}) "
        f"complete={complete}/{len(rows)} MRR={reciprocal / len(rows):.4f}"
    )


def report_pdf(results: dict[str, Result]) -> None:
    eligible = [r for r in results.values() if r.page_anchored]
    report("Page-anchored PDF questions", eligible)
    for cutoff in (5, 10):
        print("RRF", rank_summary([r.rrf_ranks for r in eligible], cutoff))
    for cutoff in (5, 8):
        print("Final", rank_summary([r.final_ranks for r in eligible], cutoff))


def summarize(pair: tuple[SavedRun, SavedRun]) -> dict[str, Result]:
    rows = measure(pair)
    print("Group | n | Complete | RRF | Preflight | Final | Adjacent | Chunks | Chars | ms")
    report("All", list(rows.values()))
    report_pdf(rows)
    for i, run in enumerate(pair, 1):
        report(f"Catalog {i}", [r for key, r in rows.items() if key.startswith(str(i))])
        usage = run.manifest.provider_usage
        if usage is not None:
            cost = usage.total("estimated_usage_cost_micro_usd")
            print(f"Recorded model micro-USD (known only): {cost}")
        else:
            print("Recorded cost unavailable")
    report("Focus", [rows[k] for ids in GROUPS.values() for k in ids.split()])
    for name, ids in GROUPS.items():
        report(name, [rows[k] for k in ids.split()])
    print("Incomplete cases:", " ".join(k for k, r in rows.items() if r.targets != r.found))
    for key, r in rows.items():
        if r.adjacent_misses:
            print(
                f"{key}: previous {len(r.previous)}, following {len(r.following)}, "
                f"already in RRF {len(r.adjacent_misses & r.fused)}/{len(r.adjacent_misses)}"
            )
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", nargs=2, default=BASELINE, metavar=("FIRST", "SECOND"))
    parser.add_argument("--candidate", nargs=2, metavar=("FIRST", "SECOND"))
    args = parser.parse_args()
    pair = load_run(args.baseline[0]), load_run(args.baseline[1])
    print("Baseline")
    before = summarize(pair)
    if args.candidate:
        candidate = load_run(args.candidate[0]), load_run(args.candidate[1])
        for old, new in zip(pair, candidate, strict=True):
            if old.scored is None or new.scored is None:
                raise ValueError("missing recording")
            compare_saved(new.scored, old.scored)
        print("Candidate")
        after = summarize(candidate)
        for key, previous in before.items():
            lost = previous.found - after[key].found
            gained = after[key].found - previous.found
            if lost or gained:
                print(f"{key}: lost {len(lost)}, gained {len(gained)}")


if __name__ == "__main__":
    main()
