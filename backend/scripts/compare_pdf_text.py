"""B.2.2 native text and geometry experiment for frozen synthetic documents only."""

import argparse
import ctypes
import json
import re
import signal
import subprocess
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from importlib import import_module
from importlib.metadata import version
from io import BytesIO
from pathlib import Path
from time import perf_counter_ns
from typing import Any
from xml.etree import ElementTree

from scripts.compare_pdf_renderers import CGROUP, MANIFEST, engine_version

type Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class Word:
    text: str
    box: Box


@dataclass(frozen=True)
class Page:
    text: str
    words: tuple[Word, ...] | None = None
    preview: Page | None = None


def fold(text: str) -> str:
    return " ".join(text.split())


def enclosing(words: list[Word] | tuple[Word, ...]) -> Box:
    left, top, right, bottom = zip(*(word.box for word in words), strict=True)
    return min(left), min(top), max(right), max(bottom)


def overlap(a: Box, b: Box) -> float:
    def area(box: Box) -> float:
        x, y, right, bottom = box
        return max(0.0, right - x) * max(0.0, bottom - y)

    common = area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))
    return common / (area(a) + area(b) - common) if common else 0.0


def location_misses(
    words: tuple[Word, ...], regions: dict[str, list[Any]]
) -> dict[str, float | None]:
    """Score exact contiguous phrases. A detection cannot satisfy two reference regions."""
    candidates = []
    best: dict[str, float | None] = dict.fromkeys(regions)
    for key, (text, x, y, w, h) in regions.items():
        phrase = text.split()
        for i in range(len(words) - len(phrase) + 1):
            span = words[i : i + len(phrase)]
            if [word.text for word in span] == phrase:
                score = overlap(enclosing(span), (x, y, x + w, y + h))
                best[key] = max(score, best[key] or 0.0)
                if score >= 0.5:
                    candidates.append((score, key, i, i + len(phrase)))
    matched: set[str] = set()
    used: set[int] = set()
    for _, key, start, end in sorted(candidates, reverse=True):
        if key not in matched and used.isdisjoint(range(start, end)):
            used.update(range(start, end))
            matched.add(key)
    return {
        key: None if val is None else round(val, 3)
        for key, val in best.items()
        if key not in matched
    }


def pypdf(data: bytes) -> list[Page]:
    from investment_research.infrastructure.parsing.pypdf import PypdfDocumentParser
    from investment_research.modules.processing.contracts import ParserLimits

    limits = ParserLimits(max_pages=4, max_extracted_characters=3000)
    parsed = PypdfDocumentParser().parse(BytesIO(data), limits=limits)
    return [Page(p.text) for p in parsed.pages]


def mupdf(data: bytes) -> list[Page]:
    module = import_module("pymupdf")
    pages = []
    with module.open(stream=data, filetype="pdf") as doc:
        for page in doc:
            words = []
            for x, y, right, bottom, text, *_ in page.get_text("words"):
                rect = module.Rect(x, y, right, bottom) * page.rotation_matrix
                words.append(Word(text, (rect.x0, rect.y0, rect.x1, rect.y1)))
            pages.append(Page(page.get_text("text"), tuple(words)))
    return pages


def plumber(data: bytes) -> list[Page]:
    pages = []
    with import_module("pdfplumber").open(BytesIO(data)) as doc:
        for page in doc.pages:
            words = tuple(
                Word(w["text"], (w["x0"], w["top"], w["x1"], w["bottom"]))
                for w in page.extract_words()
            )
            pages.append(Page(page.extract_text(), words))
    return pages


def poppler(data: bytes) -> list[Page]:
    result = subprocess.run(
        ["pdftotext", "-bbox", "-", "-"], input=data, capture_output=True, check=True, timeout=5
    )
    pages = []
    for page in ElementTree.fromstring(result.stdout).iterfind(".//{*}page"):
        words = []
        for node in page.iterfind(".//{*}word"):
            x, y, right, bottom = (float(node.attrib[k]) for k in ("xMin", "yMin", "xMax", "yMax"))
            words.append(Word(node.text or "", (x, y, right, bottom)))
        pages.append(Page(" ".join(w.text for w in words), tuple(words)))
    return pages


def display_box(box: Box, rotation: int, height: float) -> Box:
    """The B.1 PDFs have zero-origin uncropped media boxes and two rotations."""
    x, y, right, top = box
    if rotation == 90:
        return y, x, top, right
    if rotation == 0:
        return x, height - top, right, height - y
    raise ValueError("Unexpected fixture rotation")


