"""A.17 paired report selection and answer review. Offline unless explicitly approved."""

import argparse
import json
import os
from collections import Counter
from hashlib import sha256
from statistics import median
from traceback import extract_tb
from typing import Any

from investment_research.modules.evidence.contracts import (
    FULFILLMENT_VALIDATION,
    QuestionFulfillment,
)
from scripts import compare_pdf_answers as answers
from scripts import compare_pdf_packed as prior
from scripts import compare_pdf_recheck as recheck
from scripts import compare_pdf_reports as reports
from scripts import pdf_answer_probe as ranking
from scripts import pdf_diagnostics as audit
from scripts import pdf_hybrid_replay as ranks
from scripts import pdf_packed_probe as packed
from scripts.compare_pdf_chunking import candidates
from scripts.compare_pdf_hybrid import check_destination, preview_candidates
from scripts.pdf_comparison_corpus import SCOPE

TRIAL = prior.REPORT.with_name("selection-a17.json")
REPORT = prior.REPORT.with_name("review-a17.jsonl")


def capture() -> dict[str, Any]:
    """Freeze both pools before seeing any new judgments. Store no document text."""
    check_destination(TRIAL)
    snapshot, questions, docs, catalog = reports.inputs()
    if len(docs) != 129 or sum(len(r.issuers) for r in catalog) > 256:
        raise ValueError("outside report scope")
    scopes = {}
    prompts = {}
    for q in questions:
        prompts[q.key] = q.case.question
        _, version = reports.resolve(q.case.question, catalog, distinguish_calls=True)
        if version is not None:
            scopes[q.key] = version

    scores: dict[str, Any] = {"resolved": len(scopes), "questions": len(questions)}
    arms: list[ranking.Arm] = []
    for label, layout, chunks in (
        ("baseline", snapshot.baseline, [c for d in docs for c in candidates(d, False)]),
        ("preview", snapshot.preview, preview_candidates(docs, pdf_only=True)),
    ):
        lane: dict[str, list[int]] = {}
        comparison = reports.compare(
            layout, chunks, questions, scopes, record_lane=lane.__setitem__
        )
        scores[label] = {k: comparison[k] for k in ("at_5", "at_10", "pool")}
        arms.extend(
            answers.arm(layout, chunks, key, prompts[key], pointwise=True, lexical=lane[key])
            for key in ranking.KEYS
        )
    trial = ranking.Trial(workspace=SCOPE, arms=arms)
    scores["sha256"] = sha256(trial.model_dump_json().encode()).hexdigest()
    audit.publish(
        TRIAL,
        json.dumps(
            dict(
                scores=scores,
                trial=trial.model_dump(mode="json"),
                ranks=sha256(audit.read(ranks.PDF_CACHE)).hexdigest(),
            )
        ).encode(),
    )
    return scores


def read_trial() -> bytes:
    data = json.loads(audit.read(TRIAL))
    trial = ranking.Trial.model_validate_json(json.dumps(data["trial"]))
    payload = trial.model_dump_json().encode()
    if (
        sha256(payload).hexdigest() != packed.ROLLOUT_DIGEST
        or data["ranks"] != sha256(audit.read(ranks.PDF_CACHE)).hexdigest()
    ):
        raise ValueError("changed pools")
    return payload


def check_coverage(case: dict[str, Any]) -> None:
    if case["support"] or case["accepted"]:
        assessment = QuestionFulfillment.model_validate(case["fulfillment"])
        if case["accepted"] and (
            assessment.status == "none"
            or case["coverage"] not in ("COMPLETE", "PARTIAL")
            or (case["coverage"] == "COMPLETE" and assessment.status != "complete")
        ):
            raise ValueError("invalid answer")
    if not case["accepted"] and case["coverage"] in ("COMPLETE", "PARTIAL"):
        raise ValueError("empty published answer")


def summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if rows[0]["generation"] != recheck.GENERATION or rows[0]["validation"] != {
        "validation_config_version": FULFILLMENT_VALIDATION
    }:
        raise ValueError("changed profiles")
    result = prior.overview(rows, version="pdf-a17-report-v1-fulfillment-v1")
    cases = []
    for row in rows:
        if row["status"] == "abstention":
            cases.append(
                dict(
                    row,
                    used=0,
                    accepted=[],
                    elapsed_ms=0,
                    cost_micro_usd=0,
                    proposal={"statements": []},
                )
            )
        if row["status"] == "case":
            case = row["result"]
            check_coverage(case)
            cases.append(case)
    result["paired"] = recheck.paired_outcomes(cases)
    ranking_ms = {
        (r["layout"], r["key"]): r["elapsed_ms"] for r in rows if r["status"] == "ranking"
    }
    complete = {}
    for label in ("baseline", "preview"):
        arm = [r for r in cases if r["layout"] == label]
        result[label + "_coverage"] = dict(Counter(r.get("coverage") or "no_answer" for r in arm))
        result[label + "_incomplete"] = [r["key"] for r in arm if r.get("coverage") != "COMPLETE"]
        complete[label] = {r["key"] for r in arm if r.get("coverage") == "COMPLETE"}
        result[label + "_median_rank_and_answer_ms"] = median(
            ranking_ms[label, r["key"]] + r["elapsed_ms"] for r in arm
        )
    result["lost_complete"] = sorted(complete["baseline"] - complete["preview"])
    result["gained_complete"] = sorted(complete["preview"] - complete["baseline"])
    return result


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--capture-local", action="store_true")
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--live-approved-1040000", action="store_true")
    mode.add_argument("--summary", action="store_true")
    args = cli.parse_args()
    if os.environ.get("CI"):
        cli.error("local only")
    if args.capture_local:
        print(json.dumps(capture()))
        return
    if args.summary:
        print(json.dumps(summary([json.loads(line) for line in audit.read(REPORT).splitlines()])))
        return
    check_destination(REPORT)
    rows = prior.run_probe(read_trial(), "rollout-check" if args.check else "rollout-live", REPORT)
    if args.check:
        if len(rows) != 1 or rows[0]["status"] != "ready":
            raise ValueError("preflight failed")
        print(json.dumps(rows[0]))
    else:
        print(json.dumps(summary(rows)))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        frame = extract_tb(error.__traceback__)[-1]
        raise SystemExit(
            f"Stopped ({type(error).__name__}, {frame.name}, line {frame.lineno})."
        ) from None
