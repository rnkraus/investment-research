"""Diagnose six review-only SEC filings. No online mode or archive writes."""

import argparse
import json
import os
from hashlib import sha256
from pathlib import Path
from subprocess import CalledProcessError, TimeoutExpired
from typing import Any

from investment_research.modules.sec.html_transfer import PARSER
from scripts.sec_reference_metrics import CSS_REASONS, WARNINGS
from scripts.verify_sec_corpus import DIRECTORY, EXPANDED_DIRECTORY, inspect_html, verify
from scripts.verify_sec_pair import compare, preflight_v3


def checked(report: dict[str, Any], digest: str) -> bool:
    if (
        set(report) != {"digest", "version", "status", "local_blocks", "causes", "groups"}
        or report["digest"] != digest
        or report["version"] != PARSER
        or report["status"] not in ("SUCCESS", "SUCCESS_WITH_WARNINGS", "REVIEW_REQUIRED")
        or type(report["local_blocks"]) is not int
        or not 0 <= report["local_blocks"] <= 20000
    ):
        raise ValueError("Invalid binding")
    causes, groups = report["causes"], report["groups"]
    for counts in (causes, groups):
        if not isinstance(counts, dict) or any(
            type(n) is not int or not 1 <= n <= 600000 for n in counts.values()
        ):
            raise ValueError("Invalid diagnostic counters")
    if set(causes) - (WARNINGS | {"no_eligible_blocks"}) or sum(groups.values()) != causes.get(
        "unsupported_css", 0
    ):
        raise ValueError("Invalid causes")
    for key in groups:
        issue, element, content, geometry, spacing = key.split("/")
        if (
            issue not in CSS_REASONS | {"mixed"}
            or element not in {"p", "div", "span", "td", "th", "li", "table", "body", "other"}
            or content not in {"text", "empty"}
            or geometry not in {"geometry", "plain"}
            or spacing not in {"spacing", "unspaced"}
        ):
            raise ValueError("Invalid group")
    review: bool = report["status"] == "REVIEW_REQUIRED"
    if bool(causes) != review:
        raise ValueError("Inconsistent review")
    return review


def read_checked(path: Path, digest: str) -> bytes:
    if path.resolve() != path:
        raise ValueError("Invalid path")
    data = path.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError("Original changed")
    return data


def diagnose() -> list[tuple[str, Path, str]]:
    selected: list[tuple[str, Path, str]] = []
    for directory, expected in ((DIRECTORY, 24), (EXPANDED_DIRECTORY, 45)):
        manifest = directory / "manifest.json"
        if manifest.resolve() != manifest:
            raise ValueError("Unexpected corpus path")
        raw = manifest.read_bytes()
        verify(directory)
        if manifest.read_bytes() != raw:
            raise ValueError("Corpus changed")
        entries = [e for e in json.loads(raw)["entries"] if "path" in e]
        if len(entries) != expected:
            raise ValueError("Unexpected sample size")
        for index, entry in enumerate(entries):
            path = directory / entry["path"]
            digest = entry["receipt"]["original_sha256"]
            body = read_checked(path, digest)
            result = inspect_html(body, len(body), review=True)
            if checked(result, digest):
                name = f"{expected}-{index + 1}"
                selected.append((name, path, digest))
                print(
                    json.dumps(
                        dict(
                            case=name,
                            causes=result["causes"],
                            groups=result["groups"],
                            local_blocks=result["local_blocks"],
                        )
                    ),
                    flush=True,
                )
    remaining = {(key, row[0]) for key, row in BASELINE.items() if row[3] is None}
    if {(key, digest) for key, _, digest in selected} != remaining:
        raise ValueError("Review population changed")
    return selected


