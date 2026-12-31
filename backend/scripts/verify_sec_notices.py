"""One local SEC evaluation. Only validated published candidate windows go to Luna."""

import inspect
import json
import os
import subprocess
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path
from typing import Any

from investment_research.modules.processing import html_notice_review as rules
from investment_research.modules.processing.html_notice_review import MAX_BLOCKS, MAX_BYTES
from investment_research.modules.processing.html_sections import SectionBlock
from investment_research.modules.sec.contracts import SecResolvedDocument
from scripts import verify_sec_corpus as c
from scripts.score_sec_notices import score
from scripts.sec_corpus_fetch import EXPANDED, HOLDOUT, HOLDOUT_FILES

# Fixed evaluation aliases only. Production names must be workspace-scoped.
NAMES = dict(
    MCD="McDonald's|McDonald\u2019s",
    PG="Procter & Gamble|P&G",
    COST="Costco",
    CAT="Caterpillar",
    GE="GE Aerospace|General Electric",
    F="Ford Motor|Ford",
    GM="General Motors",
    PFE="Pfizer",
    JNJ="Johnson & Johnson|J&J",
    CVX="Chevron",
    IBM="IBM|International Business Machines",
    QCOM="Qualcomm",
    HD="The Home Depot|Home Depot",
    AMD="Advanced Micro Devices",
    GOOGL="Alphabet|Google",
    ORCL="Oracle",
    AVGO="Broadcom",
    META="Meta",
    DIS="Disney|The Walt Disney",
    CRM="Salesforce",
    TSM="TSMC|Taiwan Semiconductor",
    ASML="ASML",
    WMT="Walmart",
    MSFT="Microsoft",
    TXN="Texas Instruments",
    MU="Micron",
    AMZN="Amazon",
    ADBE="Adobe",
    TSLA="Tesla",
    NFLX="Netflix",
    PEP="PepsiCo",
    IREN="Iris Energy",
    BA="Boeing|The Boeing",
    KO="Coca-Cola|The Coca-Cola",
    AAPL="Apple",
    NKE="Nike",
    INTC="Intel",
    CSCO="Cisco",
    NVDA="NVIDIA",
    NBIS="Nebius",
)


def code(ticker: str, form: str = "8-K", kind: str = "EX-99.1") -> str:
    aliases = [*NAMES[ticker].split("|"), ticker]
    return (
        c.SECTION_BASE
        + inspect.getsource(rules).replace(
            "from .html_sections", "from investment_research.modules.processing.html_sections"
        )
        + f"aliases={aliases!r}\nform={form!r}\nkind={kind!r}\n"
        + """
meta = NoticeMetadata(form, kind, len(inputs), aliases[-1], tuple(aliases[:-1]))
window = candidates(inputs, aliases, metadata=meta)
print(json.dumps(dict(rows=json.loads(window.payload()),review=int(not blocks),
    missing=window.omitted_hits,
    layout=[[b.ordinal,len(b.text),len(b.text.split()),b.kind,b.cell,int(b.continues_paragraph),
             sections.get(b.ordinal)] for b in blocks])))
"""
    )


def api_script() -> str:
    """Bundle only trusted local code for an unchanged API image."""
    source = Path(__file__).with_name("sec_notice_luna.py").read_text()
    from investment_research.infrastructure.generation.sec_notice import PROMPT

    schema = (
        "from typing import Literal\nfrom pydantic import BaseModel, ConfigDict, Field\n"
        f"MAX_BLOCKS={MAX_BLOCKS}\nMAX_BYTES={MAX_BYTES}\nMODEL={rules.MODEL!r}\nPROFILE={rules.PROFILE!r}\n"
        + inspect.getsource(rules.Choice)
        + inspect.getsource(rules.Ranking)
    )
    start = source.index("from investment_research.modules.processing.html_notice_review import")
    end = source.index("from investment_research.modules.research.contracts")
    return (source[:start] + schema + source[end:]).replace(
        "from investment_research.infrastructure.generation.sec_notice import PROMPT",
        f"PROMPT = {PROMPT!r}",
    )


