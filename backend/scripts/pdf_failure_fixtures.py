"""Synthetic damaged and hostile PDFs. Generated in memory, never written to disk."""

import zlib
from collections.abc import Callable
from io import BytesIO
from typing import Literal, NamedTuple

from pypdf import PdfWriter

from scripts.pdf_financial_fixtures import financial_pdf

TEXT = "Revenue $500"
DRAW = b"BT /F 12 Tf 40 700 Td (Revenue $500) Tj ET"
FONT = b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"
MIB = 1024**2


class Case(NamedTuple):
    # "text" must be read exactly, "reject" must fail safely, "bounded" may do either.
    expected: Literal["text", "reject", "bounded"]
    build: Callable[[], bytes]
    text: str = TEXT


def stream(data: bytes, entries: bytes = b"") -> bytes:
    return b"<<%s/Length %d>>stream\n%s\nendstream" % (entries, len(data), data)


def assemble(*objects: bytes) -> bytes:
    """Write numbered objects with a valid cross-reference table. Object 1 is the catalog."""
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, start)
    return bytes(out)


def single(
    content: bytes = DRAW,
    *extra: bytes,
    box: bytes = b"[0 0 612 792]",
    catalog: bytes = b"",
    page: bytes = b"",
    resources: bytes = b"",
    entries: bytes = b"",
) -> bytes:
    """One page. Extra objects start at number 6."""
    return assemble(
        b"<</Type/Catalog/Pages 2 0 R%s>>" % catalog,
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox%s/Contents 4 0 R%s/Resources<</Font<</F 5 0 R>>%s>>>>"
        % (box, page, resources),
        stream(content, entries),
        FONT,
        *extra,
    )


def pages(count: int, content: bytes = DRAW) -> bytes:
    kids = b" ".join(b"%d 0 R" % (number + 5) for number in range(count))
    page = b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 3 0 R"
    return assemble(
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[%s]/Count %d>>" % (kids, count),
        stream(content),
        FONT,
        *(page + b"/Resources<</Font<</F 4 0 R>>>>>>" for _ in range(count)),
    )


def encrypted(user: str) -> bytes:
    writer = PdfWriter(clone_from=financial_pdf(DRAW.decode()))
    writer.encrypt(user_password=user, owner_password="synthetic-owner", algorithm="RC4-128")
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def compressed_spaces(mebibytes: int) -> bytes:
    packer = zlib.compressobj(9)
    block = b" " * MIB
    return b"".join(packer.compress(block) for _ in range(mebibytes)) + packer.flush()


def many_characters() -> bytes:
    line = b"BT /F 6 Tf 10 700 Td (" + b"x" * 21_000 + b") Tj ET"
    return pages(100, line)


VALID = single()
CASES: dict[str, Case] = {
    "valid": Case("text", lambda: VALID),
    "blank": Case("text", lambda: single(b""), ""),
    "cropped": Case("text", lambda: single(page=b"/CropBox[0 0 100 100]")),
    "rotated": Case("text", lambda: single(page=b"/Rotate 90")),
    "active_content": Case(
        "text",
        lambda: single(
            DRAW,
            b"<</S/JavaScript/JS(app.alert\\(1\\))>>",
            catalog=b"/OpenAction 6 0 R",
            page=b"/AA<</O<</S/Launch/F(/bin/sh)>>>>",
        ),
    ),
    "image_bomb": Case(
        "text",
        lambda: single(
            DRAW + b" q 100 0 0 100 0 0 cm /I Do Q",
            stream(
                zlib.compress(b"\x00" * 64),
                b"/Type/XObject/Subtype/Image/Width 60000/Height 60000/ColorSpace/DeviceRGB"
                b"/BitsPerComponent 8/Filter/FlateDecode",
            ),
            resources=b"/XObject<</I 6 0 R>>",
        ),
    ),
    "empty": Case("reject", lambda: b""),
    "garbage": Case("reject", lambda: bytes(range(256)) * 64),
    "header_only": Case("reject", lambda: b"%PDF-1.7\n"),
    "no_pages": Case(
        "reject",
        lambda: assemble(b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[]/Count 0>>"),
    ),
    "encrypted_user": Case("reject", lambda: encrypted("synthetic-user")),
    "encrypted_owner": Case("reject", lambda: encrypted("")),
    "too_many_pages": Case("reject", lambda: pages(251)),
    "too_many_characters": Case("reject", many_characters),
    "oversized": Case("reject", lambda: VALID + b" " * (25 * MIB)),
    "truncated": Case("bounded", lambda: VALID[: len(VALID) * 3 // 4]),
    "broken_xref": Case("bounded", lambda: VALID.replace(b"startxref\n", b"startxref\n9")),
    "huge_page": Case("bounded", lambda: single(box=b"[0 0 1000000000 1000000000]")),
    "false_page_count": Case(
        "bounded", lambda: VALID.replace(b"/Count 1>>", b"/Count 2147483647>>")
    ),
    "cyclic_pages": Case(
        "bounded",
        lambda: assemble(
            b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Parent 2 0 R/Kids[2 0 R]/Count 1>>"
        ),
    ),
    "recursive_form": Case(
        "bounded",
        lambda: single(
            DRAW + b" /X Do",
            stream(
                b"/X Do",
                b"/Type/XObject/Subtype/Form/BBox[0 0 612 792]/Resources<</XObject<</X 6 0 R>>>>",
            ),
            resources=b"/XObject<</X 6 0 R>>",
        ),
    ),
    "deep_nesting": Case("bounded", lambda: single(b"[" * 200_000 + b"]" * 200_000 + b" " + DRAW)),
    "compression_bomb": Case(
        "bounded", lambda: single(compressed_spaces(700), entries=b"/Filter/FlateDecode")
    ),
}
