"""Run one private HTML acceptance in a fresh, disposable Compose project."""

import argparse
import json
import os
import subprocess
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from scripts.docker_secrets import COMPOSE_SECRET_FILES, disposable_compose_secret_environment
from scripts.verify_parser_isolation import (
    REPOSITORY_ROOT,
    build_environment,
    generate_disposable_credential,
)


def corpus_input(*, research: bool = False) -> bytes:
    from scripts.verify_sec_corpus import DIRECTORY
    from scripts.verify_sec_corpus import verify as verify_files

    verify_files(DIRECTORY)
    entries = [
        entry
        for entry in json.loads((DIRECTORY / "manifest.json").read_bytes())["entries"]
        if "path" in entry
    ]
    digest = sha256()
    data = bytearray([len(entries)])
    for entry in entries:
        original = (DIRECTORY / entry["path"]).read_bytes()
        digest.update(sha256(original).digest())
        data.extend(len(original).to_bytes(4))
        # Rechecks update the extraction version but preserve the admission receipt.
        version = entry.get("extraction_parser", entry["receipt"]["request"]["parser"])
        data.extend(json.dumps([version, entry["status"]]).encode("ascii") + b"\n")
        data.extend(original)
    if research:
        from scripts.sec_research_probe import CORPUS

        if len(entries) != 24 or digest.hexdigest() != CORPUS:
            raise ValueError("Unexpected 7.12 corpus or document order")
    return bytes(data)


