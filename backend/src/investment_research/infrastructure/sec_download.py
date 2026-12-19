"""Bounded original transfers. HTML diagnostics never retain a response body."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from http.client import HTTPResponse, IncompleteRead
from math import isfinite
from socket import socket
from tempfile import TemporaryFile
from time import monotonic
from typing import BinaryIO

from investment_research.infrastructure import sec
from investment_research.modules.documents.application import PDF_HEADER_LENGTH, PDF_HEADER_PATTERN
from investment_research.modules.sec import SecDeadlineError
from investment_research.modules.sec.contracts import SecResolvedDocument
from investment_research.modules.sec.downloads import (
    SecDownloadedPdf,
    SecInvalidOriginalError,
    SecOriginalSizeError,
    SecTransferBudget,
    SecTransferMetrics,
    SecUnsupportedFormatError,
)
from investment_research.modules.sec.filing_index import original_path
from investment_research.modules.sec.import_limits import DOWNLOAD_TIMEOUT_SECONDS

_CHUNK = 64 * 1024
_TAIL_LIMIT = 4096
_MARKER = b"<script"
_SUFFIX = re.compile(
    rb'(<script\s+(?:type="text/javascript"\s+)?src="/[a-z0-9_~-]+/[a-z0-9_~/-]+"\s*></script>)'
    rb"(\s*)</body>\s*</html>\s*(?:</text>\s*</document>\s*)?\Z",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class HtmlSizeEvidence:
    akamai_transformed_header: bool
    script_markers: int
    suffix_script_bytes: int
    following_whitespace_bytes: int


class _SuffixProbe:
    """Measure a narrow byte signature only. Never return markup or header values."""

    def reset(self, response: HTTPResponse) -> None:
        self.transformed = "X-Akamai-Transformed" in response.headers
        self.tail = b""
        self.markers = 0

    def observe(self, block: bytes) -> None:
        # Carry just enough overlap to count markers split across transport reads.
        self.markers += (self.tail[1 - len(_MARKER) :] + block).lower().count(_MARKER)
        self.tail = (self.tail + block[-_TAIL_LIMIT:])[-_TAIL_LIMIT:]

    def evidence(self) -> HtmlSizeEvidence:
        match = _SUFFIX.search(self.tail)
        return HtmlSizeEvidence(
            self.transformed,
            self.markers,
            len(match[1]) if match else 0,
            len(match[2]) if match else 0,
        )


def _check_headers(
    response: HTTPResponse, accept: str, expected: int | None, remaining: int
) -> None:
    headers = response.headers
    if (
        any(
            len(headers.get_all(key, [])) > 1
            for key in ("Content-Type", "Content-Length", "Content-Encoding", "Transfer-Encoding")
        )
        or headers.get_content_type() != accept
        or headers.get("Content-Encoding", "identity").lower() != "identity"
        or "Content-Range" in headers
        or ("Transfer-Encoding" in headers and not response.chunked)
        or (
            "Content-Length" in headers
            and (
                response.chunked
                or response.length is None
                or headers["Content-Length"].strip() != str(response.length)
            )
        )
    ):
        raise SecInvalidOriginalError("Invalid SEC original response headers")
    if response.length is not None:
        if response.length > remaining:
            raise SecOriginalSizeError("SEC original exceeds remaining allowance")
        if not response.length or (expected is not None and response.length != expected):
            raise SecInvalidOriginalError("Inconsistent SEC original length")


class SecOriginalDownloader(sec._SecTransport):
    @contextmanager
    def download_pdf(
        self, resolved: SecResolvedDocument, *, budget: SecTransferBudget, execution_deadline: float
    ) -> Iterator[SecDownloadedPdf]:
        path = original_path(resolved)
        if not path.lower().endswith(".pdf"):
            raise SecUnsupportedFormatError("Only SEC PDF imports are enabled")
        with TemporaryFile(mode="w+b") as output:
            size, digest = self._transfer(
                path, resolved.document.size_bytes, budget, execution_deadline, output
            )
            output.seek(0)
            if PDF_HEADER_PATTERN.fullmatch(output.read(PDF_HEADER_LENGTH)) is None:
                raise SecInvalidOriginalError("Invalid SEC PDF signature")
            output.seek(0)
            yield SecDownloadedPdf(output, size, digest)

    def diagnose_html(
        self, resolved: SecResolvedDocument, *, budget: SecTransferBudget, execution_deadline: float
    ) -> SecTransferMetrics:
        """Transport only. No stream or content is exposed to the diagnostic caller."""
        path = original_path(resolved)
        if not path.lower().endswith((".htm", ".html")):
            raise SecUnsupportedFormatError("Expected SEC HTML diagnostic target")
        start = monotonic()
        size, _ = self._transfer(
            path, resolved.document.size_bytes, budget, execution_deadline, None
        )
        return SecTransferMetrics(200, "text/html", size, monotonic() - start)

    def diagnose_html_size(
        self, resolved: SecResolvedDocument, *, budget: SecTransferBudget, execution_deadline: float
    ) -> tuple[SecTransferMetrics, HtmlSizeEvidence]:
        """Measure index discrepancies separately from strict original validation."""
        path = original_path(resolved)
        if not path.lower().endswith((".htm", ".html")):
            raise SecUnsupportedFormatError("Expected SEC HTML diagnostic target")
        expected = resolved.document.size_bytes
        if expected is None:
            raise SecInvalidOriginalError("Missing SEC index size")
        if expected > budget.remaining:
            raise SecOriginalSizeError("SEC original exceeds remaining allowance")
        start = monotonic()
        probe = _SuffixProbe()
        try:
            size, _ = self._transfer(path, None, budget, execution_deadline, None, probe)
            return SecTransferMetrics(200, "text/html", size, monotonic() - start), probe.evidence()
        finally:
            probe.tail = b""

    def _transfer(
        self,
        path: str,
        expected: int | None,
        budget: SecTransferBudget,
        execution_deadline: float,
        output: BinaryIO | None,
        probe: _SuffixProbe | None = None,
    ) -> tuple[int, str]:
        if not isfinite(execution_deadline):
            raise SecDeadlineError("Invalid SEC execution deadline")
        deadline = min(execution_deadline, monotonic() + DOWNLOAD_TIMEOUT_SECONDS)
        accept = "text/html" if output is None else "application/pdf"

        def consume(
            response: HTTPResponse, sock: socket, until: float, read_timeout: int, media: str
        ) -> tuple[int, str]:
            _check_headers(response, media, expected, budget.remaining)
            if probe is not None:
                probe.reset(response)
            length = response.length
            digest = sha256() if output is not None else None
            size = 0
            while not response.isclosed():
                if not budget.remaining:
                    # An unframed body cannot be probed beyond its reservation.
                    raise SecOriginalSizeError("SEC download allowance exhausted")
                sock.settimeout(min(read_timeout, sec._remaining(until)))
                try:
                    block = response.read1(min(_CHUNK, budget.remaining))
                except IncompleteRead as error:
                    budget.charge(len(error.partial))
                    raise
                if not block:
                    break
                budget.charge(len(block))
                size += len(block)
                if probe is not None:
                    probe.observe(block)
                if output is not None and digest is not None:
                    if output.write(block) != len(block):
                        raise SecInvalidOriginalError("Incomplete SEC staging write")
                    digest.update(block)
            if length is not None and length != size:
                raise sec._TransientTransportError("Incomplete SEC original transfer")
            if not size or (expected is not None and expected != size):
                raise SecInvalidOriginalError("Inconsistent SEC original size")
            return size, digest.hexdigest() if digest is not None else ""

        def attempt(until: float) -> tuple[int, str]:
            if not budget.remaining or (expected is not None and expected > budget.remaining):
                raise SecOriginalSizeError("SEC original exceeds remaining allowance")
            if output is not None:
                output.seek(0)
                output.truncate()
            self._admit(until)
            return self._exchange("www.sec.gov", path, until, accept, consume)

        return self._retry_until(attempt, deadline)
