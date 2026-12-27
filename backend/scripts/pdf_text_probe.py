"""One bounded PDF per offline benchmark container. Emit pages to a private pipe only."""

import ctypes
import signal
import sys
from collections import Counter
from importlib import import_module
from importlib.metadata import version
from io import BytesIO
from time import process_time_ns
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from investment_research.infrastructure.parsing.pypdf import PypdfDocumentParser
from investment_research.modules.processing.contracts import (
    ParsedDocument,
    ParsedPage,
    ParserLimits,
)
from investment_research.modules.processing.ports import (
    DocumentParserError,
    ParserLimitExceededError,
)

MAX_BYTES = 25 * 1024**2
LIMITS = ParserLimits(max_pages=250, max_extracted_characters=2_000_000)
FAILURES = {
    10: "input_limit",
    11: "parser_limit",
    12: "parser_rejected",
    13: "invalid_pages",
    15: "encoding",
    16: "encrypted_or_page_limit",
    17: "native_character_limit",
    18: "native_read_failure",
}


class Result(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    document: ParsedDocument = Field(repr=False)
    changes: dict[str, int] = Field(default_factory=dict)
    separators: int = Field(ge=0)
    unaligned_pages: int = Field(ge=0)
    cpu_ms: float = Field(ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def check_limits(self) -> Result:
        doc = self.document
        if (
            doc.page_count > LIMITS.max_pages
            or self.unaligned_pages > doc.page_count
            or doc.extracted_character_count > LIMITS.max_extracted_characters
            or self.separators > doc.extracted_character_count
        ):
            raise ValueError("invalid page output")
        return self


def corrected_page(
    raw: Any, text: Any, rotation: int, changes: Counter[str] | None = None
) -> tuple[str, int, int]:
    """Apply B.2.2 only to aligned character indices. Preserve line and paragraph breaks."""
    original: str = text.get_text_range()
    if rotation or not original:
        return original, 0, 0
    if text.count_chars() != len(original):
        return original, 0, 1
    positions: list[int] = []
    for i in range(1, len(original)):
        if not (original[i - 1].isdecimal() and original[i].isdecimal()):
            continue
        if any(raw.FPDFText_GetUnicode(text, j) != ord(original[j]) for j in (i - 1, i)):
            return original, 0, 1
        old_size = raw.FPDFText_GetFontSize(text, i - 1)
        if not 0 < raw.FPDFText_GetFontSize(text, i) < old_size:
            continue
        x, y, px, py = (ctypes.c_double() for _ in range(4))
        if (
            raw.FPDFText_GetCharOrigin(text, i, ctypes.byref(x), ctypes.byref(y))
            and raw.FPDFText_GetCharOrigin(text, i - 1, ctypes.byref(px), ctypes.byref(py))
            and x.value > px.value
            and 0 < y.value - py.value < old_size
        ):
            positions.append(i)
    if changes is not None:
        from scripts.pdfium_layout import refine

        original = refine(raw, text, original, changes, positions)
    elif positions:
        starts = [0, *positions]
        original = " ".join(
            original[start:end]
            for start, end in zip(starts, [*positions, len(original)], strict=True)
        )
    return original, len(positions), 0


def extract(data: bytes, engine: str) -> Result:
    started = process_time_ns()
    changes: Counter[str] = Counter()
    separators = unaligned = 0
    if engine == "pypdf" and version("pypdf") == "7.4.2":
        doc = PypdfDocumentParser().parse(BytesIO(data), limits=LIMITS)
    elif engine in ("pdfium", "layout") and version("pypdfium2") == "5.15.2":
        raw = import_module("pypdfium2.raw")
        pages = []
        remaining = LIMITS.max_extracted_characters
        with import_module("pypdfium2").PdfDocument(data) as pdf:
            if len(pdf) > LIMITS.max_pages or raw.FPDF_GetSecurityHandlerRevision(pdf) != -1:
                sys.exit(16)
            for index in range(len(pdf)):
                page = pdf[index]
                try:
                    text = page.get_textpage()
                    try:
                        if not 0 <= text.count_chars() <= remaining:
                            sys.exit(17)
                        value, added, skipped = corrected_page(
                            raw, text, page.get_rotation(), changes if engine == "layout" else None
                        )
                    finally:
                        text.close()
                finally:
                    page.close()
                value = value.replace("\r\n", "\n").replace("\r", "\n")
                remaining -= len(value)
                separators += added
                unaligned += skipped
                pages.append(ParsedPage(page_number=index + 1, text=value))
        doc = ParsedDocument(pages=tuple(pages))
    else:
        raise ValueError("unexpected engine")
    return Result(
        document=doc,
        changes=dict(changes),
        separators=separators,
        unaligned_pages=unaligned,
        cpu_ms=(process_time_ns() - started) / 1e6,
    )


if __name__ == "__main__":
    signal.alarm(30)
    if sys.argv[1:] == ["proof"]:
        from scripts.pdf_number_proof import render

        render(MAX_BYTES)
        sys.exit(0)
    body = sys.stdin.buffer.read(MAX_BYTES + 1)
    if not 0 < len(body) <= MAX_BYTES:
        sys.exit(10)
    try:
        sys.stdout.buffer.write(extract(body, sys.argv[1]).model_dump_json().encode())
    except ParserLimitExceededError:
        sys.exit(11)
    except DocumentParserError:
        sys.exit(12)
    except ValidationError:
        sys.exit(13)
    except UnicodeError:
        sys.exit(15)
    except Exception:
        sys.exit(18)
