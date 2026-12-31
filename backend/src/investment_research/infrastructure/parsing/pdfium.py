"""Bounded PDFium adapter. It loads native code, so only an isolated parser child may parse."""

from collections.abc import Iterator
from contextlib import contextmanager
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from typing import Any, BinaryIO

from investment_research.infrastructure.parsing.pdfium_text import (
    PageText,
    extract_page,
    value_edges,
    word_spans,
)
from investment_research.modules.processing.contracts import (
    ParsedDocument,
    ParsedPage,
    ParserLimits,
    ParserMediaType,
)
from investment_research.modules.processing.domain import ConfigurationVersion
from investment_research.modules.processing.ports import (
    DocumentParserError,
    ParserLimitExceededError,
)

PDFIUM_LIBRARY_VERSION = "5.16.1"
PDFIUM_PARSER_VERSION = f"pypdfium2-{PDFIUM_LIBRARY_VERSION}-layout-v5"
_UNENCRYPTED = -1


def pdfium_installed() -> bool:
    """Check package metadata only. Never load native code in a long-lived process."""

    try:
        return version("pypdfium2") == PDFIUM_LIBRARY_VERSION
    except PackageNotFoundError:
        return False


@contextmanager
def open_pdf(data: bytes, *, max_pages: int) -> Iterator[tuple[Any, Any]]:
    """Yield the raw API and one checked document. Map library errors to safe failures."""

    if not pdfium_installed():
        raise RuntimeError("the required pypdfium2 version is not installed")
    library = import_module("pypdfium2")
    raw = import_module("pypdfium2.raw")
    try:
        with library.PdfDocument(data) as pdf:
            if raw.FPDF_GetSecurityHandlerRevision(pdf) != _UNENCRYPTED:
                raise DocumentParserError("encrypted PDFs are not supported")
            if len(pdf) == 0:
                raise DocumentParserError("PDF contains no pages")
            if len(pdf) > max_pages:
                raise ParserLimitExceededError("PDF exceeds the configured page limit")
            yield raw, pdf
    except library.PdfiumError as error:
        raise DocumentParserError("PDF could not be parsed safely") from error


def read_page(raw: Any, page: Any, *, max_characters: int) -> PageText:
    """Read one page. Check the size before copying the text out of native memory."""

    text = page.get_textpage()
    try:
        if text.count_chars() > max_characters:
            raise ParserLimitExceededError("PDF exceeds the configured extracted-character limit")
        return extract_page(raw, page, text)
    finally:
        text.close()


class PdfiumDocumentParser:
    """Extract page text with PDFium while enforcing application-owned limits."""

    @property
    def parser_version(self) -> ConfigurationVersion:
        """Identify the library build and the text rules."""

        return PDFIUM_PARSER_VERSION

    def parse(
        self,
        content: BinaryIO,
        *,
        limits: ParserLimits,
        media_type: ParserMediaType = "application/pdf",
    ) -> ParsedDocument:
        """Parse a caller-owned PDF stream without closing it."""

        if media_type != "application/pdf":
            raise DocumentParserError("PDFium accepts only PDF originals")

        pages: list[ParsedPage] = []
        remaining = limits.max_extracted_characters
        with open_pdf(content.read(), max_pages=limits.max_pages) as (raw, pdf):
            for index in range(len(pdf)):
                page = pdf[index]
                try:
                    value = read_page(raw, page, max_characters=remaining)
                finally:
                    page.close()
                remaining -= len(value.text)
                if remaining < 0:
                    raise ParserLimitExceededError(
                        "PDF exceeds the configured extracted-character limit"
                    )
                pages.append(
                    ParsedPage(
                        page_number=index + 1,
                        text=value.text,
                        value_edges=value_edges(value),
                        word_spans=word_spans(value) or None,
                    )
                )
        return ParsedDocument(pages=tuple(pages))
