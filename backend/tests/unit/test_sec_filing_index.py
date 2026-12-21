"""Public filing index discovery using only synthetic HTML and in-memory HTTP."""

from datetime import date
from unittest.mock import Mock

import pytest

from investment_research.infrastructure import sec
from investment_research.modules.sec import SecAccessError, SecHttpError
from investment_research.modules.sec.contracts import SecFiling
from investment_research.modules.sec.filing_index import parse_filing_index
from tests.unit.test_sec_http import respond
from tests.unit.test_sec_retries import Scenario, reply

FILING = SecFiling(
    cik="42",
    accession_number="0000000077-26-000001",
    form="6-K",
    filing_date=date(2026, 3, 1),
    primary_document="report.htm",
)
ROOT = "/Archives/edgar/data/42/000000007726000001/"
HEADER = (
    '<table class="tableFile" summary="Document Format Files">'
    "<tr><th>Seq</th><th>Description</th><th>Document</th><th>Type</th><th>Size</th></tr>"
)


def row(
    seq: int,
    filename: str,
    kind: str,
    *,
    prefix: str = "",
    size: str = "123",
    description: str = "",
) -> str:
    badge = "&nbsp;&nbsp;<span>iXBRL</span>" if prefix else ""
    return (
        f"<tr><td>{seq}</td><td>{description}</td>"
        f'<td><a href="{prefix}{ROOT}{filename}">{filename}</a>{badge}</td>'
        f"<td>{kind}</td><td>{size}</td></tr>"
    )


PRIMARY = row(1, "report.htm", "6-K")
FIRST = row(2, "release.htm", "EX-99.1")
SECOND = row(3, "letter.pdf", "EX-99.2", description="Q1 &amp; outlook")


def index(*rows: str) -> bytes:
    return (HEADER + "".join(rows) + "</table>").encode()


def joint_index(*filers: int, exhibit_cik: int = 43) -> bytes:
    """Synthetic ES/CLP-style joint filing with a shared archive directory."""
    companies = "".join(
        f'<div class="companyInfo"><span class="companyName">Company {cik} (Filer) '
        '<acronym title="Central Index Key">CIK</acronym>: '
        f'<a href="/cgi-bin/browse-edgar?CIK={cik:010d}&amp;action=getcompany">'
        f"{cik:010d} (see all company filings)</a></span></div>"
        for cik in filers
    )
    title = f"<title>EDGAR Filing Documents for {FILING.accession_number}</title>"
    primary = row(1, "report.htm", "10-K").replace("/42/", "/43/")
    exhibit = FIRST.replace("/42/", f"/{exhibit_cik}/")
    return title.encode() + index(primary, exhibit) + companies.encode()


JOINT = FILING.model_copy(update={"form": "10-K"})


def test_joint_filing_preserves_requested_issuer_for_shared_archive() -> None:
    primary, exhibit = parse_filing_index(JOINT, joint_index(43, 42))
    assert primary.is_primary and primary.filename == "report.htm"
    assert not exhibit.is_primary and exhibit.filename == "release.htm"
    assert primary.cik == exhibit.cik == JOINT.cik
    assert primary.archive_cik == exhibit.archive_cik == "0000000043"
    assert primary.accession_number == exhibit.accession_number == JOINT.accession_number


def test_joint_index_uses_issuer_request_path_and_does_not_follow_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = Scenario(monkeypatch)
    conn = Mock()
    body = joint_index(43, 42).replace(b'href="/Archives/', b'href="/ix?doc=/Archives/')
    respond(conn, body, b"Content-Type: text/html\r\n")
    case.factory.return_value = conn
    primary, exhibit = case.client.filing_documents(JOINT)
    assert primary.archive_cik == exhibit.archive_cik == "0000000043"
    assert conn.request.call_count == case.factory.call_count == 1
    assert conn.request.call_args.args == ("GET", ROOT + JOINT.accession_number + "-index.htm")


