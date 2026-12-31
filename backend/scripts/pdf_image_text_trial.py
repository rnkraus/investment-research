"""Check the production path for text and tables in PDF images. The console shows counts only.

The default replays stored OCR readings through the rules and needs only the ignored
local-docs folder. --tools reads synthetic PDFs with the real PDFium and RapidOCR in the test
image. --archive compares the image search on all PDFs of the running app with PyMuPDF and
needs separate approval. No provider is called.
"""

import argparse
import json
import subprocess
import sys
from collections import Counter
from typing import Any, BinaryIO

from pydantic import BaseModel

from investment_research.modules.processing.image_reading import DocumentImageReader
from investment_research.modules.processing.image_text import (
    MAX_LINE_SIGNS,
    ImagePageText,
    OcrLine,
    OcrPage,
    OcrRequest,
    read_image_text,
)
from investment_research.modules.processing.page_images import (
    ImageSurvey,
    ImageSurveyRequest,
    PageImage,
    PageImageRequest,
    PageImageSide,
)
from investment_research.modules.processing.page_view import PageRegion
from investment_research.modules.processing.table_positions import Link, numbers
from scripts import compare_pdf_parsers as trial
from scripts import pdf_image_survey as images
from scripts.pdf_extractor_trial import FIXTURES
from scripts.pdf_ocr_trial import LOCAL
from scripts.pdf_table_trial import OCR_FILES, closest, expected

IMAGE = "investment-research-pdf-comparison:b2-image-text"
REFERENCES = {
    "first": "pdf-ocr-reference.json",
    "second": "pdf-ocr-reference-second.json",
    "third": "pdf-ocr-reference-third.json",
}
# The first run did not store the page shape. All its pages are slides.
SLIDE = 16 / 9
WIDTH = 2_000


def region(box: list[float]) -> PageRegion:
    left, top, right, bottom = (min(1.0, max(0.0, edge)) for edge in box)
    return PageRegion(left=left, top=top, right=right, bottom=bottom)


def reading(row: dict[str, Any]) -> OcrPage:
    return OcrPage(
        width=WIDTH,
        height=round(WIDTH / row.get("aspect", SLIDE)),
        lines=tuple(
            OcrLine(text=line[0], box=region(line[1:5]), signs=line[6][:MAX_LINE_SIGNS])
            for line in row["lines"]
        ),
    )


def replay(sample: str) -> dict[str, ImagePageText]:
    stored = json.loads((LOCAL / OCR_FILES[sample]).read_bytes())
    small = {row["page"]: row for row in stored["rapidocr-1500"]["pages"]}
    return {
        row["page"]: read_image_text(
            reading(row), reading(small[row["page"]]), [region(box) for box in row["regions"]]
        )
        for row in stored["rapidocr"]["pages"]
    }


def text_counts(page: ImagePageText, texts: list[str]) -> Counter[str]:
    shown, truth = numbers([page.text]), numbers(texts)
    return Counter(
        numbers=truth.total(),
        correct=(truth & shown).total(),
        wrong=(shown - truth).total(),
        gaps=page.gaps,
    )


def table_counts(page: ImagePageText, tables: list[dict[str, Any]]) -> Counter[str]:
    truth = expected(tables)
    rows, columns = {link.row for link in truth}, {link.column for link in truth}
    shown = Counter(
        Link(each.value, closest(each.row, rows), closest(each.column, columns))
        for each in page.values
    )
    return Counter(
        values=truth.total(),
        correct=(truth & shown).total(),
        wrong=(shown - truth).total(),
        unlinked=page.unlinked,
    )


class ContainerTools:
    """Run each step in its own container without network, like the two services."""

    def __init__(self, image: str) -> None:
        self.image = image

    def survey_images(self, content: BinaryIO, *, max_pages: int) -> ImageSurvey:
        body = content.read()
        request = ImageSurveyRequest(max_pdf_pages=max_pages, original_bytes=len(body))
        return ImageSurvey.model_validate_json(self.ask("survey", request, body))

    def render_page(
        self, content: BinaryIO, *, page_number: int, longest_side: PageImageSide, max_pages: int
    ) -> PageImage:
        body = content.read()
        request = PageImageRequest(
            page_number=page_number,
            longest_side=longest_side,
            max_pdf_pages=max_pages,
            original_bytes=len(body),
        )
        return PageImage.model_validate_json(self.ask("render", request, body))

    def read(self, image: PageImage) -> OcrPage:
        body = image.image_png
        request = OcrRequest(width=image.width, height=image.height, image_bytes=len(body))
        return OcrPage.model_validate_json(self.ask("read", request, body))

    def ask(self, step: str, request: BaseModel, body: bytes) -> bytes:
        return trial.isolated(self.image, request.model_dump_json().encode() + b"\n" + body, step)


