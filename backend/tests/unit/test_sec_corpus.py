"""Synthetic SEC corpus integrity tests. No Docker or external access."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from investment_research.modules.sec.html_transfer import MAX_HTML, PARSER, HtmlAdmission, candidate
from scripts import verify_sec_corpus as corpus

BODY = b"<html><body><p>Visible</p></body></html>"
RAW = BODY.replace(b"</body>", b'<script src="/abc/xyz"></script></body>')


def frame(n: int) -> bytes:
    identity = dict(cik="0001045810", accession_number=f"0001045810-26-{n:06d}")
    target = dict(
        filing=dict(**identity, form="10-Q", filing_date="2026-03-01", primary_document="a.htm"),
        document=dict(
            **identity,
            archive_cik=identity["cik"],
            filename="a.htm",
            sequence=1,
            document_type="10-Q",
            size_bytes=len(BODY),
        ),
    )
    return json.dumps(dict(ticker="NVDA", target=target, length=len(RAW))).encode() + b"\n" + RAW


def test_replay_and_corruption(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, receipt = candidate(RAW, HtmlAdmission.create(RAW, len(BODY), MAX_HTML, 2000000))
    monkeypatch.setattr(
        corpus,
        "inspect_html",
        Mock(return_value=dict(status="SUCCESS", receipt=receipt.model_dump())),
    )
    corpus.collect(tmp_path, b"".join(frame(n) for n in range(20)))
    corpus.verify(tmp_path)
    path = next(tmp_path.rglob("*.bin"))
    assert path.read_bytes() == BODY
    path.chmod(0o600)
    path.write_bytes(BODY.replace(b"Visible", b"Altered"))
    with pytest.raises(ValueError, match="Invalid original"):
        corpus.verify(tmp_path)


def test_rejected_and_duplicate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(corpus, "inspect_html", Mock(return_value={"status": "REJECTED"}))
    with pytest.raises(ValueError, match="Duplicate"):
        corpus.collect(tmp_path, frame(1) * 2)
    assert not list(tmp_path.rglob("*.bin"))
    with pytest.raises(RuntimeError, match="Incomplete"):
        corpus.verify(tmp_path)


def test_offline_recheck_preserves_transfer_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, receipt = candidate(RAW, HtmlAdmission.create(RAW, len(BODY), MAX_HTML, 2000000))
    mock = Mock(return_value=dict(status="REVIEW_REQUIRED", receipt=receipt.model_dump()))
    monkeypatch.setattr(corpus, "inspect_html", mock)
    corpus.collect(tmp_path, b"".join(frame(n) for n in range(20)))
    path = tmp_path / "manifest.json"
    previous = json.loads(path.read_bytes())
    for entry in previous["entries"]:
        entry["receipt"]["request"]["parser"] = "sec-text-v3.3/selectolax-1.0.2"
    corpus.save_manifest(tmp_path, previous)
    _, fresh = candidate(BODY, HtmlAdmission.create(BODY, len(BODY), MAX_HTML, 2000000))
    mock.side_effect = lambda body, size: dict(status="SUCCESS", receipt=fresh.model_dump())
    corpus.recheck(tmp_path)
    updated = json.loads(path.read_bytes())
    assert all(row["status"] == "SUCCESS" for row in updated["entries"])
    assert updated["entries"][0]["receipt"] == previous["entries"][0]["receipt"]
    from io import BytesIO

    from scripts.verify_sec_html_import import corpus_input

    monkeypatch.setattr(corpus, "DIRECTORY", tmp_path)
    frames = BytesIO(corpus_input())
    assert int.from_bytes(frames.read(1)) == 20
    for _ in range(20):
        assert int.from_bytes(frames.read(4)) == len(BODY)
        assert json.loads(frames.readline(128)) == [PARSER, "SUCCESS"]
        assert frames.read(len(BODY)) == BODY
    assert not frames.read()
    (backup,) = tmp_path.glob("manifest-*.json")
    assert json.loads(backup.read_bytes()) == previous
    corpus.recheck(tmp_path)
    previous["entries"][0]["receipt"]["request"]["parser"] = "unknown"
    corpus.save_manifest(tmp_path, previous)
    with pytest.raises(ValueError):
        corpus.verify(tmp_path)


def test_truncated_frame(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Incomplete transfer"):
        corpus.collect(tmp_path, frame(1)[:-1])


def test_expanded_corpus_has_separate_issuer_and_accession_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(corpus, "EXPANDED_DIRECTORY", tmp_path)
    _, receipt = candidate(RAW, HtmlAdmission.create(RAW, len(BODY), MAX_HTML, 2000000))
    monkeypatch.setattr(
        corpus,
        "inspect_html",
        Mock(return_value=dict(status="SUCCESS", receipt=receipt.model_dump())),
    )
    with pytest.raises(ValueError, match="Unexpected issuer"):
        corpus.collect(tmp_path, frame(1))

    def alternate(n: int) -> bytes:
        return frame(n).replace(b"NVDA", b"META").replace(b"0001045810", b"0001326801")

    corpus.collect(tmp_path, b"".join(alternate(n) for n in range(50)))
    corpus.verify(tmp_path)
    assert len(list(tmp_path.rglob("*.bin"))) == 50
    assert corpus.DIRECTORY != corpus.EXPANDED_DIRECTORY

    report = json.loads((tmp_path / "manifest.json").read_bytes())
    report["entries"][0] = {"ticker": "META", "status": "REJECTED"}
    corpus.save_manifest(tmp_path, report)
    corpus.verify(tmp_path)
    report["entries"].pop()
    corpus.save_manifest(tmp_path, report)
    with pytest.raises(RuntimeError, match="Incomplete"):
        corpus.verify(tmp_path)


def test_footer_replay_only_releases_valid_aggregates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, receipt = candidate(RAW, HtmlAdmission.create(RAW, len(BODY), MAX_HTML, 2000000))
    parser = Mock(return_value=dict(status="SUCCESS", receipt=receipt.model_dump()))
    monkeypatch.setattr(corpus, "inspect_html", parser)
    corpus.collect(tmp_path, b"".join(frame(n) for n in range(20)))
    parser.return_value = dict(published=4, about=2, contact=0, disclaimer=0, footer=0)
    corpus.audit_sections(tmp_path)
    assert parser.call_args.kwargs == {"sections": True}
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["about"] == 40
    parser.return_value = dict(published=2, about=2, contact=0, disclaimer=0, footer=0)
    with pytest.raises(ValueError, match="Invalid footer coverage"):
        corpus.audit_sections(tmp_path)


def test_isolated_footer_command_with_synthetic_filing() -> None:
    import subprocess
    import sys

    child = subprocess.run(
        [sys.executable, "-B", "-c", corpus.SECTIONS_CHILD],
        input=(
            b"<html><body><p>We expect strong growth next year.</p>"
            b"<p>About Example</p><p>Example develops systems.</p>"
            b"<p>Media: test@example.com</p></body></html>"
        ),
        capture_output=True,
        check=True,
        timeout=20,
    )
    assert json.loads(child.stdout) == dict(published=4, about=2, contact=1, disclaimer=0, footer=0)


def test_quality_checks_all_blocks_and_separates_signals_from_exclusions() -> None:
    import subprocess
    import sys

    child = subprocess.run(
        [sys.executable, "-B", "-c", corpus.QUALITY_CHILD],
        input=(
            b"<html><body><p>Safe harbor</p>"
            + b"<p>Operating margin</p>" * 70
            + b"<table><tr><td>Investor relations</td></tr></table>"
            b"<p>About Example</p><p>Example develops systems.</p>"
            b"<p>Forward-Looking Statements</p><p>We expect growth of 15%.</p></body></html>"
        ),
        capture_output=True,
        check=True,
        timeout=20,
    )
    flags = json.loads(child.stdout)
    assert flags["about_matched"] == flags["about_filtered"] == 1
    assert flags["disclaimer_early"] == flags["disclaimer_tail"] == 1
    assert flags["contact_table"] == 1
    assert flags["notice_exact_only"] == flags["heading_1"] == 1
    assert flags["notice_new_heading"] == flags["notice_next_forecast"] == 1
    assert "forecast_check" not in flags
    assert b"Example" not in child.stdout


def test_quality_summary_rejects_unexpected_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, receipt = candidate(RAW, HtmlAdmission.create(RAW, len(BODY), MAX_HTML, 2000000))
    parser = Mock(return_value=dict(status="SUCCESS", receipt=receipt.model_dump()))
    monkeypatch.setattr(corpus, "inspect_html", parser)
    corpus.collect(tmp_path, b"".join(frame(n) for n in range(20)))
    parser.return_value = dict(published=0, review_only=1, review_sparse_text=1)
    corpus.audit_sections(tmp_path, quality=True)
    summary = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert summary == {
        "primary": dict(documents=20, published=0, review_only=20, review_sparse_text=20)
    }
    for bad in [dict(raw_text=1), dict(about_filtered=2), dict(review_only=0)]:
        parser.return_value = dict(published=0, review_only=1) | bad
        with pytest.raises(ValueError, match="Invalid quality metrics"):
            corpus.audit_sections(tmp_path, quality=True)


def test_quality_compares_same_blocks_and_reports_only_css_categories() -> None:
    import subprocess
    import sys

    def metrics(html: bytes) -> dict[str, int]:
        child = subprocess.run(
            [sys.executable, "-B", "-c", corpus.QUALITY_CHILD],
            input=b"<html><body>" + html + b"</body></html>",
            capture_output=True,
            check=True,
            timeout=20,
        )
        report: dict[str, int] = json.loads(child.stdout)
        return report

    data = metrics(b"<p>About Example</p><p>Example develops systems.</p>" + b"<p>Revenue</p>" * 70)
    assert data["about_v2_blocks"] == 0
    assert data["about_v3_blocks"] == 2
    assert data["affected_v3"] == 1
    assert data["affected_v4"] == 1 and data["about_v4_blocks"] == 2
    assert data["v3_chunks"] == data["v4_chunks"] == 2
    assert data["v3_words"] == data["v4_words"] == 70
    diff = metrics(
        b"<p>News</p><p>About Example Example develops chips.</p>"
        b"<p>Safe Harbor</p><p>Risks and uncertainties concern anticipated future events.</p>"
        b"<p>Copyright 2026 Example. All rights reserved.</p>"
    )
    assert diff["v4_characters"] == 4 < diff["v3_characters"]
    assert diff["v4_words"] == 1 and diff["footer_v4_blocks"] == 1
    assert diff["disclaimer_v4_blocks"] == 2 and diff["about_v4_blocks"] == 1
    assert diff["notice_v4_only"] == 1
    headings = metrics(
        b"<p>News</p>"
        + b"".join(
            f"<p>{title.upper()}</p><p>Actual results may differ.</p>".encode()
            for title in corpus.NOTICE_HEADINGS
        )
    )
    assert headings["notice_both"] == headings["notice_same_block"] == 1
    assert "notice_new_heading" not in headings
    assert all(headings[f"heading_{i}"] == 1 for i in range(1, 9))
    mention = metrics(b"<p>See Forward-Looking Statements.</p><p>Safe Harbor Statement:</p>")
    assert mention["notice_v4_only"] == 1
    assert not any(key.startswith("heading_") for key in mention)
    review = metrics(b'<p style="filter:blur(2px)">Sensitive</p>')
    assert review["css_filter"] == review["review_only"] == 1
    assert review["published"] == review["affected_v3"] == 0


def test_holdout_rejects_calibration_issuer_and_bounds_transfers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(corpus, "HOLDOUT_DIRECTORY", tmp_path)
    with pytest.raises(ValueError, match="Unexpected issuer"):
        corpus.collect(tmp_path, frame(1))
    failed = b'{"ticker":"CAT","failure":"SecAccessError"}\n'
    with pytest.raises(ValueError, match="budget exceeded"):
        corpus.collect(tmp_path, failed * 21)
