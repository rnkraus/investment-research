"""A.13.4 answer-only replay of the exact paired Luna selections from A.13."""

import argparse
import json
import os
from hashlib import sha256
from statistics import median
from typing import Any

from scripts import compare_pdf_packed as prior
from scripts import pdf_answer_probe as ranking
from scripts import pdf_packed_probe as packed
from scripts import pdf_product_probe as product
from scripts.compare_pdf_answers import prepare
from scripts.compare_pdf_hybrid import check_destination
from scripts.compare_pdf_product import overview
from scripts.pdf_comparison_corpus import cohort

REPORT = prior.REPORT.with_name("review-a134.jsonl")
RANK_DIGEST = "092207d0c75dfb51334a02d58cf8dc04e4e450e30e9136e1d8e12418d221dd72"
# A later product rollout must not silently change which profiles this audit accepts.
GENERATION = {
    "generator_version": "openai-responses-citable-units-v4",
    "generation_config_version": "m1-5-gpt-6-luna-low-citable-units-en-v28",
    "prompt_version": "m1-5-citable-units-en-answer-prompt-v28",
}
VALIDATION = {
    "validation_config_version": "m1-5-document-attribution-batch-validation-v12-gpt-6-luna"
}


def selections(trial: ranking.Trial, ranks: list[dict[str, Any]]) -> packed.Recheck:
    if sha256(json.dumps(ranks, sort_keys=True).encode()).hexdigest() != RANK_DIGEST:
        raise ValueError("changed rankings")
    cases = []
    for (arm, layout), rank in zip(packed.ordered(trial), ranks, strict=True):
        if (rank["key"], rank["layout"]) != (arm.key, layout) or len(arm.pool) != len(
            rank["grades"]
        ):
            raise ValueError("pool mismatch")
        hits = [packed.hit(arm.pool[i], rank["grades"][i]) for i in rank["kept"]]
        cases.append(product.Case(key=arm.key, layout=layout, question=arm.question, hits=hits))
    return packed.Recheck(workspace=trial.workspace, cases=cases, minimum_score=1)


def paired_outcomes(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Keep availability losses visible even when generation skipped an empty context."""
    baseline = {r["key"]: r for r in cases if r["layout"] == "baseline"}
    preview = {r["key"]: r for r in cases if r["layout"] == "preview"}
    if not baseline or baseline.keys() != preview.keys() or len(cases) != 2 * len(baseline):
        raise ValueError("unpaired")
    for row in cases:
        if any(
            type(row[k]) is not int or row[k] < 0 for k in ("elapsed_ms", "cost_micro_usd", "used")
        ):
            raise ValueError("invalid paired measurement")
        if not row["used"] and (row["accepted"] or row["proposal"]["statements"]):
            raise ValueError("answer without context")

    def missing(row: dict[str, Any]) -> str:
        if not row["used"]:
            return "empty_context"
        return "validation_rejected" if row["proposal"]["statements"] else "no_proposal"

    common = [k for k in baseline if baseline[k]["used"] and preview[k]["used"]]

    def metrics(arm: dict[str, dict[str, Any]]) -> dict[str, int | float | None]:
        return dict(
            median_ms=median(arm[k]["elapsed_ms"] for k in common) if common else None,
            booked_micro_usd=sum(arm[k]["cost_micro_usd"] for k in common),
        )

    return dict(
        lost={
            k: missing(preview[k])
            for k in baseline
            if baseline[k]["accepted"] and not preview[k]["accepted"]
        },
        gained=sorted(k for k in preview if preview[k]["accepted"] and not baseline[k]["accepted"]),
        both_with_context=len(common),
        baseline=metrics(baseline),
        preview=metrics(preview),
    )


def summary(rows: list[dict[str, Any]]) -> dict[str, object]:
    header, *body, end = rows
    if (
        header["status"] != "ready"
        or header["version"] != "pdf-only-product-a134-min1-v1"
        or header["generation"] != GENERATION
        or header["validation"] != VALIDATION
        or header["limit"] != product.LIMIT
        or header["contexts"] != len(body)
        or header["minimum_score"] != 1
        or end["status"] != "complete"
        or end["live"] is not True
        or not 0 <= end["calls"] <= 48
        or not 0 <= end["booked_micro_usd"] <= product.LIMIT
        or any(r["status"] != "case" for r in body)
    ):
        raise ValueError("invalid trial")
    cases = [row["result"] for row in body]
    if sum(r["cost_micro_usd"] for r in cases) != end["booked_micro_usd"]:
        raise ValueError("cost mismatch")
    result = overview(cases)
    result["paired"] = paired_outcomes(cases)
    questions = {q.key: q for q in cohort()[1]}
    for label in ("baseline", "preview"):
        arm = [r for r in cases if r["layout"] == label]
        audits = [prior.audit_answer(r, questions[r["key"]]) for r in arm]
        result[label + "_ranges"] = sum(n for n, _ in audits)
        result[label + "_markers"] = sum(n for _, n in audits)
    return dict(result, **end, activation="blocked")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live-approved-1000000", action="store_true")
    mode.add_argument("--summary", action="store_true")
    args = parser.parse_args()
    if os.environ.get("CI"):
        parser.error("local only")
    path = REPORT if args.summary else prior.REPORT
    if path.resolve() != path or path.stat().st_size > 32_000_000:
        raise ValueError("report")
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    if args.summary:
        print(json.dumps(summary(rows), indent=2))
        return
    check_destination(REPORT)
    if rows[0]["version"] != packed.VERSION or rows[-1]["status"] != "complete":
        raise ValueError("incomplete recording")
    trial = selections(
        prepare(pointwise=True, pdf_only=True), [r for r in rows if r["status"] == "ranking"]
    )
    live = args.live_approved_1000000
    result = prior.run_probe(
        trial.model_dump_json().encode(), "answers-live" if live else "answers-check", REPORT
    )
    if live:
        print(json.dumps(summary(result), indent=2))
    else:
        print(
            json.dumps(
                dict(
                    live=False,
                    calls=result[-1]["calls"],
                    contexts=result[0]["contexts"],
                    empty=result[0]["empty"],
                    selected=result[0]["selected_chunks"],
                    used=result[0]["used_blocks"],
                )
            )
        )


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit(
            f"Answer replay stopped ({type(error).__name__}). Never repeat a paid attempt."
        ) from None
