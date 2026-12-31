"""Check the hostile PDF fixtures and the scoring without a native parser."""

import subprocess
from typing import Any

import pytest

from scripts import pdf_failure_trial as trial
from scripts import pdf_text_probe as probe
from scripts.pdf_failure_fixtures import CASES, TEXT, VALID, Case

OK = {"outcome": "ok", "text_sha256": trial.digest(TEXT)}
CRASH = {"outcome": "crash", "exit": -11}


@pytest.mark.parametrize("name", CASES)
def test_current_parser_meets_every_fixture_expectation(name: str) -> None:
    case = CASES[name]
    report = probe.measure(case.build(), "pypdf")
    assert trial.problem(case, report, OK) is None


@pytest.mark.parametrize(
    ("expected", "report", "control", "problem"),
    [
        ("text", OK, OK, None),
        ("text", {"outcome": "native_read_failure"}, OK, "text_not_read"),
        ("text", {"outcome": "ok", "text_sha256": trial.digest("")}, OK, "text_not_read"),
        ("reject", {"outcome": "native_read_failure"}, OK, None),
        ("reject", OK, OK, "not_rejected"),
        ("reject", CRASH, OK, "not_rejected"),
        ("bounded", CRASH, OK, None),
        ("bounded", {"outcome": "timeout"}, OK, None),
        ("bounded", {"outcome": "ok", "text_sha256": trial.digest("x")}, OK, "wrong_text"),
        ("bounded", CRASH, CRASH, "no_recovery"),
    ],
)
def test_requirements(expected: Any, report: Any, control: Any, problem: str | None) -> None:
    assert trial.problem(Case(expected, lambda: b""), report, control) == problem


def test_parent_survives_a_rejected_case_and_reads_the_control() -> None:
    data = b"%d\n" % len(VALID) + VALID + CASES["encrypted_user"].build()
    report, control = probe.contain_pair(data, "pypdf")
    assert report["outcome"] == "parser_rejected"
    assert trial.reads(control, TEXT)


@pytest.mark.parametrize("ending", ["crash", "timeout"])
def test_child_that_dies_is_reported(ending: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def child(command: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        if ending == "timeout":
            raise subprocess.TimeoutExpired(command, 20)
        return subprocess.CompletedProcess(command, -11, b"")

    monkeypatch.setattr("scripts.pdf_text_probe.subprocess.run", child)
    assert probe.contain(b"", "v3")["outcome"] == ending


def test_report_separates_crashes_from_a_lost_parent(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(_: str, body: bytes, engine: str) -> tuple[Any, Any]:
        if engine == "pypdf":
            return probe.measure(body, "pypdf"), dict(OK)
        if body == CASES["recursive_form"].build():
            return {**CRASH, "peak_mib": 400.0}, dict(OK)
        if body == CASES["cyclic_pages"].build():
            raise subprocess.CalledProcessError(137, "docker")
        return probe.measure(body, "pypdf"), dict(OK)

    monkeypatch.setattr(trial, "run", run)
    result = trial.synthetic("image")
    assert result["problems"] == {"cyclic_pages:v3": "parent_lost"}
    assert result["v3_crash_or_timeout"] == ["recursive_form"]
    assert result["v3_above_child_limit"] == ["recursive_form"]
