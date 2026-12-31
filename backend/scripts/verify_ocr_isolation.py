"""Verify the OCR service of ADR-0029 in an isolated Docker Compose project."""

import json
import subprocess
import sys
from collections.abc import Mapping, Sequence
from uuid import uuid4

from scripts.docker_secrets import (
    COMPOSE_SECRET_FILES,
    disposable_compose_secret_environment,
)
from scripts.verify_parser_isolation import (
    COMPOSE_FILE,
    REPOSITORY_ROOT,
    ParserIsolationVerificationError,
    build_environment,
    find_docker_executable,
    generate_disposable_credential,
    inspect_service,
    run_command,
    verify_service_metadata,
    verify_service_runtime,
)

# Its first page is a scanned image without native text.
FIXTURE_PATH = REPOSITORY_ROOT / "fixtures" / "p3_1b" / "scan.pdf"
OCR_MEMORY_LIMIT_BYTES = 1536 * 1024 * 1024
REQUEST_LIMIT_BYTES = 1024 * 1024

# Runs in the real worker service, so it also checks its networks and endpoints.
WORKER_OCR_PROBE = r"""
import os
import zlib
from pathlib import Path
from time import monotonic

from investment_research.infrastructure.parsing.client import HttpDocumentParser
from investment_research.infrastructure.parsing.ocr_client import (
    OCR_REQUEST_TIMEOUT_SECONDS,
    HttpImageReader,
)
from investment_research.infrastructure.parsing.pypdf import PypdfDocumentParser
from investment_research.modules.processing.contracts import M1_PARSER_CONFIG_VERSION
from investment_research.modules.processing.image_reading import DocumentImageReader
from investment_research.modules.processing.page_images import LARGE_SIDE, PageImage
from investment_research.modules.processing.page_view import PNG_SIGNATURE
from investment_research.modules.processing.ports import (
    DocumentParserError,
    ParserLimitExceededError,
    ParserTransportError,
)


def chunk(kind, data):
    checksum = zlib.crc32(kind + data).to_bytes(4, "big")
    return len(data).to_bytes(4, "big") + kind + data + checksum


def png(pixels):
    # One gray byte per pixel. Each row starts with a filter byte.
    size = LARGE_SIDE.to_bytes(4, "big")
    header = chunk(b"IHDR", size + size + bytes((8, 0, 0, 0, 0)))
    return PageImage(
        page_number=1,
        longest_side=LARGE_SIDE,
        width=LARGE_SIDE,
        height=LARGE_SIDE,
        image_png=PNG_SIGNATURE + header + chunk(b"IDAT", pixels) + chunk(b"IEND", b""),
    )


def rows(row):
    return zlib.compress(b"".join(b"\0" + row() for _ in range(LARGE_SIDE)), 1)


original = Path("/scan.pdf").read_bytes()
parser = HttpDocumentParser(
    endpoint_url=os.environ["INVESTMENT_RESEARCH_PARSER_ENDPOINT_URL"],
    parser_version=PypdfDocumentParser().parser_version,
    parser_config_version=M1_PARSER_CONFIG_VERSION,
    timeout_seconds=25,
    max_request_bytes=len(original),
)
ocr = HttpImageReader(
    os.environ["INVESTMENT_RESEARCH_OCR_ENDPOINT_URL"], timeout_seconds=OCR_REQUEST_TIMEOUT_SECONDS
)
documents = DocumentImageReader(parser, ocr, max_pdf_pages=10)


def read_scan():
    page = documents.survey(original).pages[0]
    assert page.page_number == 1
    text = documents.read_page(original, page).text.text
    for expected in ("Valley", "1.5", "12.5"):
        assert expected in text, f"scan text lacks {expected}"


read_scan()
assert not ocr.read(png(rows(lambda: b"\xff" * LARGE_SIDE))).lines

# Damaged and hostile images must end in a known failure before the client gives up.
noise = png(rows(lambda: os.urandom(LARGE_SIDE)))
stripes = png(rows(lambda: b"\x00\xff" * (LARGE_SIDE // 2)))
for name, image in (
    ("damaged", png(b"no image data")),
    ("noise", noise),
    ("stripes", stripes),
):
    started = monotonic()
    try:
        ocr.read(image)
        outcome = "read"
    except (DocumentParserError, ParserLimitExceededError, ParserTransportError) as error:
        outcome = type(error).__name__
    seconds = monotonic() - started
    print(f"{name}: {outcome} after {seconds:.1f} s", flush=True)
    assert seconds < OCR_REQUEST_TIMEOUT_SECONDS
    assert name != "damaged" or outcome != "read"

# None of them may stop the service.
read_scan()
"""


