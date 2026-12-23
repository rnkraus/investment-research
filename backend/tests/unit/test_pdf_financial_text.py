"""Financial text regression cases using only synthetic PDF drawing operations."""

from io import BytesIO

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from investment_research.infrastructure.parsing.isolation import IsolatedParseRunner
from investment_research.infrastructure.parsing.pypdf import PypdfDocumentParser
from investment_research.modules.processing.contracts import (
    M1_PARSER_CONFIG_VERSION,
    ParsedPdfDocument,
    ParserLimits,
    ParserRequestV2,
)
from investment_research.modules.processing.ports import ParserLimitExceededError

CASES = {
    "amount": (
        "BT /F 12 Tf 40 700 Td (Revenue $1,234.50, -12.5% and -$42) Tj ET",
        "Revenue $1,234.50, -12.5% and -$42",
    ),
    "columns": (
        "BT /F 12 Tf 40 700 Td (Revenue) Tj 120 0 Td ($500) Tj 100 0 Td ($420) Tj ET",
        "Revenue $500 $420",
    ),
    "split": ("BT /F 12 Tf 40 700 Td ($5) Tj (00) Tj ET", "$500"),
    "same_baseline": (
        "BT /F 12 Tf 40 700 Td ($50) Tj ET BT /F 9 Tf 60 700 Td (0) Tj ET",
        "$500",
    ),
    "footnote": (
        "BT /F 12 Tf 40 700 Td ($500) Tj ET "
        "BT /F 7 Tf 67 704 Td (1) Tj ET "
        "BT /F 12 Tf 71 700 Td ( million) Tj ET",
        "$500 1 million",
    ),
    "fraction": (
        "BT /F 12 Tf 40 700 Td (Rate 1) Tj ET "
        "BT /F 7 Tf 75.4 704 Td (1/2) Tj ET "
        "BT /F 12 Tf 85 700 Td (%) Tj ET",
        "Rate 1 1/2%",
    ),
    "inverted": (
        "1 0 0 -1 0 792 cm "
        "BT /F 15 Tf 1 0 0 -1 0 0 Tm 0 -14 Td (Term 30) Tj ET "
        "BT /F 9 Tf 1 0 0 -1 56.7 0 Tm 0 -8 Td (2) Tj ET "
        "BT /F 15 Tf 1 0 0 -1 61.7 0 Tm 0 -14 Td ( days) Tj ET",
        "Term 30 2 days",
    ),
}


def financial_pdf(operations: str) -> BytesIO:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F"): font})}
    )
    stream = DecodedStreamObject()
    stream.set_data(operations.encode("ascii"))
    page[NameObject("/Contents")] = stream
    pdf = BytesIO()
    writer.write(pdf)
    pdf.seek(0)
    return pdf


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
