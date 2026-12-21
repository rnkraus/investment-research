"""Diagnostic-only streaming fingerprint of one EDGAR dissemination document."""

from hashlib import sha256
from http.client import HTTPResponse

from investment_research.modules.sec.contracts import SecFilingDocument
from investment_research.modules.sec.downloads import SecInvalidOriginalError


class SubmissionEnvelopeError(SecInvalidOriginalError):
    """The dissemination envelope or the selected document was ambiguous."""


class SubmissionProbe:
    """Hash exact DOCUMENT lines including the wrapper and line endings."""

    def __init__(self, document: SecFilingDocument) -> None:
        self.document = document
        self.sequence = str(document.sequence).encode()
        self.filename = document.filename.encode()
        self.kind = document.document_type.encode()
        self.clear()

    def clear(self) -> None:
        self.pending = b""
        self.fields: dict[bytes, bytes] = {}
        self.digest = sha256()
        self.size = 0
        self.state = "start"
        self.long_line = False
        self.selected = False
        self.first_body = True
        self.xbrl_open = False
        self.xbrl_closed = False
        self.inner_digest = sha256()
        self.inner_size = 0
        self.result: tuple[int, str] | None = None

    def reset(self, response: HTTPResponse) -> None:
        self.clear()

    def observe(self, block: bytes) -> None:
        # A minified HTML line can be megabytes long. Keep only a partial
        # framing line between reads, streaming longer body lines directly.
        parts = (self.pending + block).split(b"\n")
        self.pending = parts.pop()
        for part in parts:
            raw = part + b"\n"
            if self.long_line:
                self._payload(raw)
                self.long_line = False
            else:
                self._line(raw)
        if len(self.pending) > 4096:
            self._payload(self.pending)
            self.pending = b""
            self.long_line = True

    def _payload(self, raw: bytes) -> None:
        if self.state != "body":
            raise SubmissionEnvelopeError()
        if self.selected:
            self.digest.update(raw)
            self.size += len(raw)
            # Only recognize complete framing lines. Never trim payload bytes.
            if self.first_body and raw in (b"<XBRL>\n", b"<XBRL>\r\n"):
                self.xbrl_open = True
            elif self.xbrl_closed:
                if self.long_line or raw not in (b"</TEXT>\n", b"</TEXT>\r\n"):
                    raise SubmissionEnvelopeError()
            elif self.xbrl_open:
                if not self.long_line and raw in (b"</XBRL>\n", b"</XBRL>\r\n"):
                    self.xbrl_closed = True
                elif not self.long_line and raw in (
                    b"<XBRL>\n",
                    b"<XBRL>\r\n",
                    b"</TEXT>\n",
                    b"</TEXT>\r\n",
                ):
                    raise SubmissionEnvelopeError()
                else:
                    self.inner_digest.update(raw)
                    self.inner_size += len(raw)
            self.first_body = False

    def _line(self, raw: bytes) -> None:
        line = raw.rstrip(b"\r\n")
        if self.state == "start":
            prefix = f"<SEC-DOCUMENT>{self.document.accession_number}.txt".encode()
            if line.partition(b":")[0].rstrip() != prefix:
                raise SubmissionEnvelopeError()
            self.state = "header_start"
        elif self.state == "header_start":
            if not line.startswith(b"<SEC-HEADER>"):
                raise SubmissionEnvelopeError()
            self.state = "header"
        elif self.state == "header":
            if line == b"</SEC-HEADER>":
                self.state = "between"
            elif line in (b"<DOCUMENT>", b"</SEC-DOCUMENT>"):
                raise SubmissionEnvelopeError()
        elif self.state == "between":
            if line == b"</SEC-DOCUMENT>":
                self.state = "done"
            elif line == b"<DOCUMENT>":
                self.digest = sha256(raw)
                self.size = len(raw)
                self.fields.clear()
                self.state = "fields"
            elif line.strip():
                raise SubmissionEnvelopeError()
        elif self.state == "fields":
            self.digest.update(raw)
            self.size += len(raw)
            if line == b"<TEXT>":
                if not {b"<TYPE", b"<SEQUENCE", b"<FILENAME"} <= self.fields.keys():
                    raise SubmissionEnvelopeError()
                seq = self.fields[b"<SEQUENCE"] == self.sequence
                name = self.fields[b"<FILENAME"] == self.filename
                self.selected = seq and name and self.fields[b"<TYPE"] == self.kind
                if (seq or name) and (not self.selected or self.result is not None):
                    raise SubmissionEnvelopeError()
                self.state = "body"
            else:
                key, sep, value = line.partition(b">")
                if (
                    not sep
                    or key not in (b"<TYPE", b"<SEQUENCE", b"<FILENAME", b"<DESCRIPTION")
                    or key in self.fields
                    or len(value) > 4096
                ):
                    raise SubmissionEnvelopeError()
                self.fields[key] = value
        elif self.state == "body":
            if line in (b"<DOCUMENT>", b"</DOCUMENT>", b"</SEC-DOCUMENT>"):
                raise SubmissionEnvelopeError()
            self._payload(raw)
            if line == b"</TEXT>":
                self.state = "close"
        elif self.state == "close":
            if line != b"</DOCUMENT>":
                raise SubmissionEnvelopeError()
            if self.selected:
                if self.xbrl_open != self.xbrl_closed:
                    raise SubmissionEnvelopeError()
                self.digest.update(raw)
                self.result = self.size + len(raw), self.digest.hexdigest()
            self.state = "between"
        elif line.strip():
            raise SubmissionEnvelopeError()

    def finish(self) -> tuple[int, str]:
        if self.pending:
            self._line(self.pending)
        if self.state != "done" or self.result is None:
            raise SubmissionEnvelopeError()
        return self.result
