"""Exercise the discard-only CLI without networking, storage or real configuration."""

import json
from dataclasses import replace
from unittest.mock import Mock

import pytest

from investment_research.infrastructure import sec, sec_download
from scripts import sec_import_probe as offline
from scripts import verify_sec_transfer as probe
from tests.unit.test_sec_retries import Scenario

BODY = b"<html>test</html>"
LETTER = offline.ROOT + "letter.htm"


class HtmlEdgar(offline.OfflineEdgar):
    def __init__(self, status: int = 200) -> None:
        super().__init__(BODY)
        self.status = status

    def _reply(self, path: str) -> tuple[int, str, bytes]:
        if path in (offline.HTML, LETTER):
            return self.status, "text/html", BODY
        status, media, body = super()._reply(path)
        if self.calls[offline.SUBMISSIONS] == 1:
            body = body.replace(b"6-K", b"10-Q")
        return status, media, body.replace(b"letter.pdf", b"letter.htm")


def simulate(monkeypatch: pytest.MonkeyPatch, edgar: HtmlEdgar) -> Scenario:
    scenario = Scenario(monkeypatch)
    monkeypatch.setattr(sec, "HTTPSConnection", edgar.connection)
    monkeypatch.setattr(sec_download, "monotonic", lambda: scenario.now)
    monkeypatch.setattr(probe, "monotonic", lambda: scenario.now)
    monkeypatch.setattr(probe, "CASES", tuple(replace(c, cik=offline.CIK) for c in probe.CASES))
    return scenario


def test_discard_both_originals_with_fresh_metadata(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    edgar = HtmlEdgar()
    scenario = simulate(monkeypatch, edgar)
    assert probe.run(offline.CLIENT, scenario.redis) == 0
    assert edgar.calls == {offline.SUBMISSIONS: 2, offline.INDEX: 2, offline.HTML: 1, LETTER: 1}
    edgar.verify_closed()
    scenario.issuer.assert_not_called()
    output = capsys.readouterr().out
    assert BODY.decode() not in output and offline.CLIENT.contact_email not in output
    reports = [json.loads(line) for line in output.splitlines()]
    assert [r["sequence"] for r in reports] == [1, 2]
    for report in reports:
        assert report["status"] == "ok" and report["http_status"] == 200
        assert report["media_type"] == "text/html"
        assert report["index_bytes"] == report["body_bytes"] == report["charged_bytes"] == len(BODY)
        assert report["elapsed_ms"] == report["transfer_ms"] == 0


@pytest.mark.parametrize("status", [403, 429])
def test_denial_stops_before_second_issuer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], status: int
) -> None:
    edgar = HtmlEdgar(status)
    scenario = simulate(monkeypatch, edgar)
    assert probe.run(offline.CLIENT, scenario.redis) == 2
    assert edgar.calls == {offline.SUBMISSIONS: 1, offline.INDEX: 1, offline.HTML: 1}
    edgar.verify_closed()
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "stopped" and report["http_status"] == status


def test_missing_exhibit_never_downloads_cover(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    edgar = HtmlEdgar()
    scenario = simulate(monkeypatch, edgar)
    monkeypatch.setattr(probe, "CASES", (replace(probe.CASES[0], kind="EX-99.1"),))
    assert probe.run(offline.CLIENT, scenario.redis) == 1
    assert edgar.calls == {offline.SUBMISSIONS: 1, offline.INDEX: 1}
    assert "no_verified_candidate" in capsys.readouterr().out


@pytest.mark.parametrize("args", [[], ["--li"], ["--live", "--url", "invalid"], ["--live"]])
def test_cli_requires_explicit_opt_in_outside_ci(
    monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    settings = Mock(side_effect=AssertionError("unexpected configuration access"))
    monkeypatch.setattr(probe, "load_sec_client_settings", settings)
    monkeypatch.setenv("CI", "true" if args == ["--live"] else "")
    with pytest.raises(SystemExit) as exc:
        probe.main(args)
    assert exc.value.code == 2
    settings.assert_not_called()


SCRIPT = b'<script type="text/javascript" src="/abc/' + b"x" * 67 + b'"></script>'


@pytest.mark.parametrize(
    ("prefix", "tag", "gap", "extra", "header", "explained"),
    [
        (b"", SCRIPT, b"", b"", True, True),
        (b"", b'<script src="/abc/long_path-123"></script>', b" \r\n", b"", False, True),
        (b"", SCRIPT, b"", b"\n", True, False),
        (SCRIPT + b"x" * 5000, SCRIPT, b"", b"", True, False),
        (b"", b'<script src="/viewer/Show.js"></script>', b"", b"", True, False),
        (b"", b'<script src="//other/domain"></script>', b"", b"", True, False),
        (b"", b'<script src="/abc/test">content</script>', b"", b"", True, False),
        (b"", b"x" * 119, b"", b"", True, False),
        (b"", SCRIPT + b"extra", b"", b"", True, False),
    ],
)
def test_measure_size_without_exposing_markup(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    prefix: bytes,
    tag: bytes,
    gap: bytes,
    extra: bytes,
    header: bool,
    explained: bool,
) -> None:
    assert len(SCRIPT) == 119
    end = b"</BODY>\n</html>\n</TEXT>\n</DOCUMENT>\n"
    start = b"<html><body>private" + prefix
    original = start + gap + end
    received = start + tag + gap + extra + end

    class Sample(HtmlEdgar):
        def _reply(self, path: str) -> tuple[int, str, bytes]:
            code, media, body = super()._reply(path)
            if path in (offline.HTML, LETTER):
                if header:
                    media += "\r\nX-Akamai-Transformed: private-header"
                return code, media, received
            if path == offline.INDEX:
                body = body.replace(b">17<", f">{len(original)}<".encode())
            return code, media, body

    edgar = Sample()
    scenario = simulate(monkeypatch, edgar)
    monkeypatch.setattr(sec_download, "_CHUNK", 5)
    assert probe.run(offline.CLIENT, scenario.redis, inspect_size=True) == int(not explained)
    edgar.verify_closed()
    output = capsys.readouterr().out
    assert "private" not in output and "/abc/" not in output and "<" not in output
    reports = [json.loads(line) for line in output.splitlines()]
    assert len(reports) == 2
    for report in reports:
        assert report["status"] == ("explained" if explained else "unexplained")
        assert report["akamai_transformed_header"] is header
        assert report["adjusted_size_matches"] is explained
        assert report["body_bytes"] == report["charged_bytes"] == len(received)
        assert report["delta_bytes"] == len(received) - len(original)
        if explained:
            assert report["script_markers"] == 1
            assert report["suffix_script_bytes"] == len(tag)
            assert report["following_whitespace_bytes"] == len(gap)
            assert report["adjusted_bytes"] == len(original)
        if prefix:
            assert report["script_markers"] == 2
            assert report["adjusted_bytes"] is None
