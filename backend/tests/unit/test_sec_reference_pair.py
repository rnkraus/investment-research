"""Offline regression controls for the paired measurement protocol."""

import io
import json
import tarfile
from hashlib import sha256
from unittest.mock import call, patch

import pytest

from scripts import verify_sec_pair as runner
from scripts.sec_reference_metrics import passed, validate_candidate
from scripts.sec_reference_pair import original, v3_case


@pytest.mark.parametrize(
    ("source", "status"),
    [
        (b"<p>Private sample 999", "SUCCESS"),
        (b"<p hidden>Private sample", "REVIEW_REQUIRED"),
        (b"<p onclick='x'>Private sample", "FAILED"),
        (b"Private sample\xff", "FAILED"),
    ],
)
def test_v3_aggregate_diagnostics(source: bytes, status: str) -> None:
    case = v3_case(source, control=False)
    stats = validate_candidate(json.dumps([case]).encode(), source)
    assert stats["status"] == status
    assert "Private sample" not in repr(stats)
    assert bool(stats["failure"]) == (status == "FAILED")
    with pytest.raises(ValueError):
        validate_candidate(json.dumps([case]).encode(), source + b"!")
    data = case["diagnostics"]
    assert isinstance(data, dict)
    data["warnings"] = [["Private sample", 1]]
    with pytest.raises(ValueError, match="invalid reasons"):
        validate_candidate(json.dumps([case]).encode(), source)


def test_diagnostics_survive_blocked_reference(capsys: pytest.CaptureFixture[str]) -> None:
    source = b"<style>.x{display:none}</style><p>Private sample"
    payload = json.dumps([v3_case(source, control=False)]).encode()
    with (
        patch.object(runner, "isolated", side_effect=[payload, RuntimeError("browser")]),
        pytest.raises(RuntimeError),
    ):
        runner.compare(len(source).to_bytes(4) + source, framed=True)
    log = capsys.readouterr().out
    assert "Private sample" not in log
    assert json.loads(log)["warnings"] == [["mostly_excluded", 1], ["stylesheet", 1]]


def test_directive_and_css_reasons_survive_browser_stop(capsys: pytest.CaptureFixture[str]) -> None:
    source = (
        b'<meta http-equiv="Content-Type" content="private">'
        b'<p style="font:var(--size) private;text-indent:-2pt">private</p>'
    )
    payload = json.dumps([v3_case(source, control=False)]).encode()
    with (
        patch.object(runner, "isolated", side_effect=[payload, RuntimeError("browser")]),
        pytest.raises(RuntimeError, match="browser"),
    ):
        runner.compare(len(source).to_bytes(4) + source, framed=True)
    log = capsys.readouterr().out
    assert "private" not in log
    stats = json.loads(log)
    assert stats["http_equiv"] == [["content-type", 1]]
    assert stats["css_reasons"] == [["font", 1], ["text-indent", 1]]
    assert stats["warnings"] == [["unsupported_css", 1]]


def test_forged_utf8_head_count_is_rejected() -> None:
    source = b'<meta http-equiv="refresh" content="0"><p>Visible</p>'
    case = v3_case(source, control=False)
    data = case["diagnostics"]
    assert isinstance(data, dict)
    data["utf8_head_meta"] = 1
    with pytest.raises(ValueError, match="inconsistent element counts"):
        validate_candidate(json.dumps([case]).encode(), source)


@pytest.mark.parametrize(
    ("field", "entries"),
    [
        ("http_equiv", [["private", 1]]),
        ("http_equiv", [["refresh", True]]),
        ("http_equiv", [["other", 100000]]),
        ("css_reasons", [["font", 2]]),
        ("css_reasons", [["font", 1], ["font", 1]]),
        ("css_reasons", [["private", 1]]),
        ("css_reasons", []),
    ],
)
def test_reject_inconsistent_element_diagnostics(field: str, entries: list[list[object]]) -> None:
    source = b'<p style="font:var(--size) serif">visible</p>'
    case = v3_case(source, control=False)
    data = case["diagnostics"]
    assert isinstance(data, dict)
    data[field] = entries
    with pytest.raises(ValueError):
        validate_candidate(json.dumps([case]).encode(), source)


def test_no_pass_for_review_or_lost_numbers() -> None:
    row = dict(
        status="SUCCESS",
        narrative={"pass": True},
        tables={"extra": 0},
        narrative_numbers=True,
        table_numbers=True,
    )
    assert passed(row)
    for update in (
        {"status": "REVIEW_REQUIRED"},
        {"status": "FAILED"},
        {"table_numbers": False},
        {"narrative_numbers": False},
        {"tables": {"extra": 1}},
        {"narrative": {"pass": False}},
    ):
        assert not passed({**row, **update})


