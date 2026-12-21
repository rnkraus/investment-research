"""Run one private HTML acceptance in a fresh, disposable Compose project."""

import argparse
import json
import os
import subprocess
from uuid import uuid4

from scripts.docker_secrets import COMPOSE_SECRET_FILES, disposable_compose_secret_environment
from scripts.verify_parser_isolation import (
    REPOSITORY_ROOT,
    build_environment,
    generate_disposable_credential,
)


def corpus_input() -> bytes:
    from scripts.verify_sec_corpus import DIRECTORY
    from scripts.verify_sec_corpus import verify as verify_files

    verify_files(DIRECTORY)
    entries = [
        entry
        for entry in json.loads((DIRECTORY / "manifest.json").read_bytes())["entries"]
        if "path" in entry
    ]
    data = bytearray([len(entries)])
    for entry in entries:
        original = (DIRECTORY / entry["path"]).read_bytes()
        data.extend(len(original).to_bytes(4))
        data.extend(entry["status"].encode("ascii") + b"\n")
        data.extend(original)
    return bytes(data)


def verify(live: bool, *, corpus: bool = False) -> None:
    if corpus and live:
        raise ValueError("Offline corpus only")
    payload = corpus_input() if corpus else None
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
                "--corpus" if corpus else "--live" if live else "--offline",
                probe=True,
            )
        finally:
            run("down", "--volumes", "--remove-orphans")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--offline", action="store_true")
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--corpus", action="store_true")
    args = cli.parse_args()
    verify(args.live, corpus=args.corpus)
