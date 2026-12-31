"""Financial text regression cases using only synthetic PDF drawing operations."""

import pytest

from investment_research.infrastructure.parsing.isolation import IsolatedParseRunner
from investment_research.infrastructure.parsing.pypdf import PypdfDocumentParser
from investment_research.modules.processing.contracts import (
    M1_PARSER_CONFIG_VERSION,
    ParsedPdfDocument,
    ParserLimits,
    ParserRequestV2,
)
from investment_research.modules.processing.ports import ParserLimitExceededError
from scripts.pdf_financial_fixtures import CASES, financial_pdf


@pytest.mark.parametrize("case", CASES)
def test_preserve_financial_text(case: str) -> None:
    operations, expected = CASES[case]
    result = PypdfDocumentParser().parse(
        financial_pdf(operations),
        limits=ParserLimits(max_pages=1, max_extracted_characters=1000),
    )
    assert " ".join(result.pages[0].text.split()) == expected


def test_separator_counts_toward_page_limit() -> None:
    operations, expected = CASES["footnote"]
    with pytest.raises(ParserLimitExceededError):
        PypdfDocumentParser().parse(
            financial_pdf(operations),
            limits=ParserLimits(max_pages=1, max_extracted_characters=len(expected) - 1),
        )


def test_isolated_pdf_preserves_financial_source_range() -> None:
    operations, expected = CASES["footnote"]
    body = financial_pdf(operations).getvalue()
    request = ParserRequestV2(
        media_type="application/pdf",
        parser_version=PypdfDocumentParser().parser_version,
        parser_config_version=M1_PARSER_CONFIG_VERSION,
        max_pdf_pages=1,
        max_input_bytes=len(body),
        max_extracted_characters=1000,
    )
    result = IsolatedParseRunner(10, 1).parse(body, request)
    assert isinstance(result, ParsedPdfDocument)
    (block,) = result.blocks
    assert block.page_number == 1
    assert block.text == expected[block.start_character : block.end_character] == expected
