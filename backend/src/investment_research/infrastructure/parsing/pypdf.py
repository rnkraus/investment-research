"""Strict, bounded pypdf adapter for text-based PDF documents."""

from io import StringIO
from typing import BinaryIO

from pypdf import PageObject, PdfReader
from pypdf import __version__ as pypdf_version
from pypdf.errors import PyPdfError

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


def _financial_page_text(page: PageObject, remaining: int) -> str:
    """Keep plain extraction, separating smaller raised digits from preceding digits."""
    observed = StringIO()
    corrected = StringIO()
    previous: tuple[list[float], list[float], float] | None = None

    def visit(text: str, cm: list[float], tm: list[float], font: object, size: float) -> None:
        nonlocal previous
        if not text or observed.tell() > remaining:
            return
        if previous is not None and text[0].isdecimal():
            old_cm, old_tm, old_size = previous
            # Compare baselines in the same text coordinate system. Negative
            # vertical scale occurs in PDFs with a downward-pointing y axis.
            if (
                cm == old_cm
                and tm[:4] == old_tm[:4]
                and tm[1] == tm[2] == 0
                and tm[0] > 0
                and tm[3] != 0
                and tm[4] > old_tm[4]
                and 0 < size < old_size
                and 0 < (tm[5] - old_tm[5]) / tm[3] < old_size
            ):
                corrected.write(" ")
        previous = (cm.copy(), tm.copy(), size) if text[-1].isdecimal() else None
        observed.write(text)
        corrected.write(text)

    plain = page.extract_text(extraction_mode="plain", visitor_text=visit)
    # Form XObjects can produce overlapping callbacks. Never use positions
    # unless the complete callback stream matches the extracted page.
    if corrected.tell() == observed.tell() or observed.getvalue() != plain:
        return plain
    return corrected.getvalue()


class PypdfDocumentParser:
    """Extract exact page text while enforcing application-owned limits."""

    @property
    def parser_version(self) -> ConfigurationVersion:
        """Identify the exact parser dependency used for reproducibility."""

        return f"pypdf-{pypdf_version}"

    def parse(
        self,
        content: BinaryIO,
        *,
        limits: ParserLimits,
        media_type: ParserMediaType = "application/pdf",
    ) -> ParsedDocument:
        """Parse a caller-owned PDF stream without closing it."""

        if media_type != "application/pdf":
            raise DocumentParserError("pypdf accepts only PDF originals")

        try:
            reader = PdfReader(content, strict=True)
            if reader.is_encrypted:
                raise DocumentParserError("encrypted PDFs are not supported")

            page_count = len(reader.pages)
            if page_count == 0:
                raise DocumentParserError("PDF contains no pages")
            if page_count > limits.max_pages:
                raise ParserLimitExceededError("PDF exceeds the configured page limit")

            pages: list[ParsedPage] = []
            extracted_character_count = 0
            for page_number, page in enumerate(reader.pages, start=1):
                text = _financial_page_text(
                    page, limits.max_extracted_characters - extracted_character_count
                )
                extracted_character_count += len(text)
                if extracted_character_count > limits.max_extracted_characters:
                    raise ParserLimitExceededError(
                        "PDF exceeds the configured extracted-character limit"
                    )
                pages.append(ParsedPage(page_number=page_number, text=text))
        except (EOFError, PyPdfError) as error:
            raise DocumentParserError("PDF could not be parsed safely") from error

        return ParsedDocument(pages=tuple(pages))
