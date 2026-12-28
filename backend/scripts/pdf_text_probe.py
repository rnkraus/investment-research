"""One bounded PDF per offline benchmark container. Emit pages to a private pipe only."""

import json
import signal
import subprocess
import sys
from collections import Counter
from hashlib import sha256
from importlib import import_module
from importlib.metadata import version
from io import BytesIO
from pathlib import Path
from resource import RLIMIT_DATA, RUSAGE_CHILDREN, getrusage, setrlimit
from time import process_time_ns
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from investment_research.infrastructure.parsing.pdfium_text import raised_digits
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
# Two children and their parent must fit into the 640 MiB parser container.
CHILD_MIB = 256
LIMITS = ParserLimits(max_pages=250, max_extracted_characters=2_000_000)
FAILURES = {
    10: "input_limit",
    11: "parser_limit",
    12: "parser_rejected",
    13: "invalid_pages",
    15: "encoding",
    16: "encrypted_or_page_count",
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
    positions = raised_digits(raw, text, original)
    if positions is None:
        return original, 0, 1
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
    elif engine in ("pdfium", "layout", "v3") and version("pypdfium2") == "5.16.1":
        raw = import_module("pypdfium2.raw")
        pages = []
        remaining = LIMITS.max_extracted_characters
        with import_module("pypdfium2").PdfDocument(data) as pdf:
            if (
                not 0 < len(pdf) <= LIMITS.max_pages
                or raw.FPDF_GetSecurityHandlerRevision(pdf) != -1
            ):
                sys.exit(16)
            for index in range(len(pdf)):
                page = pdf[index]
                try:
                    text = page.get_textpage()
                    try:
                        if not 0 <= text.count_chars() <= remaining:
                            sys.exit(17)
                        if engine == "v3":
                            from scripts.pdfium_extractor import extract_page

                            native = extract_page(raw, page, text)
                            value, added, skipped = native.text, native.raised, native.unaligned
                            changes.update(native.counts)
                        else:
                            value, added, skipped = corrected_page(
                                raw,
                                text,
                                page.get_rotation(),
                                changes if engine == "layout" else None,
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


def checked(body: bytes, engine: str) -> Result:
    """Convert every handled failure to one fixed, content-free exit code."""
    if not 0 < len(body) <= MAX_BYTES:
        sys.exit(10)
    try:
        return extract(body, engine)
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


def measure(body: bytes, engine: str) -> dict[str, object]:
    """Report the outcome without page text."""
    try:
        document = checked(body, engine).document
    except SystemExit as error:
        return {"outcome": FAILURES[int(str(error.code))]}
    folded = " ".join(word for page in document.pages for word in page.text.split())
    return {
        "outcome": "ok",
        "pages": document.page_count,
        "characters": document.extracted_character_count,
        "text_sha256": sha256(folded.encode()).hexdigest(),
    }


def own_peak() -> dict[str, float]:
    """Read this process alone. Linux rusage also includes the parent before exec."""
    status = Path("/proc/self/status")
    if not status.exists():
        return {}
    line = next(x for x in status.read_text().splitlines() if x.startswith("VmHWM:"))
    return {"peak_mib": round(int(line.split()[1]) / 1024, 1)}


def contain(body: bytes, engine: str) -> dict[str, object]:
    """Parse in one child. Report its end and resources even after a native crash."""
    command = [sys.executable, "-B", "-m", "scripts.pdf_text_probe", f"measure-{engine}"]
    before = getrusage(RUSAGE_CHILDREN)
    report: dict[str, object]
    try:
        child = subprocess.run(
            command, input=body, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20
        )
    except subprocess.TimeoutExpired:
        report = {"outcome": "timeout"}
    else:
        if child.returncode == 0:
            report = json.loads(child.stdout)
        else:
            report = {"outcome": "crash", "exit": child.returncode}
    after = getrusage(RUSAGE_CHILDREN)
    seconds = after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime
    report["cpu_ms"] = round(seconds * 1000, 1)
    if report["outcome"] in ("crash", "timeout"):
        # Upper bound in KiB on Linux. It includes the parent before exec.
        report["peak_mib"] = round(after.ru_maxrss / 1024, 1)
    return report


def contain_pair(data: bytes, engine: str) -> list[dict[str, object]]:
    """Parse the case, then the valid control sent before it, below one surviving parent."""
    size, _, rest = data.partition(b"\n")
    control, body = rest[: int(size)], rest[int(size) :]
    return [contain(body, engine), contain(control, engine)]


if __name__ == "__main__":
    signal.alarm(30)
    if sys.argv[1:] == ["proof"]:
        from scripts.pdf_number_proof import render

        render(MAX_BYTES)
        sys.exit(0)
    if sys.argv[1:] == ["locate"]:
        from scripts.pdfium_extractor import locate

        locate(MAX_BYTES)
        sys.exit(0)
    if sys.argv[1:] == ["pages"]:
        from scripts.pdf_page_proof import prove

        prove(MAX_BYTES)
        sys.exit(0)
    if sys.argv[1:] == ["images"]:
        from scripts.pdf_image_probe import survey

        survey(MAX_BYTES, LIMITS.max_pages)
        sys.exit(0)
    if sys.argv[1:] == ["ocr"]:
        from scripts.pdf_ocr_probe import recognize

        signal.alarm(40)
        recognize(MAX_BYTES)
        sys.exit(0)
    if sys.argv[1:] == ["table"]:
        from scripts.pdf_table_probe import find_tables

        signal.alarm(40)
        find_tables(MAX_BYTES)
        sys.exit(0)
    if sys.argv[1:] == ["cells"]:
        from scripts.pdf_cell_probe import find_cells

        signal.alarm(40)
        find_cells(MAX_BYTES)
        sys.exit(0)
    if sys.argv[1:] == ["view"]:
        from investment_research.infrastructure.parsing.pdfium_page import view_page
        from investment_research.modules.processing.page_view import PageViewRequest

        setrlimit(RLIMIT_DATA, (CHILD_MIB * 1024**2, CHILD_MIB * 1024**2))
        page_request = PageViewRequest.model_validate_json(sys.stdin.buffer.readline(1_024))
        page_body = sys.stdin.buffer.read(MAX_BYTES + page_request.passage_bytes + 1)
        sys.stdout.write(view_page(page_body, page_request).model_dump_json())
        sys.exit(0)
    if sys.argv[1:] in (["survey"], ["render"], ["read"]):
        from scripts.pdf_image_text_probe import answer

        signal.alarm(40)
        answer(sys.argv[1], MAX_BYTES)
        sys.exit(0)
    name = sys.argv[1]
    if name.startswith("contain-"):
        # The child enforces MAX_BYTES. Leave room for the control and an oversized case.
        data = sys.stdin.buffer.read(MAX_BYTES + 1024**2)
        print(json.dumps(contain_pair(data, name.removeprefix("contain-"))))
        sys.exit(0)
    body = sys.stdin.buffer.read(MAX_BYTES + 1)
    if name.startswith("measure-"):
        # macOS rejects this limit. Only unit tests run there.
        if Path("/proc/self/status").exists():
            setrlimit(RLIMIT_DATA, (CHILD_MIB * 1024**2, CHILD_MIB * 1024**2))
        print(json.dumps(measure(body, name.removeprefix("measure-")) | own_peak()))
        sys.exit(0)
    sys.stdout.buffer.write(checked(body, name).model_dump_json().encode())
