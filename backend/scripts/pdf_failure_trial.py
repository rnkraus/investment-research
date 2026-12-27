"""ADR-0027 gate 2. Check that damaged and hostile PDFs end safely in the parser limits.

The default uses synthetic PDFs only. The archive measurement needs separate approval.
"""

import argparse
import json
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from statistics import median
from typing import Any

from scripts import compare_pdf_parsers as trial
from scripts.pdf_failure_fixtures import CASES, TEXT, VALID, Case
from scripts.pdf_text_probe import CHILD_MIB, FAILURES

IMAGE = "investment-research-pdf-comparison:b2-pdfium-5161"
ENGINES = ("pypdf", "v3")
HANDLED = frozenset(FAILURES.values())
type Report = dict[str, Any]


def digest(text: str) -> str:
    return sha256(text.encode()).hexdigest()


def reads(report: Report, text: str) -> bool:
    return bool(report["outcome"] == "ok" and report["text_sha256"] == digest(text))


def problem(case: Case, report: Report, control: Report) -> str | None:
    """Name the first violated requirement. A contained crash is allowed only when bounded."""
    if not reads(control, TEXT):
        return "no_recovery"
    if case.expected == "text":
        return None if reads(report, case.text) else "text_not_read"
    if case.expected == "reject":
        return None if report["outcome"] in HANDLED else "not_rejected"
    if report["outcome"] == "ok" and report["text_sha256"] not in (digest(""), digest(TEXT)):
        return "wrong_text"
    return None


def run(image: str, body: bytes, engine: str) -> tuple[Report, Report]:
    data = b"%d\n" % len(VALID) + VALID + body
    report, control = json.loads(trial.isolated(image, data, f"contain-{engine}"))
    return report, control


def attempt(image: str, body: bytes, engine: str) -> tuple[Report, Report] | None:
    """Return nothing when the parent itself was lost."""
    try:
        return run(image, body, engine)
    except subprocess.CalledProcessError, subprocess.TimeoutExpired:
        return None


def synthetic(image: str) -> dict[str, Any]:
    jobs = [(name, engine) for name in CASES for engine in ENGINES]
    # Each container has its own CPU and memory limit. Four keep a small Docker VM usable.
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda job: attempt(image, CASES[job[0]].build(), job[1]), jobs))
    cases: dict[str, Any] = {name: {"expected": case.expected} for name, case in CASES.items()}
    problems: dict[str, str] = {}
    for (name, engine), result in zip(jobs, results, strict=True):
        if result is None:
            cases[name][engine] = {"outcome": "parent_lost"}
            problems[f"{name}:{engine}"] = "parent_lost"
            continue
        report, control = result
        if found := problem(CASES[name], report, control):
            problems[f"{name}:{engine}"] = found
        if report["outcome"] == "ok":
            report["text"] = "exact" if reads(report, CASES[name].text) else "missing_or_other"
        report.pop("text_sha256", None)
        cases[name][engine] = report
    v3 = {name: row["v3"] for name, row in cases.items()}
    return {
        "cases": cases,
        "problems": problems,
        "v3_crash_or_timeout": [
            name for name, row in v3.items() if row["outcome"] in ("crash", "timeout")
        ],
        "v3_above_child_limit": [
            name for name, row in v3.items() if row.get("peak_mib", 0) > CHILD_MIB
        ],
    }


def summary(rows: list[Report]) -> dict[str, Any]:
    peaks = [row["peak_mib"] for row in rows]
    return {
        "outcomes": Counter(row["outcome"] for row in rows),
        "not_ok_positions": [i for i, row in enumerate(rows, 1) if row["outcome"] != "ok"],
        "median_peak_mib": median(peaks),
        "maximum_peak_mib": max(peaks),
        "maximum_peak_position": peaks.index(max(peaks)) + 1,
        "above_child_limit": sum(peak > CHILD_MIB for peak in peaks),
        "median_cpu_ms": median(row["cpu_ms"] for row in rows),
        "maximum_cpu_ms": max(row["cpu_ms"] for row in rows),
    }


def archive(image: str) -> dict[str, Any]:
    """Measure each archived original once per parser. Keep no text and no file names."""
    docs, _, files = trial.inputs()
    rows: dict[str, list[Report]] = {engine: [] for engine in ENGINES}
    for doc in docs:
        key = doc.blocks[0].document_version_id
        if key not in files:
            continue
        body = trial.original(doc, *files[key])
        with ThreadPoolExecutor(len(ENGINES)) as pool:
            pairs = list(pool.map(run, [image] * 2, [body] * 2, ENGINES))
        for engine, (report, control) in zip(ENGINES, pairs, strict=True):
            if not reads(control, TEXT):
                raise ValueError("control failed")
            rows[engine].append(report)
    return {engine: summary(reports) for engine, reports in rows.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--archive", action="store_true")
    args = parser.parse_args()
    image = trial.image_id(IMAGE)
    result = archive(image) if args.archive else synthetic(image)
    print(json.dumps(result, indent=2))
    if result.get("problems"):
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit(f"Failure check stopped ({type(error).__name__}). No retry.")
