"""One opt-in offline Chromium comparison on the verified local SEC corpus."""

import argparse
import json
import os
from subprocess import TimeoutExpired
from uuid import uuid4

from scripts.sec_reference_metrics import passed
from scripts.verify_sec_corpus import DIRECTORY, verify
from scripts.verify_sec_pair import compare, preflight_v3


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--offline-chromium", action="store_true", required=True)
    cli.add_argument("--accession", action="append", default=[])
    args = cli.parse_args()
    if os.environ.get("CI") or DIRECTORY.resolve() != DIRECTORY:
        raise SystemExit(2)
    verify(DIRECTORY)
    preflight_v3()
    entries = json.loads((DIRECTORY / "manifest.json").read_bytes())["entries"]
    if args.accession:
        entries = [
            e
            for e in entries
            if e.get("path") and e["target"]["filing"]["accession_number"] in args.accession
        ]
        if {e["target"]["filing"]["accession_number"] for e in entries} != set(
            args.accession
        ) or len(entries) != len(set(args.accession)):
            raise ValueError("Missing or ambiguous selection")
    path = DIRECTORY / f"chromium-{uuid4().hex}.jsonl"
    print("Comparison report", path.name, flush=True)
    with path.open("x") as output:
        for entry in entries:
            if "path" not in entry:
                continue
            body = (DIRECTORY / entry["path"]).read_bytes()
            row = {"path": entry["path"]}
            try:
                report = compare(len(body).to_bytes(4) + body, framed=True)
                result = report["metrics"][0]["results"][0]
                row.update(report=report, passed=passed(result) and report["attempted"] == 0)
            except (RuntimeError, ValueError, TimeoutExpired, OSError) as exc:
                row.update(error=type(exc).__name__, passed=False)
            print(json.dumps(row), file=output, flush=True)
            print(
                "Compared",
                entry["ticker"],
                entry["target"]["document"]["document_type"],
                row["passed"],
                flush=True,
            )


if __name__ == "__main__":
    main()
