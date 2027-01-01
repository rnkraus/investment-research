"""Run the complete deterministic backend verification without PostgreSQL."""

import os
import shlex
import subprocess
import sys
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
VERIFICATION_COMMANDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Check Python formatting",
        (sys.executable, "-m", "ruff", "format", "--check", "."),
    ),
    ("Lint Python", (sys.executable, "-m", "ruff", "check", ".")),
    ("Type-check Python", (sys.executable, "-m", "mypy")),
)
UNIT_TESTS = BACKEND_ROOT / "tests" / "unit"
# More processes were not faster on a computer with 18 cores.
MAX_UNIT_TEST_PROCESSES = 6


def run_command(
    label: str,
    command: Sequence[str],
    *,
    working_directory: Path = BACKEND_ROOT,
) -> subprocess.CompletedProcess[bytes]:
    """Run and display one command without invoking a shell."""

    print(f"\n==> {label}", flush=True)
    print(f"$ {shlex.join(command)}", flush=True)
    return subprocess.run(command, cwd=working_directory, check=False)


def split_unit_tests(processes: int) -> list[list[str]]:
    """Give every test file to exactly one process."""

    files = sorted(
        path.relative_to(BACKEND_ROOT).as_posix() for path in UNIT_TESTS.rglob("test_*.py")
    )
    return [part for start in range(processes) if (part := files[start::processes])]


def run_unit_tests() -> int:
    """Run all unit tests in parallel processes. Show the full output only of failed ones."""

    parts = split_unit_tests(min(MAX_UNIT_TEST_PROCESSES, os.process_cpu_count() or 1))
    print(f"\n==> Run backend unit tests\n{len(parts)} processes", flush=True)
    if not parts:
        print("No unit tests found.", flush=True)
        return 1

    def run(files: list[str]) -> subprocess.CompletedProcess[bytes]:
        # The processes would overwrite the shared cache of failed tests.
        command = (sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *files)
        return subprocess.run(
            command,
            cwd=BACKEND_ROOT,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )

    exit_code = 0
    with ThreadPoolExecutor(len(parts)) as pool:
        for number, result in enumerate(pool.map(run, parts), start=1):
            output = result.stdout.decode(errors="replace").strip()
            if result.returncode != 0:
                exit_code = exit_code or result.returncode
                print(output, flush=True)
            else:
                print(f"{number}/{len(parts)}: {output.splitlines()[-1]}", flush=True)
    return exit_code


def verify_backend() -> int:
    """Run deterministic static checks and unit tests, stopping on first failure."""

    for label, command in VERIFICATION_COMMANDS:
        result = run_command(label, command)
        if result.returncode != 0:
            return result.returncode
    return run_unit_tests()


def main() -> int:
    """Run the backend verification command."""

    return verify_backend()


if __name__ == "__main__":
    raise SystemExit(main())
