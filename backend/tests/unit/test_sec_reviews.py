"""Offline diagnostic controls using synthetic markup only."""

import json
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from scripts import verify_sec_reviews as reviews
from scripts.verify_sec_corpus import PARSER_IMAGE, inspect_html


def probe(body: bytes) -> dict[str, Any]:
    script = Path(reviews.__file__).with_name("sec_review_child.py").read_text()
    child = subprocess.run(
        [sys.executable, "-B", "-c", script],
        input=body,
        capture_output=True,
        check=True,
        timeout=10,
    )
    assert b"Confidential" not in child.stdout
    report: dict[str, Any] = json.loads(child.stdout)
    assert reviews.checked(report, sha256(body).hexdigest()) == (
        report["status"] == "REVIEW_REQUIRED"
    )
    return report


def test_direct_css_failure_is_distinct_from_local_indent() -> None:
    local = b'<p style="text-indent:-300px">Confidential</p>'
    assert probe(local + b"<p>ordinary</p>")["status"] == "SUCCESS_WITH_WARNINGS"
    assert probe(local)["causes"] == {"no_eligible_blocks": 1}
    combined = probe(
        local + b'<div style="overflow:hidden"><span style="filter:blur(1px)">item</span></div>'
    )
    assert combined["groups"] == {"filter/span/text/geometry/unspaced": 1}
    assert combined["local_blocks"] == 1
    assert combined["causes"] == {"unsupported_css": 1}
    hidden = probe(local + b"<p hidden>Much more text is hidden here.</p>")
    assert hidden["causes"] == {"mostly_excluded": 1}
    assert hidden["groups"] == {}


def test_group_counts_keep_ancestor_geometry_distinct_and_suppress_raw_data() -> None:
    item = b'<p style="filter:blur(1px)">Confidential</p>'
    report = probe(item * 2 + b'<div style="padding-left:1em">' + item + b"</div>")
    assert report["groups"] == {"filter/p/text/plain/unspaced": 2, "filter/p/text/plain/spacing": 1}
    assert report["causes"] == {"unsupported_css": 3}
    for change in (
        {"digest": "wrong"},
        {"groups": {"private": 3}},
        {"local_blocks": True},
        {"causes": {"unsupported_css": 2}},
        {"status": "SUCCESS"},
        {"unexpected": 1},
    ):
        with pytest.raises(ValueError):
            reviews.checked(report | change, report["digest"])


def test_diagnostics_are_offline_and_do_not_mount_the_corpus() -> None:
    with patch("scripts.verify_sec_corpus.subprocess.run") as run:
        run.return_value.stdout = b"{}"
        inspect_html(b"test", 4, review=True)
    command = run.call_args.args[0]
    assert command[command.index("--network") + 1] == "none"
    assert command[command.index("--pull") + 1] == "never"
    assert PARSER_IMAGE in command and "--read-only" in command
    assert not {"--mount", "--volume", "-v", "-e", "--env", "--env-file"}.intersection(command)
    assert run.call_args.kwargs["input"] == b"test"


def test_browser_only_sees_selected_original_after_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(sys, "argv", ["test", "--offline", "--chromium"])
    path = tmp_path / "case.htm"
    path.write_bytes(b"synthetic")
    row = {
        "status": "REVIEW_REQUIRED",
        "narrative": {},
        "tables": {},
        "numeric_diagnostics": ["exact", "exact"],
    }
    with (
        patch.object(
            reviews,
            "diagnose",
            return_value=[("test", path, sha256(path.read_bytes()).hexdigest())],
        ),
        patch.object(reviews, "preflight_v3") as check,
        patch.object(
            reviews, "compare", return_value={"metrics": [{"results": [row]}], "attempted": 0}
        ) as compare,
    ):
        reviews.main()
        check.assert_called_once_with(current_parser=True)
        compare.assert_called_once_with(
            (9).to_bytes(4, "big") + b"synthetic", framed=True, current_parser=True
        )
        path.write_bytes(b"changed")
        with pytest.raises(ValueError, match="changed"):
            reviews.main()
        assert compare.call_count == 1


def test_six_case_replay_checks_wire_output_without_disclosing_text() -> None:
    from scripts.verify_sec_corpus import RECHECK_CHILD

    for markup, status, counts in [
        (b'<div style="text-indent:-9pt"></div>', "SUCCESS_WITH_WARNINGS", (1, 1, 1)),
        (b'<div style="font-size:0.1px"></div>', "REVIEW_REQUIRED", (0, 0, 0)),
    ]:
        body = b'<p>Confidential</p><p style="text-indent:-9pt">excluded</p>' + markup
        child = subprocess.run(
            [sys.executable, "-B", "-c", RECHECK_CHILD],
            input=body,
            capture_output=True,
            check=True,
            timeout=10,
        )
        assert b"Confidential" not in child.stdout
        result = json.loads(child.stdout)
        assert result["digest"] == sha256(body).hexdigest()
        assert result["status"] == status
        assert (result["published"], result["withheld"], result["empty_indents"]) == counts


def test_recheck_cannot_run_chromium_or_full_corpus(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    args = ["test", "--offline", "--recheck-six"]
    monkeypatch.setattr(sys, "argv", args)
    with (
        patch.object(reviews, "diagnose") as all_files,
        patch.object(reviews, "recheck_six") as six,
        patch.object(reviews, "preflight_v3") as chrome,
    ):
        reviews.main()
        args.append("--chromium")
        with pytest.raises(SystemExit):
            reviews.main()
        six.assert_called_once_with()
        all_files.assert_not_called()
        chrome.assert_not_called()
