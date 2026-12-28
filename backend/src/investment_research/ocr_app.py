"""Credential-free internal application that reads text in page images."""

from fastapi import FastAPI, Request, Response
from uvicorn import run

from investment_research.infrastructure.parsing.http_protocol import (
    OCR_HTTP_PATH,
    PARSER_HEALTH_PATH,
)
from investment_research.infrastructure.parsing.http_service import answer_in_child
from investment_research.infrastructure.parsing.isolation import IsolatedParseRunner
from investment_research.infrastructure.parsing.rapidocr import rapidocr_installed
from investment_research.modules.processing.image_text import MAX_OCR_RESPONSE_BYTES, OcrRequest
from investment_research.settings import OcrSettings, get_ocr_settings


def create_ocr_app(settings: OcrSettings | None = None) -> FastAPI:
    """Create the private OCR application without loading application settings."""

    active_settings = settings or get_ocr_settings()
    # One image at a time keeps the memory of the container predictable.
    isolated = IsolatedParseRunner(
        timeout_seconds=active_settings.child_timeout_seconds, max_concurrent_children=1
    )
    application = FastAPI(
        title="Investment Research Internal OCR",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @application.get(PARSER_HEALTH_PATH, include_in_schema=False)
    async def ocr_health() -> Response:
        """Confirm only that the private listener can accept requests."""

        return Response(content="ok", media_type="text/plain")

    def body_size(metadata: OcrRequest) -> int:
        return metadata.image_bytes if rapidocr_installed() else 0

    @application.post(OCR_HTTP_PATH, include_in_schema=False)
    async def read_image_text(request: Request) -> Response:
        """Read one page image in a terminable child."""

        return await answer_in_child(
            request, OcrRequest, body_size, isolated.read, MAX_OCR_RESPONSE_BYTES
        )

    return application


def main() -> None:
    """Run the private listener from non-secret settings only."""

    settings = get_ocr_settings()
    run(
        create_ocr_app(settings),
        host=settings.ocr_host,
        port=settings.ocr_port,
        access_log=False,
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
