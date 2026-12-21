"""Collect an approved local SEC corpus once, or verify its originals offline."""

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Any

from investment_research.modules.sec.contracts import SecResolvedDocument, normalize_cik
from investment_research.modules.sec.html_transfer import (
    MAX_HTML,
    PARSER,
    HtmlAdmission,
    HtmlReceipt,
    candidate,
)
from scripts.sec_corpus_fetch import MAX_FILES, SAMPLE

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = [
    "docker",
    "compose",
    "-f",
    "compose.yaml",
    "-f",
    "compose.sec-transfer.yaml",
    "-f",
    "compose.sec-corpus.yaml",
    "--profile",
    "sec-transfer",
]

DIRECTORY = ROOT / "tmp" / "sec-test-corpus"
PARSER_IMAGE = "investment-research-backend-parser:local"
CHILD = """
import json,signal,sys
from investment_research.infrastructure.parsing.sec_admission import admit_html
from investment_research.infrastructure.parsing.sec_html import extract_html
from investment_research.modules.sec.html_transfer import HtmlAdmission,candidate,MAX_HTML
signal.alarm(20)
body=sys.stdin.buffer.read(MAX_HTML+1)
try:
    req=HtmlAdmission.create(body,int(sys.argv[1]),MAX_HTML,2000000)
    receipt=admit_html(body,req)
    original,_=candidate(body,req)
except Exception:
    reason="admission"
    if "req" in locals():
        try:
            original,_=candidate(body,req)
            reason=extract_html(original).diagnostics.failure or reason
        except Exception:
            pass
    print(json.dumps(dict(status="REJECTED",reason=reason)))
    sys.exit(0)
result=extract_html(original)
d=result.diagnostics
held=set(result.withheld_ordinals)
print(json.dumps(dict(receipt=receipt.model_dump(),status=result.status,blocks=d.output_blocks,
    withheld_blocks=len(held),
    withheld_characters=sum(len(b.text) for b in result.blocks if b.ordinal in held),
    characters=d.output_characters,warnings=dict(d.warnings),css_reasons=dict(d.css_reasons))))
"""


LAYOUT_CHILD = """
import json,signal,sys
from hashlib import sha256
from investment_research.infrastructure.parsing.sec_html import extract_original
from investment_research.modules.sec.html_extraction import ExtractRequest,ExtractionResult
from investment_research.modules.sec.html_transfer import MAX_HTML
signal.alarm(20)
body=sys.stdin.buffer.read(MAX_HTML+1)
request=ExtractRequest.create(len(body),sha256(body).hexdigest(),MAX_HTML,2000000)
result=ExtractionResult.checked(extract_original(body,request),request)
print(json.dumps(dict(parser=request.parser,status=result.status,
    blocks=[[b.ordinal,b.kind,len(b.text),b.cell,b.continues_paragraph]
            for b in result.publishable_blocks]),separators=(',',':')))
"""


def inspect_html(body: bytes, size: int, *, layout: bool = False) -> dict[str, Any]:
    """Layout mode accepts retained originals and emits only block metadata."""
    proc = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-i",
            "--pull",
            "never",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--log-driver",
            "none",
            "--user",
            "65532:65532",
            "--memory",
            "640m",
            "--cpus",
            "1",
            "--pids-limit",
            "64",
            "--entrypoint",
            "/app/.venv/bin/python",
            PARSER_IMAGE,
            "-B",
            "-c",
            LAYOUT_CHILD if layout else CHILD,
            str(size),
        ],
        input=body,
        capture_output=True,
        timeout=35,
        check=True,
    )
    if len(proc.stdout) > (1_500_000 if layout else 8192):
        raise ValueError("Invalid parser response")
    report: dict[str, Any] = json.loads(proc.stdout)
    return report


def location(ticker: str, target: SecResolvedDocument) -> Path:
    filing, doc = target.filing, target.document
    cik, forms = SAMPLE[ticker]
    if (
        filing.cik != normalize_cik(cik)
        or filing.form not in forms
        or doc.cik != filing.cik
        or doc.accession_number != filing.accession_number
        or not doc.is_selectable
        or not doc.filename.lower().endswith((".htm", ".html"))
        or doc.document_type not in {filing.form, "EX-99.1", "EX-99.2"}
        or not doc.size_bytes
        or doc.size_bytes > MAX_HTML
    ):
        raise ValueError("Invalid corpus identity")
    return Path(ticker, filing.form, f"{filing.accession_number}-{doc.sequence}.html.bin")


