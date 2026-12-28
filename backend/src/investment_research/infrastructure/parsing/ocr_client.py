"""Bounded HTTP adapter from the trusted worker to the isolated OCR service."""

from dataclasses import dataclass

from investment_research.infrastructure.parsing.client import ask_service, require_private_origin
from investment_research.infrastructure.parsing.http_protocol import OCR_HTTP_PATH
from investment_research.modules.processing.image_text import (
    MAX_OCR_RESPONSE_BYTES,
    OcrPage,
    OcrRequest,
)
from investment_research.modules.processing.page_images import PageImage
from investment_research.modules.processing.ports import ParserProtocolError

# The service stops a page after 40 seconds and still has to answer.
OCR_REQUEST_TIMEOUT_SECONDS = 50


@dataclass(frozen=True, slots=True)
class HttpImageReader:
    """Send one page image. The service never receives the PDF."""

    endpoint_url: str
    timeout_seconds: int

    def __post_init__(self) -> None:
        require_private_origin(self.endpoint_url)
        if self.timeout_seconds < 1:
            raise ValueError("OCR timeout must be positive")

    def read(self, image: PageImage) -> OcrPage:
        """Return the untrusted lines of one image."""

        request = OcrRequest(
            width=image.width, height=image.height, image_bytes=len(image.image_png)
        )
        page = ask_service(
            self.endpoint_url,
            self.timeout_seconds,
            OCR_HTTP_PATH,
            image.image_png,
            request,
            OcrPage,
            MAX_OCR_RESPONSE_BYTES,
        )
        if (page.width, page.height) != (image.width, image.height):
            raise ParserProtocolError("OCR response does not match the requested image")
        return page
