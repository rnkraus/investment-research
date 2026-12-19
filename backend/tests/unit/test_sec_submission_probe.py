"""Offline byte comparison of independently streamed SEC responses."""

import json
from hashlib import sha256
from unittest.mock import Mock

import pytest

from investment_research.infrastructure import sec_download
from scripts import sec_import_probe as offline
from scripts import verify_sec_transfer as probe
from tests.unit.test_sec_transfer_probe import SCRIPT, HtmlEdgar, simulate

TXT = offline.ROOT + offline.ACCESSION + ".txt"
START = (
    f"<SEC-DOCUMENT>{offline.ACCESSION}.txt : 20260301\n<SEC-HEADER>test\n</SEC-HEADER>\n".encode()
)
END = b"</SEC-DOCUMENT>\n"
DOC = (
    b"<DOCUMENT>\n<TYPE>10-Q\n<SEQUENCE>1\n<FILENAME>report.htm\n<DESCRIPTION>Report\n<TEXT>\n"
    b"<html><body>private" + b"x" * 8000 + b"\r\n</body></html>\n</TEXT>\n</DOCUMENT>\n"
)
SIBLING = DOC.replace(b"report.htm", b"other.htm").replace(b"<SEQUENCE>1", b"<SEQUENCE>2")
DIRECT = DOC.replace(b"\r\n", SCRIPT + b"\r\n")


class Filing(HtmlEdgar):
    index_size = len(DOC)
    direct = DIRECT
    submission = START + SIBLING + DOC + END
    media = "text/plain"

    def _reply(self, path: str) -> tuple[int, str, bytes]:
        if path == TXT:
            return 200, self.media, self.submission
        if path == offline.HTML:
            return 200, "text/html", self.direct
        code, media, body = super()._reply(path)
        if path == offline.INDEX:
            body = body.replace(b">17<", f">{self.index_size}<".encode())
        return code, media, body


def compare(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    filing: Filing,
    expected: int,
    sequence: int = 1,
) -> dict[str, object]:
    scenario = simulate(monkeypatch, filing)
    monkeypatch.setattr(probe, "CASES", probe.CASES[:1])
    monkeypatch.setattr(probe, "COMPARISONS", {"NVDA-10-Q": (offline.ACCESSION, sequence)})
    monkeypatch.setattr(sec_download, "TemporaryFile", Mock(side_effect=AssertionError))
    assert probe.run(offline.CLIENT, scenario.redis, compare_submission=True) == expected
    filing.verify_closed()
    output = capsys.readouterr().out
    assert "private" not in output and "<" not in output and "/abc/" not in output
    result: dict[str, object] = json.loads(output)
    return result


@pytest.mark.parametrize("chunk", [7, 4096, 65536])
@pytest.mark.parametrize("direct", [DOC, DIRECT])
def test_exact_streamed_comparison(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], chunk: int, direct: bytes
) -> None:
    monkeypatch.setattr(sec_download, "_CHUNK", chunk)
    filing = Filing()
    filing.direct = direct
    report = compare(monkeypatch, capsys, filing, 0)
    assert report["status"] == "matched"
    assert report["match_scope"] == "document"
    assert report["xbrl_sha256"] is None
    assert report["raw_sha256"] == sha256(direct).hexdigest()
    assert report["adjusted_sha256"] == report["document_sha256"] == sha256(DOC).hexdigest()
    assert report["document_bytes"] == len(DOC)
    assert report["submission_charged_bytes"] == len(filing.submission)
    assert report["charged_bytes"] == len(direct)
    assert filing.calls == {offline.SUBMISSIONS: 1, offline.INDEX: 1, offline.HTML: 1, TXT: 1}


@pytest.mark.parametrize("chunk", [7, 65536])
@pytest.mark.parametrize("change", ["none", "same_size", "missing_close", "extra_line", "nested"])
def test_xbrl_framing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], chunk: int, change: str
) -> None:
    monkeypatch.setattr(sec_download, "_CHUNK", chunk)
    filing = Filing()
    payload = DOC.split(b"<TEXT>\n")[1].split(b"</TEXT>")[0]
    filing.direct = payload.replace(b"\r\n", SCRIPT + b"\r\n")
    filing.index_size = len(payload)
    framed = b"<XBRL>\n" + payload + b"</XBRL>\n"
    if change == "same_size":
        framed = framed.replace(b"private", b"changed")
    elif change == "missing_close":
        framed = framed.removesuffix(b"</XBRL>\n")
    elif change == "extra_line":
        framed += b"\n"
    elif change == "nested":
        framed = b"<XBRL>\n" + framed
    block = DOC.replace(payload, framed)
    filing.submission = START + block + SIBLING + END
    report = compare(monkeypatch, capsys, filing, int(change != "none"))
    if change == "none":
        assert report["match_scope"] == "xbrl_payload"
        assert report["xbrl_sha256"] == report["adjusted_sha256"] == sha256(payload).hexdigest()
        assert report["document_sha256"] == sha256(block).hexdigest()
        assert report["xbrl_bytes"] == len(payload)
    elif change == "same_size":
        assert report["status"] == "mismatch"
        assert report["match_scope"] is None
    else:
        assert report["reason"] == "SubmissionEnvelopeError"


def test_same_size_different_bytes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    filing = Filing()
    filing.submission = START + DOC.replace(b"private", b"changed") + END
    report = compare(monkeypatch, capsys, filing, 1)
    assert report["status"] == "mismatch"
    assert report["document_bytes"] == report["index_bytes"]
    assert report["adjusted_sha256"] != report["document_sha256"]


@pytest.mark.parametrize(
    "submission",
    [
        START + DOC + DOC + END,
        START + SIBLING + END,
        START + DOC,
        START.replace(b"000001.txt", b"000002.txt") + DOC + END,
        START + DOC.replace(b"report.htm", b"other.htm") + END,
        START + DOC.replace(b"10-Q", b"6-K") + END,
        START + DOC.replace(b"</TEXT>", b"") + END,
        START + DOC + END + b"extra",
    ],
    ids=["duplicate", "missing", "truncated", "issuer", "filename", "type", "text", "trailing"],
)
def test_invalid_envelope(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], submission: bytes
) -> None:
    filing = Filing()
    filing.submission = submission
    report = compare(monkeypatch, capsys, filing, 1)
    assert report["reason"] == "SubmissionEnvelopeError"


def test_reject_unexplained_html_before_txt(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    filing = Filing()
    filing.direct += b"extra"
    assert compare(monkeypatch, capsys, filing, 1)["status"] == "failed"
    assert not filing.calls[TXT]


def test_wrong_sequence_never_downloads(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    filing = Filing()
    assert compare(monkeypatch, capsys, filing, 1, sequence=3)["status"] == "pending"
    assert not filing.calls[TXT] and not filing.calls[offline.HTML]


def test_txt_requires_plain_text(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    filing = Filing()
    filing.media = "text/html"
    assert compare(monkeypatch, capsys, filing, 1)["status"] == "failed"


def test_modes_exclusive_and_live_required() -> None:
    for args in (["--compare-submission"], ["--live", "--compare-submission", "--inspect-size"]):
        with pytest.raises(SystemExit) as exc:
            probe.main(args)
        assert exc.value.code == 2