@pytest.mark.parametrize(
    "body",
    [
        joint_index(42),
        joint_index(43),
        joint_index(43, 42, exhibit_cik=42),
        joint_index(43, 42).replace(b"000000007726000001/", b"000000007726000002/"),
        joint_index(43, 42).replace(b"Company 43 (Filer)", b"Company 43 (Reporting Owner)"),
        joint_index(43, 42).replace(b"0000000043 (see", b"0000000044 (see"),
        joint_index(43, 42).replace(b"CIK=0000000042", b"CIK=0000000044"),
        joint_index(43, 42).replace(b"companyInfo", b"unrelated"),
        joint_index(43, 42).replace(b"companyName", b"unrelated"),
        joint_index(43, 42).replace(b"action=getcompany", b"action=getcompany&amp;extra=1"),
        joint_index(43, 42).replace(b'href="/cgi-bin/', b'href="x" href="/cgi-bin/'),
        joint_index(43, 42).replace(
            b"</table>", row(3, "chart.jpg", "GRAPHIC").encode() + b"</table>"
        ),
        joint_index(43, 42).replace(b"/data/43/", b"/data/043/"),
    ],
    ids=[
        "unknown-archive",
        "unknown-issuer",
        "mixed-paths",
        "wrong-accession",
        "non-filer",
        "wrong-label",
        "wrong-link",
        "outside-company",
        "outside-name",
        "extra-parameter",
        "duplicate-href",
        "mixed-graphic",
        "noncanonical-directory",
    ],
)
def test_joint_filing_rejects_unverified_archive_links(body: bytes) -> None:
    with pytest.raises(SecAccessError):
        parse_filing_index(JOINT, body)


def test_exhibits_are_distinct_and_technical_files_excluded() -> None:
    body = index(
        PRIMARY, SECOND, FIRST, row(4, "chart.jpg", "GRAPHIC"), row(5, "all.txt", "&nbsp;")
    )
    data = index(row(6, "data.xml", "EX-101.CAL")).replace(b"Document Format Files", b"Data Files")
    documents = parse_filing_index(FILING, body + data)
    assert [doc.document_type for doc in documents] == ["6-K", "EX-99.1", "EX-99.2"]
    assert [doc.filename for doc in documents] == ["report.htm", "release.htm", "letter.pdf"]
    assert all(
        doc.cik == FILING.cik and doc.accession_number == FILING.accession_number
        for doc in documents
    )
    assert all(doc.is_selectable for doc in documents)
    assert all(doc.archive_cik == FILING.cik for doc in documents)
    assert documents[0].is_primary and not documents[1].is_primary
    assert documents[2].description == "Q1 & outlook"
    assert documents[2].size_bytes == 123


@pytest.mark.parametrize("prefix", ["/ix?doc=", "/ixviewer/doc/action?doc="])
def test_inline_quarterly_report(prefix: str) -> None:
    filing = FILING.model_copy(update={"form": "10-Q"})
    body = index(row(1, "report.htm", "10-Q", prefix=prefix), row(2, "cert.htm", "EX-31.1"))
    primary, cert = parse_filing_index(filing, body)
    assert primary.filename == "report.htm"
    assert primary.is_primary and cert.is_selectable


def test_repeated_types_and_unsupported_formats() -> None:
    body = index(
        PRIMARY, FIRST, row(3, "another.html", "EX-99.1", size=""), row(4, "other.txt", "EX-99.2")
    )
    _, first, another, other = parse_filing_index(FILING, body)
    assert first != another and another.is_selectable and another.size_bytes is None
    assert not other.is_selectable


@pytest.mark.parametrize(
    "target",
    [
        ROOT.replace("/42/", "/43/") + "release.htm",
        ROOT.replace("000001/", "000002/") + "release.htm",
        ROOT + "different.htm",
        ROOT + "../release.htm",
        ROOT + "%2e%2e/release.htm",
        "https://example.test" + ROOT + "release.htm",
        "//example.test/path",
        "javascript:alert(1)",
        "/ix?doc=" + ROOT + "release.htm&other=1",
        ROOT + "release.htm#suffix",
    ],
)
def test_invalid_link_rejects_complete_result(target: str) -> None:
    bad = FIRST.replace(ROOT + "release.htm", target)
    with pytest.raises(SecAccessError) as error:
        parse_filing_index(FILING, index(PRIMARY, bad))
    assert target not in str(error.value)


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"\xff",
        index(FIRST),
        index(PRIMARY)[:-8],
        index(PRIMARY) * 2,
        index(PRIMARY).replace(b"Seq", b"Size"),
        index(PRIMARY.replace("report.htm", "wrong.htm")),
        index(PRIMARY.replace("6-K", "10-Q")),
        index(PRIMARY, FIRST, FIRST),
        index(PRIMARY, FIRST, row(2, "other.pdf", "EX-99.2")),
        index(PRIMARY, FIRST, row(3, "release.htm", "EX-99.2")),
        index(PRIMARY, FIRST.replace("href=", 'href="x" href=')),
        index(PRIMARY, FIRST.replace("href=", "other=")),
        index(PRIMARY, row(0, "bad.htm", "EX-99.2")),
        index(PRIMARY, row(2, "bad.htm", "EX-99.2", size="-1")),
        index(PRIMARY, row(2, "../bad.htm", "EX-99.2")),
        index(PRIMARY, FIRST.replace("</td>", "", 1)),
    ],
)
def test_reject_incomplete_or_ambiguous_index(body: bytes) -> None:
    with pytest.raises(SecAccessError):
        parse_filing_index(FILING, body)


