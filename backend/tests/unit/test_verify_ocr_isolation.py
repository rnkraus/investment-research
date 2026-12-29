"""Unit tests for OCR-isolation verification orchestration."""

import subprocess
from collections.abc import Mapping, Sequence
from uuid import UUID

import pytest

from scripts import verify_ocr_isolation, verify_parser_isolation

RUN_UUID = UUID("12345678-1234-4000-8000-123456789abc")
PROJECT_NAME = "investment-research-ocr-check-12345678"
CREDENTIAL = "synthetic-disposable-credential"
EXPECTED_LABELS = [
    "Build Redis, worker, parser, and OCR images",
    "Start internal Redis, parser, and OCR services",
    "Verify ocr runtime isolation",
    "Verify the reading of page images from the worker",
    "Remove isolated OCR verification project",
]


def ocr_inspection(*networks: str) -> dict[str, object]:
    """Return minimal safe Docker metadata for the isolated OCR service."""

    return {
        "Config": {"User": "65532:65532"},
        "HostConfig": {
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "PortBindings": {},
            "Memory": verify_ocr_isolation.OCR_MEMORY_LIMIT_BYTES,
            "NanoCpus": verify_parser_isolation.PARSER_NANO_CPUS,
            "PidsLimit": verify_parser_isolation.PARSER_PID_LIMIT,
        },
        "Mounts": [],
        "NetworkSettings": {
            "Networks": {f"{PROJECT_NAME}_{name}": {} for name in networks or ("ocr",)}
        },
    }


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, tuple[str, ...]]]:
    """Record every Docker command instead of running it."""

    recorded: list[tuple[str, tuple[str, ...]]] = []

    def record_command(
        label: str,
        command: Sequence[str],
        *,
        environment: Mapping[str, str],
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        del check
        assert environment["COMPOSE_DISABLE_ENV_FILE"] == "1"
        recorded.append((label, tuple(command)))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(verify_ocr_isolation, "find_docker_executable", lambda: "/bin/docker")
    monkeypatch.setattr(verify_ocr_isolation, "uuid4", lambda: RUN_UUID)
    monkeypatch.setattr(verify_ocr_isolation, "generate_disposable_credential", lambda: CREDENTIAL)
    monkeypatch.setattr(verify_ocr_isolation, "run_command", record_command)
    monkeypatch.setattr(verify_parser_isolation, "run_command", record_command)
    monkeypatch.setattr(
        verify_ocr_isolation, "inspect_service", lambda *args, **kwargs: ocr_inspection()
    )
    return recorded


def test_verification_builds_exercises_and_cleans_isolated_project(
    commands: list[tuple[str, tuple[str, ...]]],
) -> None:
    assert verify_ocr_isolation.verify_ocr_isolation() == 0

    assert [label for label, _ in commands] == EXPECTED_LABELS
    assert all(CREDENTIAL not in argument for _, command in commands for argument in command)
    runtime, protocol, cleanup = (command for _, command in commands[2:])
    assert runtime[-3:] == ("redis:6379", "parser:8100", "1.1.1.1:443")
    # The probe runs in the worker service, so its own networks and endpoints count.
    assert "worker" in protocol and "--no-deps" in protocol
    assert cleanup[-3:] == ("down", "--volumes", "--remove-orphans")


def test_verification_rejects_and_removes_a_service_on_another_network(
    commands: list[tuple[str, tuple[str, ...]]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        verify_ocr_isolation,
        "inspect_service",
        lambda *args, **kwargs: ocr_inspection("ocr", "backend"),
    )

    assert verify_ocr_isolation.verify_ocr_isolation() == 1
    assert "ocr has unexpected network membership" in capsys.readouterr().err
    assert [label for label, _ in commands] == [*EXPECTED_LABELS[:2], EXPECTED_LABELS[-1]]


def test_verification_requires_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(verify_ocr_isolation, "find_docker_executable", lambda: None)

    assert verify_ocr_isolation.verify_ocr_isolation() == 127


@pytest.mark.parametrize(
    "probe",
    [
        verify_parser_isolation.SERVICE_RUNTIME_PROBE,
        verify_parser_isolation.WORKER_PROTOCOL_PROBE,
        verify_ocr_isolation.WORKER_OCR_PROBE,
    ],
)
def test_container_probes_are_valid_python(probe: str) -> None:
    compile(probe, "<probe>", "exec")
