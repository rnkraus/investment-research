"""Run one step of the production path for text in images. Runs offline in the test image."""

import sys
from contextlib import redirect_stdout
from pathlib import Path
from resource import RLIMIT_DATA, setrlimit

from pydantic import BaseModel

from investment_research.infrastructure.parsing.pdfium_images import render_image, survey_images
from investment_research.infrastructure.parsing.rapidocr import OCR_CHILD_BYTES, read_image
from investment_research.modules.processing.image_text import OcrRequest
from investment_research.modules.processing.page_images import ImageSurveyRequest, PageImageRequest

# The limit of the parser children in the application.
PDFIUM_CHILD_BYTES = 256 * 1024**2


def answer(step: str, max_bytes: int) -> None:
    """Apply the memory limit of the application, because native code may need more."""
    metadata = sys.stdin.buffer.readline(1_024)
    body = sys.stdin.buffer.read(max_bytes + 1)
    # macOS rejects this limit. Only unit tests run there.
    if Path("/proc/self/status").exists():
        limit = OCR_CHILD_BYTES if step == "read" else PDFIUM_CHILD_BYTES
        setrlimit(RLIMIT_DATA, (limit, limit))
    result: BaseModel
    # Libraries may log to the output pipe.
    with redirect_stdout(sys.stderr):
        if step == "survey":
            result = survey_images(body, ImageSurveyRequest.model_validate_json(metadata))
        elif step == "render":
            result = render_image(body, PageImageRequest.model_validate_json(metadata))
        else:
            result = read_image(body, OcrRequest.model_validate_json(metadata))
    print(result.model_dump_json())
