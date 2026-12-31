"""Synthetic financial text controls shared by parser tests and the offline comparison."""

from io import BytesIO

from pypdf import PdfWriter
from pypdf.generic import ContentStream, DictionaryObject, NameObject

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


def financial_pdf(*operations: str) -> BytesIO:
    """Write one page for every string of drawing operations."""
    writer = PdfWriter()
    for each in operations:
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
        stream = ContentStream(None, writer)
        stream.set_data(each.encode("ascii"))
        # Register an indirect stream. An inline stream is invalid and some readers skip it.
        page.replace_contents(stream)
    pdf = BytesIO()
    writer.write(pdf)
    pdf.seek(0)
    return pdf