@pytest.mark.parametrize("exit_code", [0, 1, 2])
def test_live_v3_order_and_stop_without_external_io(
    monkeypatch: pytest.MonkeyPatch, exit_code: int
) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr("sys.argv", ["verify_sec_pair", "--live-v3"])
    row = dict(
        status="SUCCESS",
        narrative={"pass": True, "total": 10},
        tables={"extra": 0},
        narrative_numbers=exit_code != 1,
        table_numbers=True,
    )
    report = dict(metrics=[dict(results=[row])])
    with (
        patch.object(runner, "container", side_effect=[b"", b"frame", b"frame", b"frame"]) as fetch,
        patch.object(runner, "preflight_v3", side_effect=RuntimeError if exit_code == 2 else None),
        patch.object(runner, "compare", return_value=report) as compare,
    ):
        assert runner.main() == exit_code
        if exit_code == 2:
            fetch.assert_not_called()
            return
        names = ["NVDA-10-Q", "NBIS-6-K-EX-99.2", "IREN-8-K-EX-99.1"][: 1 if exit_code else 3]
        assert fetch.call_args_list == [call("sec-transfer", b"check")] + [
            call("sec-transfer", f"pair:{name}".encode()) for name in names
        ]
        assert compare.call_args_list == [call(b"frame", framed=True)] * len(names)


def test_offline_v3_cannot_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr("sys.argv", ["verify_sec_pair", "--check-v3"])
    with patch.object(runner, "container") as fetch, patch.object(runner, "preflight_v3") as check:
        assert runner.main() == 0
        check.assert_called_once()
        fetch.assert_not_called()


def test_delivery_bytes_match_index_after_removing_one_terminal_script() -> None:
    source = b"<html><body><div>Growth</div>\r\n</body></html>"
    size = len(source).to_bytes(4)
    assert original(size + source) == source
    for script in (b'<script src="/x/y"></script>', b'<script src="/abc/d/e"></script>'):
        frame = size + source.replace(b"\r", script + b"\r")
        assert original(frame) == source
        with pytest.raises(ValueError):
            original(frame.replace(script, script + script))
        with pytest.raises(ValueError):
            original(frame.replace(b'src="/', b'src="//'))
        with pytest.raises(ValueError):
            original(frame + b" ")


def test_candidate_binds_character_positions_to_the_original() -> None:
    source = (
        "<p>Café systems earned €4.5 million &amp; grew by 10%</p><p hidden>999</p><p>€4.5</p>"
    ).encode()
    report = v3_case(source, control=False)
    assert report["digest"] == sha256(source).hexdigest()
    rows = report["versions"]
    assert isinstance(rows, list)
    [candidate] = rows
    assert candidate["policy"] == "sec-text-v3"
    assert candidate["blocks"] == [
        dict(start=0, end=46, tag="p", text="Café systems earned €4.5 million & grew by 10%"),
        dict(start=47, end=51, tag="p", text="€4.5"),
    ]
    rejected = v3_case(b"<script>bad</script>", control=False)["versions"]
    assert isinstance(rejected, list)
    assert [row["status"] for row in rejected] == ["FAILED"]


def test_parser_bundle_and_mode_are_restricted() -> None:
    with tarfile.open(fileobj=io.BytesIO(runner.bundle(False))) as archive:
        assert archive.getnames() == ["scripts/__init__.py", "scripts/sec_reference_pair.py"]
    with (
        patch.object(runner, "isolated") as run,
        pytest.raises(ValueError, match="invalid reference mode"),
    ):
        runner.compare(b"check")
    run.assert_not_called()


def test_reject_inconsistent_child_score_and_unexpected_output() -> None:
    score = dict(total=100, matched=94, missing=6, extra=0)
    score["pass"] = True
    row = dict(status="ok", ms=1, peak_kib=1, narrative=score, tables=score)
    results = [dict(row, policy="sec-text-v3")]
    report = dict(
        chromium="153.0.8010.12",
        attempted=0,
        responses=0,
        metrics=[dict(digest=sha256(b"x").hexdigest(), results=results)] * 3,
    )
    for key in ("score", "extra"):
        if key == "extra":
            score["pass"] = False
            results[0]["unexpected"] = "unsafe"
        with (
            patch.object(runner, "isolated", side_effect=[b"x", json.dumps(report).encode()]),
            pytest.raises(ValueError, match=r"invalid score|invalid parser metrics"),
        ):
            runner.compare(b"check-v3")
