"""Unit tests for deterministic backend verification commands."""

import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from scripts import verify_backend, verify_paths


def test_backend_verification_runs_each_check_in_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, tuple[str, ...]]] = []

    def record_command(
        label: str,
        command: Sequence[str],
        *,
        working_directory: Path = verify_backend.BACKEND_ROOT,
    ) -> subprocess.CompletedProcess[bytes]:
        del working_directory
        calls.append((label, tuple(command)))
        return subprocess.CompletedProcess(command, 0)

    def record_unit_tests() -> int:
        calls.append(("unit tests", ()))
        return 0

    monkeypatch.setattr(verify_backend, "run_command", record_command)
    monkeypatch.setattr(verify_backend, "run_unit_tests", record_unit_tests)

    assert verify_backend.verify_backend() == 0
    assert [label for label, _ in calls] == [
        "Check Python formatting",
        "Lint Python",
        "Type-check Python",
        "unit tests",
    ]
    assert calls[0][1] == (sys.executable, "-m", "ruff", "format", "--check", ".")


def test_backend_verification_stops_after_first_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    labels: list[str] = []

    def fail_lint(
        label: str,
        command: Sequence[str],
        *,
        working_directory: Path = verify_backend.BACKEND_ROOT,
    ) -> subprocess.CompletedProcess[bytes]:
        del working_directory
        labels.append(label)
        return subprocess.CompletedProcess(command, 9 if label == "Lint Python" else 0)

    monkeypatch.setattr(verify_backend, "run_command", fail_lint)

    assert verify_backend.verify_backend() == 9
    assert labels == ["Check Python formatting", "Lint Python"]


@pytest.mark.parametrize("processes", [1, 2, 6, 1_000])
def test_every_unit_test_file_runs_exactly_once(processes: int) -> None:
    parts = verify_backend.split_unit_tests(processes)
    files = [file for part in parts for file in part]
    unit = Path(__file__).parent
    expected = {f"tests/unit/{path.relative_to(unit)}" for path in unit.rglob("test_*.py")}
    assert all(parts) and len(parts) <= processes
    assert len(files) == len(set(files))
    assert set(files) == expected


def unit_tests_in(folder: Path, monkeypatch: pytest.MonkeyPatch, contents: dict[str, str]) -> None:
    unit = folder / "tests" / "unit"
    unit.mkdir(parents=True)
    for name, content in contents.items():
        (unit / name).write_text(content, encoding="utf-8")
    monkeypatch.setattr(verify_backend, "BACKEND_ROOT", folder)
    monkeypatch.setattr(verify_backend, "UNIT_TESTS", unit)
    monkeypatch.setattr(verify_backend, "MAX_UNIT_TEST_PROCESSES", 2)
    monkeypatch.setattr(os, "process_cpu_count", lambda: 2)


def test_one_failed_process_fails_the_unit_tests_and_shows_its_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    contents = {
        "test_bad.py": "def test_bad():\n    assert 1 == 2\n",
        "test_good.py": "def test_good():\n    pass\n",
    }
    unit_tests_in(tmp_path, monkeypatch, contents)

    assert verify_backend.run_unit_tests() == 1
    output = capsys.readouterr().out
    assert "test_bad.py::test_bad" in output
    assert "2/2: 1 passed" in output


def test_passing_processes_pass_the_unit_tests(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    good = "def test_good():\n    pass\n"
    unit_tests_in(tmp_path, monkeypatch, {"test_one.py": good, "test_two.py": good})
    assert verify_backend.run_unit_tests() == 0


def test_missing_unit_tests_are_a_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    unit_tests_in(tmp_path, monkeypatch, {})
    assert verify_backend.run_unit_tests() == 1


def test_path_verification_checks_selected_files_and_only_runs_test_modules(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    backend_root = tmp_path / "backend"
    source = backend_root / "src" / "example.py"
    test = backend_root / "tests" / "unit" / "test_example.py"
    helper = backend_root / "tests" / "integration" / "factories.py"
    for path in (source, test, helper):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n", encoding="utf-8")

    calls: list[tuple[str, tuple[str, ...]]] = []

    def record_command(
        label: str,
        command: Sequence[str],
        *,
        working_directory: Path = backend_root,
    ) -> subprocess.CompletedProcess[bytes]:
        del working_directory
        calls.append((label, tuple(command)))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(verify_paths, "BACKEND_ROOT", backend_root)
    monkeypatch.setattr(verify_paths, "run_command", record_command)

    assert (
        verify_paths.verify_paths(
            [
                "src/example.py",
                "tests/unit/test_example.py",
                "tests/integration/factories.py",
                "src/example.py",
            ]
        )
        == 0
    )
    selected_paths = (
        "src/example.py",
        "tests/unit/test_example.py",
        "tests/integration/factories.py",
    )
    assert [label for label, _ in calls] == [
        "Check selected Python formatting",
        "Lint selected Python files",
        "Type-check selected Python files",
        "Run selected backend tests",
    ]
    assert calls[0][1][-3:] == selected_paths
    assert calls[1][1][-3:] == selected_paths
    assert calls[2][1][-3:] == (
        "src",
        "tests/unit/test_example.py",
        "tests/integration/factories.py",
    )
    assert calls[3][1][-1] == "tests/unit/test_example.py"
    assert "tests/integration/factories.py" not in calls[3][1]


@pytest.mark.parametrize(
    "raw_path",
    [
        "missing.py",
        "README.md",
        "../outside.py",
    ],
)
def test_path_verification_rejects_invalid_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    raw_path: str,
) -> None:
    backend_root = tmp_path / "backend"
    backend_root.mkdir()
    (backend_root / "README.md").write_text("not Python\n", encoding="utf-8")
    (tmp_path / "outside.py").write_text("\n", encoding="utf-8")
    monkeypatch.setattr(verify_paths, "BACKEND_ROOT", backend_root)

    assert verify_paths.verify_paths([raw_path]) == 2