def verify_worker_ocr_protocol(
    compose_command: Sequence[str], *, environment: Mapping[str, str]
) -> None:
    """Read a scanned PDF from the worker through the parser and the OCR service."""

    run_command(
        "Verify the reading of page images from the worker",
        [
            *compose_command,
            "run",
            "--rm",
            "--no-deps",
            "--no-TTY",
            "--volume",
            f"{FIXTURE_PATH}:/scan.pdf:ro",
            "--entrypoint",
            "/app/.venv/bin/python",
            "worker",
            "-c",
            WORKER_OCR_PROBE,
        ],
        environment=environment,
    )


def verify_ocr_isolation() -> int:
    """Build, exercise, and always remove one isolated OCR boundary."""

    if find_docker_executable() is None:
        print("Docker is required for OCR-isolation verification.", file=sys.stderr)
        return 127
    if not FIXTURE_PATH.is_file():
        print("The synthetic scan fixture is unavailable.", file=sys.stderr)
        return 2

    project_name = f"investment-research-ocr-check-{uuid4().hex[:8]}"
    credentials = {name: generate_disposable_credential() for name in COMPOSE_SECRET_FILES}
    compose_command = [
        "docker",
        "compose",
        "--project-name",
        project_name,
        "--file",
        str(COMPOSE_FILE),
        "--profile",
        "image-text",
    ]
    with disposable_compose_secret_environment(credentials) as secret_sources:
        environment = build_environment(secret_sources) | {
            "INVESTMENT_RESEARCH_MAX_UPLOAD_BYTES": str(REQUEST_LIMIT_BYTES)
        }
        exit_code = 0
        try:
            run_command(
                "Build Redis, worker, parser, and OCR images",
                [*compose_command, "build", "redis", "worker", "parser", "ocr"],
                environment=environment,
            )
            run_command(
                "Start internal Redis, parser, and OCR services",
                [*compose_command, "up", "--detach", "--wait", "redis", "parser", "ocr"],
                environment=environment,
            )
            verify_service_metadata(
                inspect_service(compose_command, "ocr", environment=environment),
                service="ocr",
                memory_limit_bytes=OCR_MEMORY_LIMIT_BYTES,
                project_name=project_name,
                credentials=tuple(credentials.values()),
            )
            verify_service_runtime(
                compose_command,
                "ocr",
                unreachable=("redis:6379", "parser:8100", "1.1.1.1:443"),
                environment=environment,
            )
            verify_worker_ocr_protocol(compose_command, environment=environment)
        except (
            json.JSONDecodeError,
            ParserIsolationVerificationError,
            subprocess.CalledProcessError,
        ) as error:
            print(f"OCR-isolation verification failed: {error}", file=sys.stderr)
            exit_code = 1
        finally:
            cleanup = run_command(
                "Remove isolated OCR verification project",
                [*compose_command, "down", "--volumes", "--remove-orphans"],
                environment=environment,
                check=False,
            )
            if cleanup.returncode != 0 and exit_code == 0:
                exit_code = cleanup.returncode
    return exit_code


def main() -> int:
    """Run the standalone OCR-isolation gate."""

    return verify_ocr_isolation()


if __name__ == "__main__":
    raise SystemExit(main())
