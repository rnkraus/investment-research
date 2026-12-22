"""One preflight or a single paired pass. No mounts, reports or live retries."""

import argparse
import io
import json
import os
import subprocess
import tarfile
from hashlib import sha256
from pathlib import Path
from typing import Any

from scripts.sec_reference_metrics import passed, unique_counts, validate_candidate
from scripts.sec_reference_pair import original

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = [
    "docker",
    "compose",
    "-f",
    "compose.yaml",
    "-f",
    "compose.sec-transfer.yaml",
    "-f",
    "compose.sec-structure.yaml",
    "--profile",
    "sec-transfer",
]


def container(service: str, payload: bytes) -> bytes | None:
    result = subprocess.run(
        [*COMPOSE, "run", "--rm", "--no-deps", "-T", "--pull", "never", service],
        cwd=ROOT,
        input=payload,
        capture_output=True,
        timeout=90,
    )
    if result.returncode == 3 and service == "sec-transfer":
        return None
    if result.returncode:
        raise RuntimeError("container failed")
    return result.stdout


PROFILE = ROOT / "tmp/sec-browser.json"
V3_CASES = ("NVDA-10-Q", "NBIS-6-K-EX-99.2", "IREN-8-K-EX-99.1")
BROWSER = "mcr.microsoft.com/playwright@sha256:" + (
    "eff16c30e6f3f4af0a03fa4b706120d5e9b0891c344a27d64559aff5900a4a27"
)
CORE = ROOT / "node_modules/.pnpm/playwright-core@1.63.0/node_modules/playwright-core"
SCRIPTS = Path(__file__).parent
FILES = ("__init__", "sec_reference_pair")


def bundle(browser: bool) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as archive:
        if browser:
            if json.loads((CORE / "package.json").read_bytes())["version"] != "1.63.0":
                raise ValueError("browser mismatch")
            archive.add(CORE, "node_modules/playwright-core")
            for file in ("sec_reference_score.mjs", "sec_reference_browser.mjs"):
                archive.add(SCRIPTS / file, file)
        else:
            for file in FILES:
                archive.add(SCRIPTS / f"{file}.py", f"scripts/{file}.py")
    return buf.getvalue()


def isolated(
    browser: bool, payload: bytes, synthetic: bool, *, current_parser: bool = False
) -> bytes:
    assets = bundle(browser)
    cmd = [
        "docker",
        "run",
        "--rm",
        "-i",
        "--pull",
        "never",
        "--network",
        "none",
        "--read-only",
        "--security-opt",
        "no-new-privileges",
        "--cap-drop",
        "ALL",
        "--log-driver",
        "none",
        "--cpus",
        "1",
        "--user",
        "pwuser" if browser else "65532:65532",
        "--memory",
        "1g" if browser else "640m",
        "--pids-limit",
        "192" if browser else "64",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,size=256m",
        "--tmpfs",
        "/reference:rw,nosuid,nodev,size=32m,mode=1777",
        "--workdir",
        "/reference",
        "--env",
        "HOME=/tmp",
        "--entrypoint",
        "/bin/sh",
    ]
    if browser:
        if (
            sha256(PROFILE.read_bytes()).hexdigest()
            != "77a7819b7fb3b4001020f4b8bdc66d3ba79090fda9bf93e1c4ffd8c12e724237"
        ):
            raise ValueError("profile mismatch")
        cmd.extend(["--security-opt", f"seccomp={PROFILE}", BROWSER])
        mode = "check-v3" if synthetic else "frame-v3"
        runner = "node sec_reference_browser.mjs " + mode
    else:
        if current_parser:
            from scripts.verify_sec_corpus import PARSER_IMAGE

            cmd.append(PARSER_IMAGE)
        else:
            cmd.append("investment-research-sec-62-check:local")
        runner = "/app/.venv/bin/python -B -m scripts.sec_reference_pair"
        if not synthetic:
            runner += " frame-v3"
    # Only the trusted code bundle reaches tar. The frame stays in the pipe.
    cmd.extend(["-ec", f"head -c {len(assets)} | tar -xf -; exec timeout 22 {runner}"])
    result = subprocess.run(cmd, input=assets + payload, capture_output=True, timeout=30)
    if result.returncode:
        if synthetic:
            for line in result.stderr.decode(errors="replace").splitlines():
                if any(
                    k in line
                    for k in (
                        "Error",
                        "failed",
                        "FATAL",
                        "not found",
                        "denied",
                        "Cannot",
                        "sec_reference_",
                    )
                ):
                    print(line[:180])
        steps = [
            step
            for step in (
                "unsafe",
                "render",
                "partition",
                "score",
                "block_script",
                "block_iframe",
                "block_frame",
                "block_object",
                "block_embed",
                "block_link",
                "block_base",
                "block_svg",
                "block_style",
                "block_form",
                "block_audio",
                "block_video",
                "block_http_equiv",
                "block_css_url",
            )
            if f"reference:{step}".encode() in result.stderr.splitlines()
        ]
        print(
            json.dumps(
                {
                    "child": "browser" if browser else "parser",
                    "exit": result.returncode,
                    "steps": steps,
                }
            ),
            flush=True,
        )
        raise RuntimeError("browser" if browser else "parser")
    return result.stdout


