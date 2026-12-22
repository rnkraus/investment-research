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
    for directory, expected, blocked in ((DIRECTORY, 24, 1), (EXPANDED_DIRECTORY, 45, 5)):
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
        before = len(selected)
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
        if len(selected) - before != blocked:
            raise ValueError("Review population changed")
    return selected


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--offline", action="store_true", required=True)
    cli.add_argument("--chromium", action="store_true")
    args = cli.parse_args()
    if os.environ.get("CI"):
        raise SystemExit(2)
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
