"""Read one page image with RapidOCR. Only a child of the OCR service may call it.

The settings are those of the OCR tests in eval/visual-evidence.md.
"""

from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from typing import Any, Final

from pydantic import ValidationError

from investment_research.modules.processing.image_text import (
    MAX_LINE_CHARACTERS,
    MAX_LINE_SIGNS,
    OcrLine,
    OcrPage,
    OcrRequest,
    Sign,
)
from investment_research.modules.processing.page_images import require_png_size
from investment_research.modules.processing.page_view import PageRegion
from investment_research.modules.processing.ports import (
    DocumentParserError,
    ParserLimitExceededError,
)

RAPIDOCR_VERSION = "3.10.1"
# One child and its parent must fit into the 1.5 GiB OCR container.
OCR_CHILD_BYTES: Final = 1_280 * 1024**2


def rapidocr_installed() -> bool:
    """Check package metadata only. Never load native code in a long-lived process."""

    try:
        return version("rapidocr") == RAPIDOCR_VERSION
    except PackageNotFoundError:
        return False


def read_image(body: bytes, request: OcrRequest) -> OcrPage:
    """Return the text lines of one image. Words get no correction."""

    if len(body) != request.image_bytes:
        raise DocumentParserError("image does not match its declared size")
    try:
        # The declared size limits the memory before a library decodes the image.
        require_png_size(body, request.width, request.height)
    except ValueError as error:
        raise DocumentParserError("image does not match its declared size") from error
    gray = decode_gray(body)
    if gray is None or gray.shape != (request.height, request.width):
        raise DocumentParserError("image could not be decoded safely")

    result = create_engine()(body)
    if result.boxes is None or result.txts is None:
        return OcrPage(width=request.width, height=request.height, lines=())
    lines = []
    for box, text in zip(result.boxes, result.txts, strict=True):
        line = _line(box, text, gray)
        if line is not None:
            lines.append(line)
    try:
        return OcrPage(width=request.width, height=request.height, lines=tuple(lines))
    except ValidationError:
        raise ParserLimitExceededError("image has too much text") from None


def create_engine() -> Any:
    """Use one thread, because the service has one CPU."""

    return import_module("rapidocr").RapidOCR(
        params={
            "Global.log_level": "critical",
            "EngineConfig.onnxruntime.intra_op_num_threads": 1,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
    )


def decode_gray(image: bytes) -> Any:
    cv2: Any = import_module("cv2")
    pixels = import_module("numpy").frombuffer(image, dtype="uint8")
    return cv2.imdecode(pixels, cv2.IMREAD_GRAYSCALE)


def signs_of(gray: Any, box: PageRegion) -> tuple[Sign, ...]:
    """Return the edges of the separate signs of one line in pixels."""

    cv2: Any = import_module("cv2")
    height, width = gray.shape
    crop = gray[
        int(box.top * height) : int(box.bottom * height) + 1,
        int(box.left * width) : int(box.right * width) + 1,
    ]
    _, ink = cv2.threshold(crop, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    # Light text on a dark background.
    if ink.mean() > 127:
        ink = 255 - ink
    _, _, stats, _ = cv2.connectedComponentsWithStats(ink)
    return tuple((int(x), int(y), int(x + w), int(y + h)) for x, y, w, h, _ in stats[1:])


def _line(box: Any, text: str, gray: Any) -> OcrLine | None:
    height, width = gray.shape
    xs = [min(1.0, max(0.0, float(point[0]) / width)) for point in box]
    ys = [min(1.0, max(0.0, float(point[1]) / height)) for point in box]
    if not text.strip() or min(xs) >= max(xs) or min(ys) >= max(ys):
        return None
    if len(text) > MAX_LINE_CHARACTERS:
        # A shortened line could end inside a number.
        raise ParserLimitExceededError("image has too much text")
    region = PageRegion(left=min(xs), top=min(ys), right=max(xs), bottom=max(ys))
    signs = signs_of(gray, region) if any(sign.isdigit() for sign in text) else ()
    return OcrLine(text=text, box=region, signs=signs[:MAX_LINE_SIGNS])