def collect(directory: Path, frames: bytes) -> None:
    stream = BytesIO(frames)
    entries: list[dict[str, Any]] = []
    seen = set()
    report = {
        "created": datetime.now(UTC).isoformat(),
        "version": 1,
        "entries": entries,
        "oversized": 0,
    }
    oversized = 0
    while line := stream.readline(16384):
        header = json.loads(line)
        if "stop" in header:
            print(
                "Transfer stopped",
                header["stop"] if str(header["stop"]).isidentifier() else "error",
            )
            raise RuntimeError("SEC transfer stopped")
        ticker = header["ticker"]
        if ticker not in SAMPLE:
            raise ValueError("Unexpected issuer")
        if "oversized" in header:
            oversized += header["oversized"]
            continue
        if len(entries) >= MAX_FILES:
            raise ValueError("Document budget exceeded")
        if "failure" in header:
            entries.append({"ticker": ticker, "status": "TRANSFER_FAILED"})
            report["oversized"] = oversized
            save_manifest(directory, report)
            continue
        target = SecResolvedDocument.model_validate_json(json.dumps(header["target"]))
        relative = location(ticker, target)
        key = target.document.accession_number, target.document.filename
        if key in seen:
            raise ValueError("Duplicate document")
        seen.add(key)
        size = target.document.size_bytes
        length = header["length"]
        if not size or not 0 < length <= MAX_HTML:
            raise ValueError("Invalid transfer size")
        body = stream.read(length)
        if len(body) != length:
            raise ValueError("Incomplete transfer")
        result = inspect_html(body, size)
        entry = dict(ticker=ticker, target=header["target"], **result)
        if result["status"] != "REJECTED":
            request = HtmlAdmission.create(body, size, MAX_HTML, 2000000)
            original, receipt = candidate(body, request)
            if receipt != HtmlReceipt.model_validate(result["receipt"]):
                raise ValueError("Inconsistent parser receipt")
            path = directory / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as file:
                file.write(original)
            path.chmod(0o400)
            entry["path"] = str(relative)
        entries.append(entry)
        print(ticker, target.document.document_type, result["status"], flush=True)
        report["oversized"] = oversized
        save_manifest(directory, report)


def save_manifest(directory: Path, report: dict[str, Any]) -> None:
    temp = directory / "manifest.next"
    temp.write_text(json.dumps(report, indent=2) + "\n")
    temp.replace(directory / "manifest.json")


def verify(directory: Path) -> None:
    entries = json.loads((directory / "manifest.json").read_bytes())["entries"]
    paths = set()
    success = 0
    for entry in entries:
        if "path" not in entry:
            continue
        target = SecResolvedDocument.model_validate_json(json.dumps(entry["target"]))
        path = directory / location(entry["ticker"], target)
        if (
            path != directory / entry["path"]
            or path.resolve() != path
            or path in paths
            or path.stat().st_size != target.document.size_bytes
        ):
            raise ValueError("Invalid corpus path or size")
        paths.add(path)
        # Only the offline reader accepts historical v3.3/v3.4 receipts. The size,
        # range and digest constraints are identical. Never rewrite provenance.
        data = entry["receipt"]
        request = data["request"]
        if request["parser"] in {
            "sec-text-v3.3/selectolax-1.0.2",
            "sec-text-v3.4/selectolax-1.0.2",
        }:
            data = {**data, "request": {**request, "parser": PARSER}}
        receipt = HtmlReceipt.model_validate(data)
        if (
            receipt.original_size != path.stat().st_size
            or receipt.request.index_size != receipt.original_size
            or sha256(path.read_bytes()).hexdigest() != receipt.original_sha256
        ):
            raise ValueError("Invalid original")
        success += entry["status"] in ("SUCCESS", "SUCCESS_WITH_WARNINGS")
    print(json.dumps(dict(attempts=len(entries), originals=len(paths), extracted=success)))
    if not 20 <= len(paths) <= len(entries) <= MAX_FILES:
        raise RuntimeError("Incomplete corpus")


def recheck(directory: Path) -> None:
    """Recompute expectations from retained originals, keeping original receipts."""
    verify(directory)
    manifest = directory / "manifest.json"
    baseline = manifest.read_bytes()
    report = json.loads(baseline)
    for entry in report["entries"]:
        if "path" not in entry:
            continue
        body = (directory / entry["path"]).read_bytes()
        result = inspect_html(body, len(body))
        if result["status"] == "REJECTED":
            raise ValueError("Original failed re-admission")
        observed = HtmlReceipt.model_validate(result.pop("receipt"))
        if (
            observed.action != "unchanged"
            or observed.original_sha256 != entry["receipt"]["original_sha256"]
        ):
            raise ValueError("Replay changed the original")
        entry.update(result, extraction_parser=PARSER)
        print(entry["ticker"], entry["status"], entry.get("css_reasons", {}))
    if report == json.loads(baseline):
        return
    with (directory / f"manifest-{sha256(baseline).hexdigest()}.json").open("xb") as backup:
        backup.write(baseline)
    save_manifest(directory, report)


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    group = cli.add_mutually_exclusive_group(required=True)
    group.add_argument("--live", action="store_true")
    group.add_argument("--verify", action="store_true")
    group.add_argument("--recheck", action="store_true")
    args = cli.parse_args()
    if DIRECTORY.resolve() != DIRECTORY:
        raise SystemExit("Unexpected corpus location")
    if args.live:
        if os.environ.get("CI") or (DIRECTORY.exists() and any(DIRECTORY.iterdir())):
            raise SystemExit("Live collection requires a fresh local directory outside CI")
        sample = b"<html><body><p>Visible text</p></body></html>"
        if inspect_html(sample, len(sample))["status"] != "SUCCESS":
            raise RuntimeError("Parser preflight failed")
        DIRECTORY.mkdir(mode=0o700, parents=True, exist_ok=True)
        (DIRECTORY / "collection.started").touch(exist_ok=False)
        producer = subprocess.run(
            [*COMPOSE, "run", "--rm", "--no-deps", "-T", "--pull", "never", "sec-transfer"],
            cwd=ROOT,
            input=b"collect-sec-corpus-v1\n",
            capture_output=True,
            timeout=320,
        )
        collect(DIRECTORY, producer.stdout)
        if producer.returncode:
            raise RuntimeError("Transfer failed. Do not retry automatically")
    if args.recheck:
        recheck(DIRECTORY)
    verify(DIRECTORY)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(type(error).__name__, file=sys.stderr)
        sys.exit(1)
