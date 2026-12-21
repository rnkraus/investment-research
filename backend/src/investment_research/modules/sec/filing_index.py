"""Read the EDGAR document table as inert metadata. Never follow provider links."""

import re
from html.parser import HTMLParser

from pydantic import ValidationError

from investment_research.modules.sec import SecAccessError
from investment_research.modules.sec.contracts import (
    SecFiling,
    SecFilingDocument,
    SecResolvedDocument,
    normalize_cik,
)

MAX_INDEX_BYTES = 2 * 1024 * 1024
_HEADER = ["Seq", "Description", "Document", "Type", "Size"]


def _directory(cik: str, accession_number: str) -> str:
    accession = accession_number.replace("-", "")
    return f"/Archives/edgar/data/{int(cik)}/{accession}/"


def original_path(resolved: SecResolvedDocument) -> str:
    """Recheck a resolver result and use the verified archive CIK for joint filers."""
    try:
        checked = SecResolvedDocument.model_validate(resolved.model_dump())
    except ValidationError:
        raise SecAccessError("Invalid SEC original target") from None
    filing, document = checked.filing, checked.document
    if (
        not filing.is_selectable
        or not document.is_selectable
        or document.cik != filing.cik
        or document.accession_number != filing.accession_number
        or document.is_primary != (document.filename == filing.primary_document)
        or (document.is_primary and document.document_type != filing.form)
    ):
        raise SecAccessError("Inconsistent SEC original target")
    return _directory(document.archive_cik, document.accession_number) + document.filename


def filing_index_path(filing: SecFiling) -> str:
    if not filing.is_selectable:
        raise SecAccessError("Cannot verify SEC index without a primary document")
    return f"{_directory(filing.cik, filing.accession_number)}{filing.accession_number}-index.htm"


def _number(text: str) -> int:
    if not text.isascii() or not text.isdecimal() or len(text) > 16:
        raise SecAccessError("Invalid SEC document number")
    return int(text)


class _FilerParser(HTMLParser):
    """Read only companyInfo headers with an explicit Filer role and matching CIK link."""

    def __init__(self) -> None:
        super().__init__()
        self.filers: set[str] = set()
        self.company = False
        self.name = False
        self.text: list[str] = []
        self.link: str | None = None
        self.label: list[str] = []
        self.in_link = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.name:
            if tag == "acronym" and self.link is None:
                return
            if tag != "a" or self.link is not None:
                raise SecAccessError("Ambiguous SEC company header")
            links = [value for key, value in attrs if key == "href"]
            if len(links) != 1 or not links[0]:
                raise SecAccessError("Invalid SEC company link")
            self.link = links[0]
            self.in_link = True
            return
        classes = [value for key, value in attrs if key == "class"]
        self.name = self.company and tag == "span" and classes == ["companyName"]
        self.company = tag == "div" and classes == ["companyInfo"]
        if self.name:
            self.text = []
            self.label = []
            self.link = None

    def handle_data(self, data: str) -> None:
        if self.name:
            if self.in_link:
                self.label.append(data)
            elif self.link is None:
                self.text.append(data)
            elif data.strip():
                raise SecAccessError("Unexpected SEC company label")
        elif data.strip():
            self.company = False

    def handle_endtag(self, tag: str) -> None:
        self.company = False
        if not self.name or tag == "acronym":
            return
        if tag == "a" and self.in_link:
            self.in_link = False
            return
        if tag != "span" or self.in_link:
            raise SecAccessError("Incomplete SEC company header")
        self.name = False
        if not " ".join("".join(self.text).split()).endswith("(Filer) CIK:"):
            return
        match = re.fullmatch(
            r"/cgi-bin/browse-edgar\?CIK=([0-9]{10})&action=getcompany", self.link or ""
        )
        label = " ".join("".join(self.label).split())
        if not match or label != f"{match[1]} (see all company filings)":
            raise SecAccessError("Unverified SEC filer CIK")
        self.filers.add(normalize_cik(match[1]))


