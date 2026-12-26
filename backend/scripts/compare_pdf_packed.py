"""One local paired A.13 check. Only the explicit live option can spend."""

import argparse
import json
import os
import subprocess
from collections import Counter
from pathlib import Path
from statistics import median
from typing import Any

from scripts import pdf_hybrid_replay as replay
from scripts import pdf_packed_probe as packed
from scripts import pdf_product_probe as product
from scripts.compare_pdf_answers import prepare
from scripts.compare_pdf_hybrid import check_destination
from scripts.pdf_comparison_corpus import Question, cohort
from scripts.score_portfolio_retrieval import matches_target, normalized
from scripts.verify_pdf_acceptance import check_case

REPORT = replay.ROOT / "local-docs" / "pdf-hybrid-a13" / "review.jsonl"


def audit_answer(row: dict[str, Any], question: Question) -> tuple[int, int]:
    """Verify exact quotes and compute frozen target hits inside individual members."""
    count, matches = audit_targets(row, question)
    return count, len(matches)


def audit_targets(row: dict[str, Any], question: Question) -> tuple[int, set[str]]:
    """Keep target identities for the side-by-side offline diagnostic."""
    if row["context"]["question"] != question.case.question:
        raise ValueError("question drift")
    count = check_case(row, None)
    matches: set[str] = set()
    ranges: dict[str, list[tuple[int, int]]] = {}
    for location, source in zip(row["locators"], row["context"]["sources"], strict=True):
        text = "".join(u["before"] + u["text"] for u in source["units"]) + source["after"]
        members = row["members"][location["block"]]
        if members[0]["block"] != location["block"]:
            raise ValueError("member order")
        bounds = []
        end = -1
        for member in members:
            offset = member["offset"]
            if offset != end + 1 or (offset and text[end:offset] != "\n") or member["length"] <= 0:
                raise ValueError("member range")
            end = offset + member["length"]
            bounds.append((offset, end))
            content = normalized(text[offset:end])
            for target in question.case.context_targets:
                if any(
                    str(question.aliases[p.source]) == location["version"]
                    and matches_target(p, location["page"], content)
                    for p in target.passages
                ):
                    matches.add(target.id)
        if end != len(text):
            raise ValueError("incomplete mapping")
        ranges[location["candidate"]] = bounds
    for statement in row["proposal"]["statements"]:
        for ref in statement["evidence"]:
            if not any(
                start <= ref["start_character"] < ref["end_character"] <= end
                for start, end in ranges[ref["retrieval_candidate_id"]]
            ):
                raise ValueError("quote crosses members")
    return count, matches


def overview(rows: list[dict[str, Any]], *, version: str = packed.VERSION) -> dict[str, object]:
    header, *body, end = rows
    if (
        header["version"] != version
        or header["minimum_score"] != 1
        or end["status"] != "complete"
        or not 0 <= end["booked_micro_usd"] <= 1_040_000
        or not 0 <= end["calls"] <= 144
    ):
        raise ValueError("trial")
    pairs = {(key, layout) for key in product.KEYS for layout in ("baseline", "preview")}
    ranks = [r for r in body if r["status"] == "ranking"]
    answers = [r.get("result", r) for r in body if r["status"] in ("case", "abstention")]
    for items in (ranks, answers):
        if len(items) != 24 or {(r["key"], r["layout"]) for r in items} != pairs:
            raise ValueError("unpaired")
    if (
        end["ranking_micro_usd"] + sum(r.get("cost_micro_usd", 0) for r in answers)
        != end["booked_micro_usd"]
    ):
        raise ValueError("accounting")
    questions = {q.key: q for q in cohort()[1] if q.key in product.KEYS}
    for rank in ranks:
        if any(rank["grades"][position] < 1 for position in rank["kept"]):
            raise ValueError("invalid grade")
    result: dict[str, object] = dict(
        end,
        activation="blocked",
        targets=sum(len(q.case.context_targets) for q in questions.values()),
    )
    for layout in ("baseline", "preview"):
        arm = [r for r in answers if r["layout"] == layout]
        counts = Counter(
            r["key"] for r in arm for v in r.get("support", {}).values() if not v["supported"]
        )
        audits = [audit_answer(r, questions[r["key"]]) for r in arm if "proposal" in r]
        result[layout] = dict(
            markers=sum(m for _, m in audits),
            exact_ranges=sum(c for c, _ in audits),
            validated=sum(bool(r.get("accepted")) for r in arm),
            abstentions=[r["key"] for r in arm if not r.get("accepted")],
            proposed=sum(len(r.get("proposal", {}).get("statements", [])) for r in arm),
            accepted=sum(len(r.get("accepted", [])) for r in arm),
            support_rejections=dict(counts),
            citations=sum(
                len(s["evidence"]) for r in arm for s in r.get("proposal", {}).get("statements", [])
            ),
            median_ms=median(r.get("elapsed_ms", 0) for r in arm),
        )
    return result