def metadata(ticker: str, form: str, kind: str, report: dict[str, Any]) -> dict[str, Any]:
    layout = {b[0]: b for b in report["layout"]}
    meta = rules.NoticeMetadata(form, kind, len(layout), ticker, tuple(NAMES[ticker].split("|")))
    blocks = [
        SectionBlock(row["case"], row["text"], layout[row["case"]][3], False)
        for row in report["rows"]
    ]
    result: dict[str, Any] = json.loads(meta.serialize(blocks))
    if len(json.dumps(result, ensure_ascii=False).encode()) > MAX_BYTES:
        raise ValueError("Metadata payload too large")
    return result


def transfer_preflight() -> list[str]:
    """Discover Compose without depending on the user's Docker configuration."""
    for command in (["docker", "compose"], ["docker-compose"]):
        try:
            result = subprocess.run([*command, "version"], capture_output=True, timeout=15)
        except FileNotFoundError:
            continue
        if result.returncode == 0:
            break
    else:
        raise SystemExit("Docker Compose unavailable. No SEC request started.")
    image = subprocess.run(
        [
            "docker",
            "image",
            "inspect",
            "investment-research-sec-corpus:local",
            "--format",
            "{{.Id}}",
        ],
        capture_output=True,
        timeout=15,
    )
    if image.returncode:
        raise SystemExit(
            "Local SEC corpus image or Docker daemon unavailable. No SEC request started."
        )
    return [*command, *c.COMPOSE[2:]]


def reserve_holdout(directory: Path, *, recover: bool) -> None:
    """Explicit one-time recovery of the original empty Compose startup failure."""
    if directory.resolve() != directory:
        raise SystemExit("Invalid holdout path")
    if recover:
        marker = directory / "collection.started"
        if (
            not directory.is_dir()
            or set(directory.iterdir()) != {marker}
            or marker.is_symlink()
            or not marker.is_file()
            or marker.stat().st_size
        ):
            raise SystemExit("Recovery requires only the original empty start marker")
    else:
        if directory.exists():
            raise SystemExit("Holdout already started")
        directory.mkdir(mode=0o700, parents=True)
    (directory / "transfer.started").touch(exist_ok=False)


def collect_holdout(compose: list[str], *, recover: bool) -> list[dict[str, Any]]:
    directory = c.HOLDOUT_DIRECTORY
    old = set()
    for d in (c.DIRECTORY, c.EXPANDED_DIRECTORY):
        c.verify(d)
        for e in json.loads((d / "manifest.json").read_bytes())["entries"]:
            if e["ticker"] in HOLDOUT or (
                "target" in e
                and int(e["target"]["filing"]["cik"]) in {EXPANDED[t][0] for t in HOLDOUT}
            ):
                raise ValueError("Overlapping issuer")
            if "path" in e:
                old.add(e["receipt"]["original_sha256"])
    if len(old) != 69:
        raise ValueError("Expected 69 calibration originals")
    sample = b"<html><body><p>Safe harbor</p></body></html>"
    if (
        c.inspect_html(sample, len(sample))["status"] != "SUCCESS"
        or not c.inspect_html(sample, len(sample), notice_ticker="MCD")["rows"]
    ):
        raise RuntimeError("Parser preflight failed")
    reserve_holdout(directory, recover=recover)
    producer = subprocess.run(
        [*compose, "run", "--rm", "--no-deps", "-T", "--pull", "never", "sec-transfer"],
        cwd=c.ROOT,
        input=b"collect-sec-holdout-v2\n",
        capture_output=True,
        timeout=320,
    )
    c.collect(directory, producer.stdout)
    if producer.returncode:
        reason = "collector"
        for token, category in (
            (b"permission denied", "permissions"),
            (b"no such image", "missing image"),
            (b"unknown shorthand flag", "Compose CLI"),
            (b"no such network", "network"),
            (b"invalid mount", "mount"),
            (b"modulenotfounderror", "image dependencies"),
        ):
            if token in producer.stderr.lower():
                reason = category
                break
        raise RuntimeError(
            f"Transfer failed ({reason}, exit {producer.returncode}). Do not retry automatically"
        )
    c.verify(directory)
    sample_entries = [
        e for e in json.loads((directory / "manifest.json").read_bytes())["entries"] if "path" in e
    ]
    for e in sample_entries:
        digest = e["receipt"]["original_sha256"]
        if digest in old or e["target"]["filing"]["form"] not in ("10-Q", "8-K"):
            raise ValueError("Invalid holdout original")
        old.add(digest)
    return sample_entries