def notice_acceptance(command: list[str], env: dict[str, str], overlay: bytes) -> None:
    """Reserve monthly capacity before starting the one disposable SEC probe."""
    budget = Path(__file__).with_name("sec_notice_budget.py").read_text()
    with subprocess.Popen(
        [
            "docker",
            "exec",
            "-i",
            "investment-research-m0-0-api-1",
            "/app/.venv/bin/python",
            "-u",
            "-c",
            budget,
            "--notice-live",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as ledger:
        assert ledger.stdout is not None and ledger.stdin is not None
        if ledger.stdout.readline().strip() != b"RESERVED":
            raise RuntimeError("No acceptance reservation. No SEC transfer started.")
        try:
            result = subprocess.run(
                command,
                cwd=REPOSITORY_ROOT,
                env=env,
                input=overlay,
                stdout=subprocess.PIPE,
                timeout=360,
            )
            location = "unknown"
            for line in result.stdout.splitlines():
                if line.startswith(b'{"failure":'):
                    frames = json.loads(line).get("lines")
                    if isinstance(frames, list) and all(
                        type(n) is int and 0 < n < 10000 for n in frames
                    ):
                        location = ",".join(map(str, frames[-5:]))
            if result.returncode:
                print("SEC probe lines", location)
            for line in result.stdout.splitlines():
                if line.startswith(b'{"notice_usage":'):
                    counts = json.loads(line)["notice_usage"]
                    if set(counts) != {"input_units", "output_units"} or any(
                        type(n) is not int or n < 0 for n in counts.values()
                    ):
                        raise RuntimeError("Invalid notice usage")
                    ledger.stdin.write(json.dumps(counts).encode() + b"\n")
                    ledger.stdin.flush()
                    cost = int(ledger.stdout.readline())
                    if ledger.wait(timeout=30) != 0 or not 0 < cost <= 10000:
                        raise RuntimeError("Notice accounting failed")
                    print("Notice cost (micro-USD)", cost)
                    break
            else:
                raise RuntimeError(
                    f"No notice receipt, probe lines {location}. Do not retry the live probe."
                )
            result.check_returncode()
            final = json.loads(result.stdout.splitlines()[-1])
            if not final["purged"] or not final["chunks"]:
                raise RuntimeError("Incomplete SEC acceptance")
            print(json.dumps({k: final[k] for k in ("blocks", "chunks", "withheld", "purged")}))
        finally:
            ledger.stdin.close()


def verify(
    live: bool,
    *,
    corpus: bool = False,
    research: bool = False,
    references: bool = False,
    notices: bool = False,
) -> None:
    if references and research:
        raise ValueError("Choose one research evaluation")
    mode = "--corpus" if corpus else "--live" if live else "--offline"
    if notices:
        if not live or corpus or research or references:
            raise ValueError("Dedicated live notice check required")
        mode = "--notice-live"
    if research or references:
        mode = "--references" if references else "--research"
        if os.environ.get("CI"):
            raise SystemExit("Local SEC research evaluation is disabled in CI")
        corpus = True
    if corpus and live:
        raise ValueError("Offline corpus only")
    payload = corpus_input(research=research or references) if corpus else None
    if live and os.environ.get("CI"):
        raise SystemExit("Live SEC verification is disabled in CI")
    suffix = uuid4().hex[:12]
    compose = [
        "docker",
        "compose",
        "--progress",
        "quiet",
        "-p",
        "sec-html-check-" + suffix,
        "-f",
        "compose.yaml",
    ]
    credentials = {name: generate_disposable_credential() for name in COMPOSE_SECRET_FILES}
    with disposable_compose_secret_environment(credentials) as sources:
        env = build_environment(sources) | {
            "POSTGRES_DB": "sec_html_" + suffix,
            "INVESTMENT_RESEARCH_S3_BUCKET": "sec-html-" + suffix,
            "INVESTMENT_RESEARCH_MAX_UPLOAD_BYTES": "4194304",
            "INVESTMENT_RESEARCH_MAX_EXTRACTED_CHARACTERS": "2000000",
            "INVESTMENT_RESEARCH_PROCESSING_TIMEOUT_SECONDS": "30",
            "INVESTMENT_RESEARCH_S3_REGION_NAME": "us-east-1",
        }

        def run(*args: str, probe: bool = False) -> None:
            options = compose.copy()
            config = env.copy()
            overlay = None
            if not corpus and (probe or args[0] == "down"):
                # Only this one-shot worker can reach EDGAR. Contact interpolation
                # is left to Compose. Database and storage secrets are disposable.
                contact = "INVESTMENT_RESEARCH_SEC_CONTACT_EMAIL"
                if live and probe:
                    config.pop("COMPOSE_DISABLE_ENV_FILE")
                else:
                    config[contact] = ""
                options.extend(["-f", "-"])
                overlay = json.dumps(
                    {
                        "services": {
                            "worker": {
                                "networks": ["sec-egress"],
                                "environment": {
                                    contact: "${" + contact + ":-}",
                                    "CI": "${CI:-}",
                                },
                            }
                        },
                        "networks": {"sec-egress": {"internal": not live}},
                    }
                )
            if probe and notices:
                assert overlay
                document = json.loads(overlay)
                key = "openai_sec_notice_api_key"
                document["secrets"] = {
                    key: {
                        "file": "${INVESTMENT_RESEARCH_OPENAI_SEC_NOTICE_API_KEY_SECRET_FILE:"
                        "-.secrets/openai_sec_notice_api_key}"
                    }
                }
                worker = document["services"]["worker"]
                worker["secrets"] = [key]
                worker["environment"]["INVESTMENT_RESEARCH_OPENAI_SEC_NOTICE_API_KEY_FILE"] = (
                    "/run/secrets/" + key
                )
                worker["logging"] = {"driver": "none"}
                notice_acceptance([*options, *args], config, json.dumps(document).encode())
                return
            print("SEC HTML check", *args[:2], args[-1], flush=True)
            subprocess.run(
                [*options, *args],
                cwd=REPOSITORY_ROOT,
                env=config,
                input=payload if probe and corpus else overlay.encode() if overlay else None,
                check=True,
                timeout=360,
                stdout=None if probe else subprocess.DEVNULL,
            )

        once = ["run", "--rm", "--no-deps", "-T"]
        try:
            run("--profile", "tools", "build", "worker", "migration", "seed", "seaweedfs-bootstrap")
            run("up", "--wait", "--build", "postgres", "redis", "parser", "seaweedfs-s3")
            for service in ("migration", "seed", "seaweedfs-bootstrap"):
                run(*once, service)
            mounts = []
            for name in (
                "sec_import_probe.py",
                "sec_html_import_probe.py",
                "compare_sec_chunks.py",
                "sec_research_probe.py",
            ):
                mounts.extend(["-v", f"./backend/scripts/{name}:/app/scripts/{name}:ro"])
            run(
                *once,
                *mounts,
                "-e",
                "INVESTMENT_RESEARCH_ENVIRONMENT=test",
                "-e",
                "INVESTMENT_RESEARCH_PROCESSING_PROFILE=m0-regression",
                "--entrypoint",
                "/app/.venv/bin/python",
                "worker",
                "-m",
                "scripts.sec_html_import_probe",
                mode,
                probe=True,
            )
        finally:
            run("down", "--volumes", "--remove-orphans")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--offline", action="store_true")
    mode.add_argument("--notice-live", action="store_true")
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--corpus", action="store_true")
    mode.add_argument("--research", action="store_true")
    mode.add_argument("--references", action="store_true")
    args = cli.parse_args()
    verify(
        args.live or args.notice_live,
        notices=args.notice_live,
        corpus=args.corpus,
        research=args.research,
        references=args.references,
    )