def compare(frame: bytes, *, framed: bool = False, current_parser: bool = False) -> dict[str, Any]:
    synthetic = not framed
    if synthetic and frame != b"check-v3":
        raise ValueError("invalid reference mode")
    if framed:
        source = original(frame)
    pair = isolated(False, frame, synthetic, current_parser=current_parser)
    if not 0 < len(pair) <= 48 * 1024 * 1024:
        raise ValueError("invalid parser response")
    if framed:
        diagnostics = validate_candidate(pair, source)
        print(json.dumps(dict(stage="extraction", **diagnostics)), flush=True)
        if diagnostics["failure"] == "encoding":
            raise ValueError("no valid browser input")
    raw = isolated(True, pair, synthetic)
    if len(raw) > 8192:
        raise ValueError("invalid report")
    report: dict[str, Any] = json.loads(raw, object_pairs_hook=unique_counts)
    if (
        set(report) != {"chromium", "responses", "attempted", "metrics"}
        or report["chromium"] != "153.0.8010.12"
        or type(report["attempted"]) is not int
        or not 0 <= report["attempted"] <= 100000
        or type(report["responses"]) is not int
        or not isinstance(report["metrics"], list)
    ):
        raise ValueError("unexpected browser")
    for item in report["metrics"]:
        if set(item) != {"digest", "results"} or len(item["results"]) != 1:
            raise ValueError("invalid pair")
        [row] = item["results"]
        fields = {"policy", "status", "ms", "peak_kib", "narrative", "tables"}
        if framed:
            fields.update(("narrative_numbers", "table_numbers", "numeric_diagnostics"))
            categories = row["numeric_diagnostics"]
            if (
                not isinstance(categories, list)
                or len(categories) != 2
                or any(
                    category not in ("exact", "boundary", "raised", "both", "unresolved")
                    or (category == "exact") != row[key]
                    for category, key in zip(
                        categories, ("narrative_numbers", "table_numbers"), strict=True
                    )
                )
            ):
                raise ValueError("invalid numeric diagnostics")
            if type(row["narrative_numbers"]) is not bool or type(row["table_numbers"]) is not bool:
                raise ValueError("invalid numeric checks")
        if (
            set(row) != fields
            or row["policy"] != "sec-text-v3"
            or (row["status"] != diagnostics["status"] if framed else row["status"] != "ok")
            or type(row["ms"]) is not int
            or type(row["peak_kib"]) is not int
            or not 0 <= row["ms"] <= 22000
            or not 0 <= row["peak_kib"] <= 640 * 1024
        ):
            raise ValueError("invalid parser metrics")
        for region in ("narrative", "tables"):
            score = row[region]
            if (
                set(score) != {"total", "matched", "missing", "extra", "pass"}
                or any(
                    type(score[k]) is not int or not 0 <= score[k] <= 10000000
                    for k in ("total", "matched", "missing", "extra")
                )
                or score["total"] != score["matched"] + score["missing"]
                or score["pass"]
                is not (
                    score["total"] > 0
                    and score["extra"] == 0
                    and 100 * score["matched"] >= 95 * score["total"]
                )
            ):
                raise ValueError("invalid score")
    if report["responses"] != 0 or len(report["metrics"]) != (3 if synthetic else 1):
        raise ValueError("invalid measurements")
    if not synthetic and report["metrics"][0]["digest"] != sha256(original(frame)).hexdigest():
        raise ValueError("digest mismatch")
    return report


def preflight_v3(*, current_parser: bool = False) -> None:
    control = compare(b"check-v3", current_parser=current_parser)
    print(json.dumps([row["results"] for row in control["metrics"]]), flush=True)
    source = (
        b'<html><head><meta http-equiv="Content-Type" content="text/html; charset=UTF-8"/>'
        b'</head><body><p style="padding-left:12pt;text-indent:-12pt">Revenue: -$999.25</p>'
        b"<p hidden>hidden</p></body></html>"
    )
    frame = len(source).to_bytes(4) + source.replace(
        b"</body>", b'<script src="/x/y"></script></body>'
    )
    report = compare(frame, framed=True, current_parser=current_parser)
    row = report["metrics"][0]["results"][0]
    if (
        not passed(row)
        or row["narrative"]["missing"]
        or row["narrative"]["total"] != len("Revenue:-$999.25")
    ):
        raise ValueError("framed preflight failed")
    print(json.dumps(dict(stage="preflight", chromium=report["chromium"], status="ok")), flush=True)


def main() -> int:
    cli = argparse.ArgumentParser(allow_abbrev=False)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check-v3", action="store_true")
    mode.add_argument("--live-v3", action="store_true")
    args = cli.parse_args()
    if os.environ.get("CI"):
        return 2
    stage = "synthetic"
    try:
        preflight_v3()
        if args.check_v3:
            return 0
        stage = "redis"
        if container("sec-transfer", b"check") != b"":
            return 2
        for name in V3_CASES:
            stage = name
            frame = container("sec-transfer", f"pair:{name}".encode())
            if not frame:
                raise ValueError("missing frame")
            print(json.dumps({"case": name, "received": len(frame) - 4}), flush=True)
            report = compare(frame, framed=True)
            result = report["metrics"][0]["results"][0]
            print(json.dumps(dict(case=name, **report)), flush=True)
            del frame
            if not result["narrative"]["total"]:
                return 2
            if not passed(result):
                return 1
        return 0
    except (
        OSError,
        ValueError,
        RuntimeError,
        subprocess.TimeoutExpired,
        KeyError,
        IndexError,
        TypeError,
    ) as error:
        print(json.dumps(dict(stage=stage, error=type(error).__name__)))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