def main() -> None:
    os.environ["DOCKER_CONFIG"] = "/var/empty"
    args = ["--holdout", "--live"]
    recover = sys.argv[1:] == [*args, "--recover-empty-start"]
    if (sys.argv[1:] != args and not recover) or os.environ.get("CI"):
        raise SystemExit(2)
    compose = transfer_preflight()
    script = api_script()
    out = c.ROOT / "local-docs" / "sec-9-2-holdout-v2"
    if out.resolve() != out:
        raise ValueError("Invalid output path")
    if out.exists():
        raise SystemExit("Review already started")
    total: Counter[str] = Counter()
    with subprocess.Popen(
        [
            "docker",
            "exec",
            "-i",
            "investment-research-m0-0-api-1",
            "/app/.venv/bin/python",
            "-u",
            "-c",
            script,
            "--live",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as proc:
        assert proc.stdout is not None and proc.stdin is not None
        stream = proc.stdout
        send = proc.stdin

        def read() -> str:
            line: str = stream.readline().strip()
            if line in {
                "BUDGET_STOP",
                "ValueError",
                "IntegrityError",
                "RuntimeError",
                "AttributeError",
            }:
                raise RuntimeError(line)
            if not line:
                raise RuntimeError("API stopped")
            return line

        if read() != "READY":
            raise RuntimeError("API not ready")
        entries = collect_holdout(compose, recover=recover)
        d = c.HOLDOUT_DIRECTORY
        out.mkdir(mode=0o700, parents=True)
        for index, e in enumerate(entries, 1):
            target = SecResolvedDocument.model_validate_json(json.dumps(e["target"]))
            path = d / c.location(e["ticker"], target, expanded=True)
            if path.resolve() != path:
                raise ValueError("Path")
            body = path.read_bytes()
            digest = sha256(body).hexdigest()
            if digest != e["receipt"]["original_sha256"]:
                raise ValueError("Digest")
            report = c.inspect_html(
                body,
                len(body),
                notice_ticker=e["ticker"],
                notice_types=(target.filing.form, target.document.document_type),
            )

            rows = report["rows"]
            if len(rows) > MAX_BLOCKS or any(
                set(r) != {"case", "text"}
                or type(r["case"]) is not int
                or not isinstance(r["text"], str)
                or not 1 <= len(r["text"]) <= 4000
                for r in rows
            ):
                raise ValueError("Invalid candidate rows")
            if report["review"] and rows:
                raise ValueError("Review-only candidates")
            report.update(
                digest=digest,
                ticker=e["ticker"],
                form=target.document.document_type,
                filing=target.filing.form,
                profile=rules.PROFILE,
            )
            payload = metadata(
                e["ticker"], target.filing.form, target.document.document_type, report
            )
            with (out / f"blind-{index:02}.json").open("x") as f:
                json.dump(payload, f)
            if rows:
                print(json.dumps(dict(digest=digest, input=payload)), file=send, flush=True)
                report["answer"] = json.loads(read())
            total.update(score(report))
            with (out / f"{index:02}.json").open("x") as f:
                json.dump(report, f)
            (out / "progress.json").write_text(json.dumps(total, sort_keys=True))
            print(
                index,
                f"/{len(entries)}",
                total["calls"],
                "calls",
                total["micro_usd"],
                "micro-USD",
                flush=True,
            )
        print(json.dumps(total, sort_keys=True))
        if (
            total["documents"] > HOLDOUT_FILES
            or total["guarded_empty"]
            or total["omitted_hits"]
            or total["about_guarded"]
        ):
            raise SystemExit("Incomplete coverage")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError:
        raise SystemExit("Isolated parser failed") from None