def pdfium_page(page: Any, text: Any) -> Page:
    raw = import_module("pypdfium2.raw")
    rotation, height = page.get_rotation(), page.get_height()
    chars = []
    breaks: set[int] = set()
    previous: tuple[float, float, float] | None = None
    for i in range(text.count_chars()):
        # Use PDFium's internal index for both APIs. The returned string can skip characters.
        char = chr(raw.FPDFText_GetUnicode(text, i))
        box = display_box(text.get_charbox(i), rotation, height) if not char.isspace() else None
        chars.append((char, box))
        if rotation or not char.isdecimal():
            previous = None
            continue
        x, y = ctypes.c_double(), ctypes.c_double()
        size = raw.FPDFText_GetFontSize(text, i)
        if not raw.FPDFText_GetCharOrigin(text, i, ctypes.byref(x), ctypes.byref(y)):
            previous = None
            continue
        if previous:
            px, py, old_size = previous
            if x.value > px and 0 < size < old_size and 0 < y.value - py < old_size:
                breaks.add(i)
        previous = x.value, y.value, size

    def assemble(split: set[int]) -> Page:
        words = []
        run: list[Word] = []
        for index, (letter, bounds) in enumerate(chars):
            if run and (bounds is None or index in split):
                words.append(Word("".join(c.text for c in run), enclosing(run)))
                run = []
            if bounds is not None:
                run.append(Word(letter, bounds))
        if run:
            words.append(Word("".join(c.text for c in run), enclosing(run)))
        return Page(" ".join(word.text for word in words), tuple(words))

    plain = assemble(set())
    original = text.get_text_range()
    if fold(original) != plain.text:
        raise ValueError("PDFium character stream differs from extracted text")
    return Page(original, plain.words, assemble(breaks))


def pdfium(data: bytes) -> list[Page]:
    pages = []
    with import_module("pypdfium2").PdfDocument(data) as doc:
        for i in range(len(doc)):
            page = doc[i]
            try:
                text = page.get_textpage()
                try:
                    pages.append(pdfium_page(page, text))
                finally:
                    text.close()
            finally:
                page.close()
    return pages


ENGINES = {
    "pypdf": pypdf,
    "pypdfium2": pdfium,
    "pymupdf": mupdf,
    "poppler": poppler,
    "pdfplumber": plumber,
}


def value_matches(text: str, values: list[str]) -> int:
    """Count complete occurrences per page, including independently repeated values."""
    total = 0
    for value, expected in Counter(values).items():
        pattern = rf"(?<![\w.+\u2212-]){re.escape(value)}(?!\w|\.\d)"
        total += min(expected, len(re.findall(pattern, fold(text))))
    return total


def score(
    surfaces: list[dict[str, Any]], pages: list[Page], controls: dict[str, Page]
) -> dict[str, object]:
    from scripts.pdf_financial_fixtures import CASES

    values = 0
    missing = {}
    localized = 0
    text_only = pages[0].words is None
    for surface, page in zip(surfaces, pages, strict=True):
        regions = surface["regions"]
        values += value_matches(
            page.text, [regions[c["value"]][0] for c in surface["cases"] if c["value"] is not None]
        )
        if page.words is not None and surface["kind"] not in ("mixed", "scan"):
            misses = location_misses(page.words, regions)
            localized += len(regions) - len(misses)
            missing[surface["kind"]] = misses
    # A panel-first reading would finish the first panel before the second title.
    by_kind = {s["kind"]: fold(p.text) for s, p in zip(surfaces, pages, strict=True)}
    chart = by_kind["parallel_charts"]
    first, last, second = (
        chart.find(t) for t in ("Operating cash flow", "605.5", "Capital returns")
    )
    return {
        "visible_values": values,
        "native_regions": None if text_only else localized,
        "missed_native_regions": None if text_only else missing,
        "panels_in_sequence": 0 <= first < last < second,
        "scan_empty": not by_kind["scan"],
        "merged_target": "$5001" in by_kind["footnote"],
        "financial_misses": {
            name: fold(page.text)
            for name, page in controls.items()
            if fold(page.text) != CASES[name][1]
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", choices=ENGINES)
    args = parser.parse_args()
    signal.alarm(20)
    raw = Path("visual-v1.json").read_bytes()
    if sha256(raw).hexdigest() != MANIFEST:
        raise ValueError("Wrong B.1 manifest")
    manifest = json.loads(raw)
    surfaces = [s for s in manifest["surfaces"] if "page" in s]
    inputs = {}
    for surface in surfaces:
        name = surface["file"]
        if name not in inputs:
            data = Path(name).read_bytes()
            if sha256(data).hexdigest() != manifest["sha256"][name]:
                raise ValueError("Wrong B.1 PDF")
            inputs[name] = data
    extract = ENGINES[args.engine]
    start = perf_counter_ns()
    pages = []
    for name, data in inputs.items():
        results = extract(data)
        numbers = [s["page"] for s in surfaces if s["file"] == name]
        if numbers != list(range(1, len(results) + 1)):
            raise ValueError("Unexpected page count or order")
        pages.extend(results)
    elapsed = (perf_counter_ns() - start) / 1e6
    peak = int((CGROUP / "memory.peak").read_text())
    cpu = int((CGROUP / "cpu.stat").read_text().splitlines()[0].split()[1])

    from scripts.pdf_financial_fixtures import CASES, financial_pdf

    controls = {}
    for key, (operations, _) in CASES.items():
        (control,) = extract(financial_pdf(operations).getvalue())
        controls[key] = control
    engine = args.engine
    report: dict[str, object] = {
        "engine": engine,
        "version": version(engine) if engine in ("pypdf", "pdfplumber") else engine_version(engine),
        "five_pages_ms": round(elapsed, 2),
        "container_cpu_ms": round(cpu / 1000, 2),
        "peak_mib": round(peak / 1024**2, 2),
        "baseline": score(surfaces, pages, controls),
    }
    if engine == "pypdfium2":
        report["raised_digit_preview"] = score(
            surfaces,
            [p.preview or p for p in pages],
            {key: p.preview or p for key, p in controls.items()},
        )
    print(json.dumps(report))


if __name__ == "__main__":
    main()
