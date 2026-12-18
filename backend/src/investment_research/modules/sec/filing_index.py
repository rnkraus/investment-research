"""Read the EDGAR document table as inert metadata. Never follow provider links."""

from html.parser import HTMLParser

from investment_research.modules.sec import SecAccessError
from investment_research.modules.sec.contracts import SecFiling, SecFilingDocument

MAX_INDEX_BYTES = 2 * 1024 * 1024
_HEADER = ["Seq", "Description", "Document", "Type", "Size"]


def _directory(filing: SecFiling) -> str:
    accession = filing.accession_number.replace("-", "")
    return f"/Archives/edgar/data/{int(filing.cik)}/{accession}/"


def filing_index_path(filing: SecFiling) -> str:
    if not filing.is_selectable:
        raise SecAccessError("Cannot verify SEC index without a primary document")
    return f"{_directory(filing)}{filing.accession_number}-index.htm"


def _number(text: str) -> int:
    if not text.isascii() or not text.isdecimal() or len(text) > 16:
        raise SecAccessError("Invalid SEC document number")
    return int(text)


class _IndexParser(HTMLParser):
    def __init__(self, filing: SecFiling) -> None:
        super().__init__()
        self.filing = filing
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
        if kind != self.filing.form and not kind.startswith("EX-"):
            return
        filename = label.removesuffix(" iXBRL")
        document = SecFilingDocument(
            cik=self.filing.cik,
            accession_number=self.filing.accession_number,
            sequence=_number(sequence),
            description=description or None,
            filename=filename,
            document_type=kind,
            size_bytes=_number(size) if size else None,
        )
        path = _directory(self.filing) + filename
        if self.href not in (path, "/ix?doc=" + path, "/ixviewer/doc/action?doc=" + path):
            raise SecAccessError("SEC document link does not match filing")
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
        parser.feed(body.decode("utf-8"))
        parser.close()
    except ValueError, AssertionError:
        raise SecAccessError("Invalid SEC filing index") from None
    if not parser.complete or not any(doc.is_primary for doc in parser.documents.values()):
        raise SecAccessError("Missing SEC primary document or incomplete index")
    return tuple(parser.documents[key] for key in sorted(parser.documents))
