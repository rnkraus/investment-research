"""Deterministic media-aware parsing for the M1 isolated parser process."""

from collections.abc import Callable
from itertools import chain
from re import compile as compile_pattern
from typing import BinaryIO

from investment_research.infrastructure.parsing.pdfium import (
    PDFIUM_PARSER_VERSION,
    PdfiumDocumentParser,
    pdfium_installed,
)
from investment_research.infrastructure.parsing.pypdf import PypdfDocumentParser
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.processing.contracts import (
    M1_MAX_BLOCK_CHARACTERS,
    M1_PARSER_CONFIG_VERSION,
    PDFIUM_PARSER_CONFIG_VERSION,
    ParsedBlockV2,
    ParsedPage,
    ParsedPdfDocument,
    ParsedTextDocument,
    ParserLimits,
    ParserMediaType,
)
from investment_research.modules.processing.domain import (
    ConfigurationVersion,
    StructureBlockType,
)
from investment_research.modules.processing.ports import (
    DocumentParserError,
    ParserLimitExceededError,
)
from investment_research.modules.processing.value_positions import UNKNOWN_EDGE, value_ends

BLANK_LINE_PATTERN = compile_pattern(r"\n[^\S\n]*\n(?:[^\S\n]*\n)*")
SENTENCE_BREAK_PATTERN = compile_pattern(r"[.!?][\"\u201d)]?\s*\n")
# Eight blocks of this size fill the 24,000 character context without exceeding it.
PAGE_BLOCK_CHARACTERS = 3000
type SourceRanges = Callable[[str], list[tuple[int, int]]]


class MediaAwareDocumentParser:
    """Parse PDF or canonical UTF-8 text into exact source-relative blocks."""

    def __init__(
        self, pdf_parser: PypdfDocumentParser | PdfiumDocumentParser | None = None
    ) -> None:
        self._pdf_parser = pdf_parser or PypdfDocumentParser()
        # Parser and block size were evaluated together. Never combine them freely.
        self._pdf_ranges: SourceRanges = (
            block_ranges if isinstance(self._pdf_parser, PdfiumDocumentParser) else _source_ranges
        )

    @property
    def parser_version(self) -> ConfigurationVersion:
        """Reuse the exact PDF dependency version for reproducibility."""

        return self._pdf_parser.parser_version

    def parse(
        self,
        content: BinaryIO,
        *,
        limits: ParserLimits,
        media_type: ParserMediaType = "application/pdf",
    ) -> ParsedPdfDocument | ParsedTextDocument:
        """Dispatch one caller-owned stream by its trusted canonical media type."""

        if media_type == "application/pdf":
            return self._parse_pdf(content, limits=limits)
        if media_type == "text/plain":
            return self._parse_text(content, limits=limits)
        raise DocumentParserError("original media type is unsupported")

    def _parse_pdf(
        self,
        content: BinaryIO,
        *,
        limits: ParserLimits,
    ) -> ParsedPdfDocument:
        """Split exact extracted page text while preserving physical page numbers."""

        document = self._pdf_parser.parse(content, limits=limits)
        blocks: list[ParsedBlockV2] = []
        for page in document.pages:
            blocks.extend(
                _with_positions(block, page)
                for block in _split_visible_source(
                    page.text,
                    first_ordinal=len(blocks),
                    source_locator_kind=SourceLocatorKind.PDF_PAGE,
                    page_number=page.page_number,
                    ranges=self._pdf_ranges,
                )
            )
        if not blocks:
            raise DocumentParserError("PDF contains no visible text")
        return ParsedPdfDocument(
            physical_page_count=document.page_count,
            blocks=tuple(blocks),
        )

    @staticmethod
    def _parse_text(
        content: BinaryIO,
        *,
        limits: ParserLimits,
    ) -> ParsedTextDocument:
        """Decode one unchanged canonical UTF-8 original and split exact ranges."""

        raw_content = content.read()
        try:
            text = raw_content.decode("utf-8", errors="strict")
        except UnicodeDecodeError as error:
            raise DocumentParserError("plain-text original is not valid UTF-8") from error
        if "\r" in text:
            raise DocumentParserError("plain-text original has non-canonical newlines")
        if "\x00" in text:
            raise DocumentParserError("plain-text original contains NUL")
        if len(text) > limits.max_extracted_characters:
            raise ParserLimitExceededError(
                "plain-text original exceeds the extracted-character limit"
            )

        blocks = _split_visible_source(
            text,
            first_ordinal=0,
            source_locator_kind=SourceLocatorKind.TEXT_PASSAGE,
            page_number=None,
        )
        if not blocks:
            raise DocumentParserError("plain-text original contains no visible text")
        return ParsedTextDocument(blocks=tuple(blocks))


def parser_for_profile(
    parser_version: ConfigurationVersion, parser_config_version: ConfigurationVersion
) -> MediaAwareDocumentParser | None:
    """Return the parser that reproduces a recorded profile, or None if it is unavailable."""

    profile = parser_version, parser_config_version
    pypdf = PypdfDocumentParser()
    if profile == (pypdf.parser_version, M1_PARSER_CONFIG_VERSION):
        return MediaAwareDocumentParser(pypdf)
    if profile == (PDFIUM_PARSER_VERSION, PDFIUM_PARSER_CONFIG_VERSION) and pdfium_installed():
        return MediaAwareDocumentParser(PdfiumDocumentParser())
    return None