def test_fixed_index_target_shared_retry_and_no_document_download(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = Scenario(monkeypatch)
    conn = Mock()
    respond(conn, index(PRIMARY, FIRST, SECOND), b"Content-Type: text/html; charset=UTF-8\r\n")
    case.factory.side_effect = [reply(503), conn]
    assert len(case.client.filing_documents(FILING)) == 3
    assert case.waits == [1]
    assert case.reserve.call_count == case.factory.call_count == 2
    assert case.factory.call_args.args[0] == "www.sec.gov"
    assert conn.request.call_args.args == ("GET", ROOT + "0000000077-26-000001-index.htm")
    assert conn.request.call_args.kwargs["headers"]["Accept"] == "text/html"
    conn.close.assert_called_once()
    case.redis.setex.assert_not_called()


@pytest.mark.parametrize(
    "headers",
    [
        b"Content-Type: application/json\r\n",
        b"Content-Type: text/html\r\nContent-Encoding: gzip\r\n",
        b"Content-Type: text/html\r\nContent-Length: 2097153\r\n",
        b"Content-Type: text/html\r\n",
    ],
)
def test_index_transport_limits(monkeypatch: pytest.MonkeyPatch, headers: bytes) -> None:
    case = Scenario(monkeypatch)
    if headers == b"Content-Type: text/html\r\n":
        monkeypatch.setattr(sec, "MAX_INDEX_BYTES", 32)
    conn = Mock()
    respond(conn, index(PRIMARY), headers)
    case.factory.return_value = conn
    with pytest.raises(SecAccessError):
        case.client.filing_documents(FILING)
    conn.close.assert_called_once()
    case.factory.assert_called_once()


def test_index_redirect_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    case = Scenario(monkeypatch)
    case.factory.return_value = reply(302, b"Location: https://example.test/\r\n")
    with pytest.raises(SecHttpError):
        case.client.filing_documents(FILING)
    case.factory.assert_called_once()


def test_filing_title_must_agree_with_document_paths() -> None:
    title = b"<title>EDGAR Filing Documents for 0000000077-26-000001</title>"
    assert len(parse_filing_index(FILING, title + index(PRIMARY))) == 1
    with pytest.raises(SecAccessError, match="accession mismatch"):
        parse_filing_index(FILING, title.replace(b"000001", b"000002") + index(PRIMARY))


def test_parenthesized_exhibits_preserve_complete_index_and_selection() -> None:
    labels = ["EX-10.8(A)", "EX-10.(III)(A3)", "EX-10.(III)(F3)", "EX-10.(III)(F4)"]
    entries = [row(i, f"exhibit{i}.htm", kind) for i, kind in enumerate(labels, 3)]
    documents = parse_filing_index(FILING, index(PRIMARY, FIRST, *entries))
    assert [doc.document_type for doc in documents] == ["6-K", "EX-99.1", *labels]
    assert all(doc.is_selectable for doc in documents)


@pytest.mark.parametrize(
    "kind",
    ["EX-10.8(", "EX-10.()", "EX-10.((A))", "EX-10.(A)/B", "EX-10.(A) B", "EX-10.(A)."],
)
def test_malformed_exhibit_still_invalidates_index(kind: str) -> None:
    with pytest.raises(SecAccessError, match="Invalid SEC filing index"):
        parse_filing_index(FILING, index(PRIMARY, row(2, "exhibit.htm", kind)))