def run_probe(payload: bytes, mode: str, destination: Path) -> list[dict[str, Any]]:
    root = replay.ROOT
    module = {
        "call-live": "scripts.pdf_call_probe",
        "stability-live": "scripts.pdf_stability_probe",
    }.get(mode, "scripts.pdf_packed_probe")
    # Run the checkout in a disposable process. The application and its active index stay unchanged.
    command = [
        "docker",
        "compose",
        "-f",
        "compose.yaml",
        "-f",
        "compose.m1-live.yaml",
        "run",
        "--rm",
        "--no-deps",
        "--pull",
        "never",
        "-T",
        "--volume",
        f"{root}/backend/src:/audit/src:ro",
        "--volume",
        f"{root}/backend/scripts:/audit/scripts:ro",
        "--workdir",
        "/audit",
        "--env",
        "PYTHONPATH=/audit/src",
        "--entrypoint",
        "/app/.venv/bin/python",
        "api",
        "-B",
        "-u",
        "-m",
        module,
        mode,
    ]
    proc = subprocess.run(command, cwd=root, input=payload, capture_output=True, timeout=3600)
    if (
        mode in ("live", "answers-live", "stability-live", "call-live", "rollout-live")
        and proc.stdout
    ):
        with os.fdopen(
            os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
        ) as stream:
            stream.write(proc.stdout)
    rows = [json.loads(line) for line in proc.stdout.splitlines()]
    if not rows:
        raise ValueError("startup")
    last = rows[-1]
    if last.get("status") == "failed":
        print(json.dumps({key: last[key] for key in ("module", "category", "line")}))
        raise ValueError("stopped")
    if proc.returncode:
        raise ValueError("status")
    return rows


def launch(live: bool) -> None:
    check_destination(REPORT)
    trial = prepare(pointwise=True, pdf_only=True)
    rows = run_probe(trial.model_dump_json().encode(), "live" if live else "check", REPORT)
    last = rows[-1]
    if rows[0]["version"] != packed.VERSION:
        raise ValueError("status")
    if live:
        print(json.dumps(overview(rows), indent=2))
    else:
        print(json.dumps(dict(live=False, calls=0, groups=last["groups"], cap=last["cap"])))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live-approved-1040000", action="store_true")
    mode.add_argument("--summary", action="store_true")
    args = parser.parse_args()
    if os.environ.get("CI"):
        parser.error("local only")
    if args.summary:
        if REPORT.resolve() != REPORT or REPORT.stat().st_size > 32_000_000:
            raise ValueError("report")
        print(
            json.dumps(
                overview([json.loads(line) for line in REPORT.read_bytes().splitlines()]), indent=2
            )
        )
        return
    launch(args.live_approved_1040000)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit(
            f"Packed comparison stopped ({type(error).__name__}). Never repeat a paid attempt."
        ) from None