def _source_ranges(source: str) -> list[tuple[int, int]]:
    """Split one source at blank lines, then at bounded whitespace-aware ranges."""

    paragraph_ranges: list[tuple[int, int]] = []
    cursor = 0
    for separator in BLANK_LINE_PATTERN.finditer(source):
        visible_range = _visible_range(source, cursor, separator.start())
        if visible_range is not None:
            paragraph_ranges.append(visible_range)
        cursor = separator.end()
    visible_range = _visible_range(source, cursor, len(source))
    if visible_range is not None:
        paragraph_ranges.append(visible_range)

    return [
        block
        for paragraph_start, paragraph_end in paragraph_ranges
        for block in _bounded_ranges(source, paragraph_start, paragraph_end)
    ]


def _cut(text: str, start: int, limit: int) -> int:
    """Prefer a sentence end, then a line, then a word in the second half of the window."""
    window = text[start : start + limit]
    ends = [m.end() for m in SENTENCE_BREAK_PATTERN.finditer(window)]
    for end in (max(ends, default=0), window.rfind("\n") + 1, window.rfind(" ") + 1):
        if end > limit // 2:
            return start + end
    return start + limit


def block_ranges(text: str, limit: int = PAGE_BLOCK_CHARACTERS) -> list[tuple[int, int]]:
    """Join neighboring paragraphs of one page. Every range is an exact slice of the page."""
    if limit < 2:
        raise ValueError("block limit too small")
    parts: list[tuple[int, int]] = []
    # The M1 splitter would first cut at 4,000 characters, biasing later boundaries.
    # NUL conversion preserves the page offsets used for these slices.
    text = text.replace("\x00", " ")
    cursor = 0
    for separator in chain(BLANK_LINE_PATTERN.finditer(text), (None,)):
        paragraph = text[cursor : separator.start() if separator else len(text)]
        start = cursor + len(paragraph) - len(paragraph.lstrip())
        end = cursor + len(paragraph.rstrip())
        if separator:
            cursor = separator.end()
        if start >= end:
            continue
        while end - start > limit:
            stop = _cut(text, start, limit)
            parts.append((start, start + len(text[start:stop].rstrip())))
            start = end - len(text[stop:end].lstrip())
        parts.append((start, end))
    ranges: list[tuple[int, int]] = []
    for start, end in parts:
        if ranges and end - ranges[-1][0] <= limit:
            ranges[-1] = ranges[-1][0], end
        else:
            ranges.append((start, end))
    return ranges


def _split_visible_source(
    source: str,
    *,
    first_ordinal: int,
    source_locator_kind: SourceLocatorKind,
    page_number: int | None,
    ranges: SourceRanges = _source_ranges,
) -> list[ParsedBlockV2]:
    """Turn exact ranges of one source into ordered blocks."""

    return [
        ParsedBlockV2(
            ordinal=ordinal,
            source_locator_kind=source_locator_kind,
            page_number=page_number,
            block_type=StructureBlockType.PARAGRAPH,
            text=source[start:end],
            start_character=start,
            end_character=end,
        )
        for ordinal, (start, end) in enumerate(ranges(source), start=first_ordinal)
    ]


def _with_positions(block: ParsedBlockV2, page: ParsedPage) -> ParsedBlockV2:
    """Give a block the positions of its own numbers and words. A cut number has none."""

    if page.value_edges is None:
        return block
    words = tuple(
        (start - block.start_character, left, right)
        for start, left, right in page.word_spans or ()
        if block.start_character <= start < block.end_character
    )
    edges = dict(zip(value_ends(page.text), page.value_edges, strict=True))
    own = [edges.get(block.start_character + end, UNKNOWN_EDGE) for end in value_ends(block.text)]
    return block.model_copy(update={"value_edges": tuple(own) or None, "word_spans": words or None})


def _visible_range(source: str, start: int, end: int) -> tuple[int, int] | None:
    """Trim only boundary whitespace and retain absolute source coordinates."""

    while start < end and source[start].isspace():
        start += 1
    while end > start and source[end - 1].isspace():
        end -= 1
    return None if start == end else (start, end)


def _bounded_ranges(source: str, start: int, end: int) -> list[tuple[int, int]]:
    """Split oversized visible text at the last available bounded whitespace."""

    ranges: list[tuple[int, int]] = []
    while end - start > M1_MAX_BLOCK_CHARACTERS:
        hard_end = start + M1_MAX_BLOCK_CHARACTERS
        whitespace_index = hard_end
        while whitespace_index > start and not source[whitespace_index].isspace():
            whitespace_index -= 1

        block_end = hard_end if whitespace_index == start else whitespace_index
        visible_range = _visible_range(source, start, block_end)
        if visible_range is not None:
            ranges.append(visible_range)

        start = block_end
        while start < end and source[start].isspace():
            start += 1
    visible_range = _visible_range(source, start, end)
    if visible_range is not None:
        ranges.append(visible_range)
    return ranges