def synthetic(image: str) -> dict[str, Any]:
    """Read the synthetic PDFs from the original to the page text."""
    surfaces = json.loads((FIXTURES / "visual-v1.json").read_bytes())["surfaces"]
    tools = ContainerTools(image)
    result: dict[str, Any] = {"problems": []}
    for name, kinds in images.EXPECTED.items():
        original = (FIXTURES / f"{name}.pdf").read_bytes()
        reader = DocumentImageReader(tools, tools, max_pdf_pages=250)
        pages = reader.survey(original).pages
        expected = [n for n, kind in enumerate(kinds, 1) if kind in images.UNREAD]
        if [page.page_number for page in pages] != expected:
            result["problems"].append(f"{name}: unexpected pages")
        for page in pages:
            texts = [
                region[0]
                for surface in surfaces
                if surface["file"] == f"{name}.pdf" and surface["page"] == page.page_number
                for region in surface["regions"].values()
            ]
            # The reference holds only a part of the text, so other numbers are not wrong.
            counts = text_counts(reader.read_page(original, page).text, texts)
            del counts["wrong"]
            result[f"{name} page {page.page_number}"] = counts
    return result


def archive(image: str) -> dict[str, Any]:
    """Compare the pages found by PDFium with those of the survey behind the OCR tests."""
    docs, _, files = trial.inputs()
    pdfs = [doc for doc in docs if doc.blocks[0].document_version_id in files]
    tools = ContainerTools(image)
    totals: Counter[str] = Counter()
    different, failed = [], []
    for position, doc in enumerate(pdfs, 1):
        original = trial.original(doc, *files[doc.blocks[0].document_version_id])
        request = ImageSurveyRequest(max_pdf_pages=250, original_bytes=len(original))
        try:
            answer = images.ask(image, original, [])
            survey = ImageSurvey.model_validate_json(tools.ask("survey", request, original))
        except subprocess.SubprocessError as error:
            failed.append(f"PDF {position}: {type(error).__name__}")
            continue
        # Text drawn as shapes is not part of the OCR path.
        known = {
            number
            for number, kind in enumerate(answer["kinds"], 1)
            if kind in ("only_image", "image_beside_text")
        }
        found = {page.page_number for page in survey.pages}
        totals.update(pdfs=1, both=len(known & found))
        totals.update(only_pymupdf=len(known - found), only_pdfium=len(found - known))
        if known != found:
            different.append(f"PDF {position}: pages {sorted(known ^ found)}")
    return {"pages": totals, "different": different, "problems": failed}


def stored() -> dict[str, Any]:
    pages = {sample: replay(sample) for sample in OCR_FILES}
    result: dict[str, Any] = {"text": {}, "tables": {}}
    for sample, name in REFERENCES.items():
        total: Counter[str] = Counter()
        for entry in json.loads((LOCAL / name).read_bytes())["pages"]:
            found = pages[sample][f"PDF {entry['pdf']} page {entry['page']}"]
            total.update(text_counts(found, entry["texts"]))
        result["text"][sample] = total
    for entry in json.loads((LOCAL / "pdf-table-reference.json").read_bytes())["pages"]:
        page = f"PDF {entry['pdf']} page {entry['page']}"
        result["tables"][page] = table_counts(pages[entry["sample"]][page], entry["tables"])
    result["all tables"] = sum(result["tables"].values(), Counter())
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--tools", action="store_true")
    choice.add_argument("--archive", action="store_true")
    args = parser.parse_args()
    if args.tools:
        result = synthetic(trial.image_id(IMAGE))
    elif args.archive:
        result = archive(trial.image_id(IMAGE))
    else:
        result = stored()
    print(json.dumps(result, indent=1))
    if result.get("problems"):
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit(f"Image text check stopped ({type(error).__name__}). No retry.")