# Pin the six previously measured public originals, candidate counts and
# remaining local exclusions. None means global review must still apply.
BASELINE = {
    "24-19": (
        "c2f6301004f35411a20611c14ff01d80a85c0bcbab6053c80d8cc7f6fc747161",
        5081,
        338264,
        1,
        2,
    ),
    "45-4": (
        "e5cc11fe5d1a64397e184fdb569606c126497273c261cf022f8e3f1a47c8f8ca",
        3450,
        117334,
        8,
        2,
    ),
    "45-6": (
        "47f992a70276ea6a071fe82960de58bab9d1bb74b0ca8e0fbd09f03a25187603",
        3958,
        268695,
        6,
        2,
    ),
    "45-15": (
        "0585655acb3dbeb7ac5073a49a9800095f54f3d5b7a6a175bee0161ab9d4dd2d",
        3349,
        141162,
        None,
        3,
    ),
    "45-16": (
        "31600e3e5df02101e847de3e8eb30c6cefcb263cf22c9337ae5d777ed5ca64b4",
        1891,
        36267,
        None,
        0,
    ),
    "45-25": (
        "d4669e1c5c4536b8297cc3c8d3366129d3fc8acf39f968f1c68dd29ebe03b86a",
        783,
        101439,
        None,
        0,
    ),
}


def recheck_six() -> None:
    from investment_research.modules.sec.contracts import SecResolvedDocument
    from scripts.verify_sec_corpus import location

    selected = {}
    for directory, count in ((DIRECTORY, 24), (EXPANDED_DIRECTORY, 45)):
        manifest = directory / "manifest.json"
        if manifest.resolve() != manifest:
            raise ValueError("Unexpected corpus path")
        entries = [e for e in json.loads(manifest.read_bytes())["entries"] if "path" in e]
        if len(entries) != count:
            raise ValueError("Unexpected sample size")
        for i, entry in enumerate(entries, 1):
            name = f"{count}-{i}"
            if name not in BASELINE:
                continue
            target = SecResolvedDocument.model_validate_json(json.dumps(entry["target"]))
            path = directory / location(entry["ticker"], target, expanded=count == 45)
            digest = BASELINE[name][0]
            if (
                path != directory / entry["path"]
                or entry["receipt"]["original_sha256"] != digest
                or path.resolve() != path
                or path.stat().st_size != target.document.size_bytes
            ):
                raise ValueError("Review selection changed")
            selected[name] = read_checked(path, digest)
    if selected.keys() != BASELINE.keys():
        raise ValueError("Incomplete review selection")
    failures = []
    for name, body in selected.items():
        report = inspect_html(body, len(body), recheck_six=True)
        digest, blocks, characters, local, indents = BASELINE[name]
        expected = dict(
            parser=PARSER,
            digest=digest,
            blocks=blocks,
            characters=characters,
            withheld=local or 0,
            published=0 if local is None else blocks - local,
            status="REVIEW_REQUIRED" if local is None else "SUCCESS_WITH_WARNINGS",
            empty_indents=indents,
        )
        differences = [
            key
            for key, v in expected.items()
            if type(report.get(key)) is not type(v) or report[key] != v
        ]
        if differences or report.keys() != expected.keys():
            failures.append(name)
            print(json.dumps(dict(case=name, mismatch=differences)), flush=True)
        else:
            print(
                json.dumps(
                    dict(
                        case=name,
                        status=expected["status"],
                        published=expected["published"],
                        withheld=expected["withheld"],
                    )
                ),
                flush=True,
            )
    if failures:
        raise SystemExit("Unexpected review results")


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--offline", action="store_true", required=True)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--chromium", action="store_true")
    mode.add_argument("--recheck-six", action="store_true")
    args = cli.parse_args()
    if os.environ.get("CI"):
        raise SystemExit(2)
    if args.recheck_six:
        recheck_six()
        return
    selected = diagnose()
    if not args.chromium:
        return
    preflight_v3(current_parser=True)
    failures = 0
    for name, path, digest in selected:
        body = read_checked(path, digest)
        try:
            report = compare(len(body).to_bytes(4, "big") + body, framed=True, current_parser=True)
            row = report["metrics"][0]["results"][0]
            if report["attempted"] or row["status"] != "REVIEW_REQUIRED":
                raise ValueError("Unexpected comparison")
            print(
                json.dumps(
                    dict(
                        case=name,
                        narrative=row["narrative"],
                        tables=row["tables"],
                        numbers=row["numeric_diagnostics"],
                    )
                ),
                flush=True,
            )
        except (RuntimeError, ValueError, TimeoutExpired, OSError) as exc:
            print(json.dumps(dict(case=name, error=type(exc).__name__)), flush=True)
            failures += 1
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except CalledProcessError as error:
        raise SystemExit(f"Offline parser container failed (exit {error.returncode})") from None
