"""Replay only the A.9.6 pointwise selections through production Luna answer validation."""

import argparse
import json
import os
import subprocess
from collections import Counter
from pathlib import Path
from statistics import median
from typing import Any, Literal

from scripts import compare_pdf_answers as previous
from scripts import compare_pdf_dense as dense
from scripts import pdf_hybrid_replay as replay
from scripts import pdf_product_probe as probe
from scripts.compare_pdf_hybrid import check_destination

REPORT = replay.ROOT / "local-docs" / "pdf-product-a97" / "review.jsonl"
SCORE_ONE_REPORT = replay.ROOT / "local-docs" / "pdf-product-a98" / "review.jsonl"


def selected_positions(
    kept: list[int], grades: list[int], minimum_score: Literal[0, 1]
) -> list[int]:
    """Filter the frozen selection in rank order, without filling vacated slots."""
    return [pos for pos in kept if grades[pos] >= minimum_score]


def prepare(*, minimum_score: Literal[0, 1] = 0) -> probe.Trial:
    recording = previous.Recording.model_validate_json(previous.CACHE.read_bytes())
    previous.replay_result(recording)
    trial = previous.prepare(pointwise=True)
    cases = []
    for row, rank in zip(recording.report.results, recording.report.rankings, strict=True):
        arm = trial.arms[probe.KEYS.index(row.key) + (12 if row.layout == "preview" else 0)]
        hits = []
        for pos in selected_positions(rank.kept, rank.grades, minimum_score):
            passage = arm.pool[pos]
            first = passage.refs[0]
            hits.append(
                probe.Hit(
                    document=passage.document,
                    version=first.version,
                    run=first.run,
                    blocks=list(dict.fromkeys(r.block for r in passage.refs)),
                    page=passage.page,
                    digest=passage.digest,
                    separators=passage.separators,
                    grade=rank.grades[pos],
                )
            )
        cases.append(probe.Case(key=row.key, layout=row.layout, question=arm.question, hits=hits))
    return probe.Trial(workspace=trial.workspace, cases=cases, minimum_score=minimum_score)


def overview(rows: list[dict[str, Any]]) -> dict[str, object]:
    if len(rows) != 24 or {(r["key"], r["layout"]) for r in rows} != {
        (key, label) for key in probe.KEYS for label in ("baseline", "preview")
    }:
        raise ValueError("unpaired")
    summary: dict[str, object] = {}
    for label in ("baseline", "preview"):
        arm = [r for r in rows if r["layout"] == label]
        failures = Counter(
            r["key"] for r in arm for item in r["support"].values() if not item["supported"]
        )
        summary[label] = dict(
            proposed=sum(len(r["proposal"]["statements"]) for r in arm),
            checked=sum(len(r["support"]) for r in arm),
            support_rejections=dict(failures),
            accepted_statements=sum(len(r["accepted"]) for r in arm),
            with_validated_claims=sum(bool(r["accepted"]) for r in arm),
            no_validated_claims=[r["key"] for r in arm if not r["accepted"]],
            reduced=[r["key"] for r in arm if r["used"] < r["blocks"]],
            median_ms=median(r["elapsed_ms"] for r in arm),
            booked_micro_usd=sum(r["cost_micro_usd"] for r in arm),
        )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--minimum-score",
        type=int,
        choices=(0, 1),
        default=0,
        help="Use the original A.9.7 selection (0) or drop score-zero chunks (1).",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live-approved-1000000", action="store_true")
    mode.add_argument("--summary", action="store_true")
    args = parser.parse_args()
    report = SCORE_ONE_REPORT if args.minimum_score == 1 else REPORT
    step = "A.9.8" if args.minimum_score == 1 else "A.9.7"
    live = args.live_approved_1000000
    if os.environ.get("CI"):
        raise SystemExit("Local only")
    stage = "destination"
    try:
        if args.summary:
            if report.resolve() != report or report.stat().st_size > 32_000_000:
                raise ValueError("path")
            rows = [json.loads(line) for line in report.read_bytes().splitlines()]
            version = probe.SCORE_ONE_VERSION if args.minimum_score == 1 else probe.VERSION
            if rows[0]["version"] != version or rows[-1]["status"] != "complete":
                raise ValueError("incomplete")
            print(
                json.dumps(overview([r["result"] for r in rows if r["status"] == "case"]), indent=2)
            )
            return
        check_destination(report)
        stage = "api_lookup"
        container = dense.running_container("api")
        stage = "selections"
        trial = prepare(minimum_score=args.minimum_score)
        stage = "startup"
        result = subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                container,
                "/app/.venv/bin/python",
                "-u",
                "-c",
                Path(probe.__file__).read_text(),
                "live" if live else "check",
            ],
            input=trial.model_dump_json().encode(),
            capture_output=True,
            timeout=3600,
        )
        if not result.stdout:
            stage = dense.startup_failure(result)
            raise ValueError("startup")
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        if live and any(r["status"] == "case" for r in rows):
            stage = "recording"
            with os.fdopen(
                os.open(report, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
            ) as stream:
                stream.write(result.stdout)
        last = rows[-1]
        if last["status"] == "failed" and last["stage"] in probe.STAGES:
            stage = last["stage"]
            if last["category"] in {
                "ValueError",
                "TypeError",
                "AttributeError",
                "ValidationError",
                "IntegrityError",
                "ProgrammingError",
                "KeyError",
                "CitableUnitError",
                "RuntimeError",
                "NameError",
            }:
                stage += "/" + last["category"]
        if (
            result.returncode
            or last["status"] != "complete"
            or last["live"] != live
            or rows[0]["version"] != trial.version
        ):
            raise ValueError("incomplete")
        stage = "summary"
        output = rows[0] | last
        if live:
            output["results"] = overview([r["result"] for r in rows if r["status"] == "case"])
        print(json.dumps(output, indent=2))
    except Exception:
        note = "Do not repeat a live attempt." if live else "No provider calls."
        raise SystemExit(f"{step} stopped at {stage}. {note}") from None


if __name__ == "__main__":
    main()