class _IndexParser(HTMLParser):
    def __init__(self, filing: SecFiling) -> None:
        super().__init__()
        self.filing = filing
        self.archive_cik: str | None = None
        self.title: list[str] | None = None
        self.active = False
        self.complete = False
        self.header = False
        self.row: list[str] | None = None
        self.cell: str | None = None
        self.text: list[str] = []
        self.href: str | None = None
        self.documents: dict[int, SecFilingDocument] = {}
        self.filenames: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self.title = []
        if tag == "table":
            if self.active:
                raise SecAccessError("Nested SEC document table")
            if ("summary", "Document Format Files") in attrs:
                if self.complete:
                    raise SecAccessError("Ambiguous SEC document table")
                self.active = True
        if not self.active:
            return
        if tag == "tr":
            if self.row is not None:
                raise SecAccessError("Incomplete SEC document row")
            self.row = []
            self.href = None
        elif tag in ("td", "th"):
            if self.row is None or self.cell or len(self.row) >= len(_HEADER):
                raise SecAccessError("Unexpected SEC document column")
            self.cell = tag
            self.text = []
        elif tag == "a" and self.cell and self.row is not None and len(self.row) == 2:
            links = [value for key, value in attrs if key == "href"]
            if self.href is not None or len(links) != 1 or not links[0]:
                raise SecAccessError("Ambiguous SEC document link")
            self.href = links[0]

    def handle_data(self, data: str) -> None:
        if self.title is not None:
            self.title.append(data)
        if self.cell:
            self.text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title" and self.title is not None:
            title = " ".join("".join(self.title).split())
            if title.startswith("EDGAR Filing Documents for ") and title != (
                f"EDGAR Filing Documents for {self.filing.accession_number}"
            ):
                raise SecAccessError("SEC filing index accession mismatch")
            self.title = None
        if not self.active:
            return
        if tag in ("td", "th"):
            if self.row is None or tag != self.cell:
                raise SecAccessError("Invalid SEC document cell")
            self.row.append(" ".join("".join(self.text).split()))
            self.cell = None
        elif tag == "tr":
            if self.cell or self.row is None or len(self.row) != len(_HEADER):
                raise SecAccessError("Invalid SEC document row")
            if not self.header:
                if self.row != _HEADER:
                    raise SecAccessError("Invalid SEC document header")
                self.header = True
            else:
                self._document(self.row)
            self.row = None
        elif tag == "table":
            if self.row is not None:
                raise SecAccessError("Incomplete SEC document table")
            self.active = False
            self.complete = True

    def _document(self, row: list[str]) -> None:
        sequence, description, label, kind, size = row
        filename = label.removesuffix(" iXBRL")
        if self.href:
            match = re.fullmatch(
                r"(?:/ix(?:viewer/doc/action)?\?doc=)?/Archives/edgar/data/"
                r"([1-9][0-9]{0,9})/([0-9]{18})/([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*)",
                self.href,
            )
            if (
                not match
                or match[2] != self.filing.accession_number.replace("-", "")
                or match[3] != filename
            ):
                raise SecAccessError("SEC document link does not match filing")
            archive_cik = normalize_cik(match[1])
            if self.archive_cik is not None and self.archive_cik != archive_cik:
                raise SecAccessError("Mixed SEC archive directories")
            self.archive_cik = archive_cik
        if kind != self.filing.form and not kind.startswith("EX-"):
            return
        if not self.href or self.archive_cik is None:
            raise SecAccessError("Missing SEC document link")
        document = SecFilingDocument(
            cik=self.filing.cik,
            archive_cik=self.archive_cik,
            accession_number=self.filing.accession_number,
            sequence=_number(sequence),
            description=description or None,
            filename=filename,
            document_type=kind,
            size_bytes=_number(size) if size else None,
        )
        if document.is_primary and filename != self.filing.primary_document:
            raise SecAccessError("Unexpected SEC primary document")
        if document.sequence in self.documents or filename in self.filenames:
            raise SecAccessError("Ambiguous SEC document identity")
        self.documents[document.sequence] = document
        self.filenames.add(filename)


def parse_filing_index(filing: SecFiling, body: bytes) -> tuple[SecFilingDocument, ...]:
    if len(body) > MAX_INDEX_BYTES:
        raise SecAccessError("SEC filing index exceeds size limit")
    parser = _IndexParser(filing)
    try:
        html = body.decode("utf-8")
        parser.feed(html)
        parser.close()
        # Filer headers can follow the table. Verify both parties before returning any row.
        if parser.archive_cik is not None and parser.archive_cik != filing.cik:
            companies = _FilerParser()
            companies.feed(html)
            companies.close()
            if companies.name or not {filing.cik, parser.archive_cik} <= companies.filers:
                raise SecAccessError("Unconfirmed SEC co-registrants")
    except ValueError, AssertionError:
        raise SecAccessError("Invalid SEC filing index") from None
    if not parser.complete or not any(doc.is_primary for doc in parser.documents.values()):
        raise SecAccessError("Missing SEC primary document or incomplete index")
    return tuple(parser.documents[key] for key in sorted(parser.documents))
