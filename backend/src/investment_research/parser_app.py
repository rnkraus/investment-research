"""Credential-free internal application for bounded media parsing."""

from io import BytesIO
from typing import Protocol

from fastapi import FastAPI, Request, Response
from starlette.concurrency import run_in_threadpool
from uvicorn import run

from investment_research.infrastructure.parsing.http_protocol import (
    MAX_PARSER_REQUEST_METADATA_BYTES,
    PARSER_HEALTH_PATH,
    PARSER_HTTP_PATH,
    PARSER_PAGE_VIEW_CONTENT_TYPE,
    PARSER_PAGE_VIEW_PATH,
    PARSER_REQUEST_CONTENT_TYPE,
    PARSER_REQUEST_METADATA_HEADER,
    PARSER_RESPONSE_CONTENT_TYPE,
    PARSER_V2_HTTP_PATH,
    PARSER_V2_REQUEST_CONTENT_TYPES,
    PARSER_V3_HTTP_PATH,
)
from investment_research.infrastructure.parsing.isolation import (
    IsolatedParseRunner,
    ParserCapacityError,
    ParserExecutionTimeoutError,
)
from investment_research.infrastructure.parsing.media import parser_for_profile
from investment_research.infrastructure.parsing.pdfium import pdfium_installed
from investment_research.infrastructure.parsing.pypdf import PypdfDocumentParser
from investment_research.modules.processing.contracts import (
    PDF_PARSER_CONFIG_VERSION_V1,
    ParsedDocument,
    ParsedDocumentV2,
    ParserFailureCode,
    ParserFailureV1,
    ParserFailureV2,
    ParserRequestV1,
    ParserRequestV2,
    ParserResponseV1,
    ParserResponseV2,
    parser_response_byte_limit,
    parser_response_v2_byte_limit,
)
from investment_research.modules.processing.page_view import (
    MAX_PAGE_VIEW_RESPONSE_BYTES,
    PageViewRequest,
)
from investment_research.modules.processing.ports import (
    DocumentParser,
    DocumentParserError,
    ParserLimitExceededError,
    ParserTransportError,
)
from investment_research.modules.sec.html_extraction import ExtractRequest
from investment_research.modules.sec.html_transfer import HtmlAdmission
from investment_research.settings import ParserSettings, get_parser_settings

READ_CHUNK_BYTES = 64 * 1024


class V2ParseRunner(Protocol):
    """Structural boundary used to test HTTP behavior independently of processes."""

    def parse(self, body: bytes, request: ParserRequestV2) -> ParsedDocumentV2:
        """Return one validated v2 document or raise an application-owned error."""


def _json_response(
    model: ParserFailureV1 | ParserResponseV1 | ParserFailureV2 | ParserResponseV2,
    *,
    status_code: int,
) -> Response:
    """Serialize one bounded protocol model with the exact response media type."""

    return Response(
        content=model.model_dump_json(),
        status_code=status_code,
        media_type=PARSER_RESPONSE_CONTENT_TYPE,
    )


def _failure(code: ParserFailureCode, *, status_code: int) -> Response:
    """Return one safe failure category without input or implementation details."""

    return _json_response(ParserFailureV1(code=code), status_code=status_code)


def _failure_v2(code: ParserFailureCode, *, status_code: int) -> Response:
    """Return one safe v2 failure category without input or implementation details."""

    return _json_response(ParserFailureV2(code=code), status_code=status_code)


def _parse_metadata(request: Request) -> ParserRequestV1 | None:
    """Validate the small ASCII JSON metadata header without reading the PDF body."""

    raw_metadata = request.headers.get(PARSER_REQUEST_METADATA_HEADER)
    if raw_metadata is None:
        return None
    try:
        encoded_metadata = raw_metadata.encode("ascii")
    except UnicodeEncodeError:
        return None
    if len(encoded_metadata) > MAX_PARSER_REQUEST_METADATA_BYTES:
        return None
    try:
        return ParserRequestV1.model_validate_json(encoded_metadata)
    except ValueError:
        return None


def _parse_metadata_v2(request: Request) -> ParserRequestV2 | None:
    """Validate one bounded ASCII v2 metadata header without reading the body."""

    raw_metadata = request.headers.get(PARSER_REQUEST_METADATA_HEADER)
    if raw_metadata is None:
        return None
    try:
        encoded_metadata = raw_metadata.encode("ascii")
    except UnicodeEncodeError:
        return None
    if len(encoded_metadata) > MAX_PARSER_REQUEST_METADATA_BYTES:
        return None
    try:
        return ParserRequestV2.model_validate_json(encoded_metadata)
    except ValueError:
        return None


def _page_view_metadata(request: Request) -> PageViewRequest | None:
    """Validate one bounded ASCII page request header without reading the body."""

    headers = request.headers.getlist(PARSER_REQUEST_METADATA_HEADER)
    if len(headers) != 1 or len(headers[0]) > MAX_PARSER_REQUEST_METADATA_BYTES:
        return None
    try:
        return PageViewRequest.model_validate_json(headers[0].encode("ascii"))
    except ValueError:
        return None


def _declared_request_size(request: Request) -> int | None:
    """Parse one non-negative Content-Length or report invalid input as negative."""

    raw_length = request.headers.get("Content-Length")
    if raw_length is None:
        return None
    try:
        length = int(raw_length)
    except ValueError:
        return -1
    return length if length >= 0 else -1


async def _read_request_body(request: Request, *, maximum_bytes: int) -> bytes | None:
    """Read at most one configured body plus the first observed overflow chunk."""

    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > maximum_bytes:
            return None
    return bytes(body)


def create_parser_app(
    settings: ParserSettings | None = None,
    parser: DocumentParser | None = None,
    v2_runner: V2ParseRunner | None = None,
) -> FastAPI:
    """Create the private parser application without loading application settings."""

    active_settings = settings or get_parser_settings()
    active_parser = parser or PypdfDocumentParser()
    isolated = IsolatedParseRunner(
        timeout_seconds=active_settings.child_timeout_seconds,
        max_concurrent_children=active_settings.max_concurrent_children,
    )
    active_v2_runner = v2_runner or isolated
    application = FastAPI(
        title="Investment Research Internal Parser",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @application.get(PARSER_HEALTH_PATH, include_in_schema=False)
    async def parser_health() -> Response:
        """Confirm only that the private parser listener can accept requests."""

        return Response(content="ok", media_type="text/plain")

    @application.post(PARSER_HTTP_PATH, include_in_schema=False)
    async def parse_document(request: Request) -> Response:
        content_type = request.headers.get("Content-Type", "").partition(";")[0].strip().lower()
        if content_type != PARSER_REQUEST_CONTENT_TYPE:
            return _failure("invalid_request", status_code=415)

        metadata = _parse_metadata(request)
        if metadata is None:
            return _failure("invalid_request", status_code=400)
        if (
            metadata.parser_version != active_parser.parser_version
            or metadata.parser_config_version != PDF_PARSER_CONFIG_VERSION_V1
            or metadata.limits.max_pages > active_settings.max_pdf_pages
            or metadata.limits.max_extracted_characters > active_settings.max_extracted_characters
        ):
            return _failure("invalid_request", status_code=400)

        declared_size = _declared_request_size(request)
        if declared_size is not None and declared_size < 0:
            return _failure("invalid_request", status_code=400)
        if declared_size is not None and declared_size > active_settings.max_request_bytes:
            return _failure("request_too_large", status_code=413)

        body = await _read_request_body(
            request,
            maximum_bytes=active_settings.max_request_bytes,
        )
        if body is None:
            return _failure("request_too_large", status_code=413)

        try:
            document = await run_in_threadpool(
                active_parser.parse,
                BytesIO(body),
                limits=metadata.limits,
            )
        except ParserLimitExceededError:
            return _failure("limit_exceeded", status_code=422)
        except DocumentParserError:
            return _failure("parse_failed", status_code=422)
        except Exception:
            return _failure("internal_error", status_code=500)

        if not isinstance(document, ParsedDocument):
            return _failure("internal_error", status_code=500)
        if (
            document.page_count > metadata.limits.max_pages
            or document.extracted_character_count > metadata.limits.max_extracted_characters
        ):
            return _failure("response_too_large", status_code=500)
        response = ParserResponseV1(
            parser_version=active_parser.parser_version,
            parser_config_version=PDF_PARSER_CONFIG_VERSION_V1,
            document=document,
        )
        response_body = response.model_dump_json().encode("utf-8")
        if len(response_body) > parser_response_byte_limit(metadata.limits):
            return _failure("response_too_large", status_code=500)
        return Response(
            content=response_body,
            status_code=200,
            media_type=PARSER_RESPONSE_CONTENT_TYPE,
        )

    @application.post(PARSER_V3_HTTP_PATH, include_in_schema=False)
    async def parse_sec_original(request: Request) -> Response:
        if (
            request.headers.getlist("content-type") != ["text/html"]
            or "content-encoding" in request.headers
        ):
            return _failure_v2("invalid_request", status_code=415)
        try:
            [header] = request.headers.getlist(PARSER_REQUEST_METADATA_HEADER)
            if len(header) > MAX_PARSER_REQUEST_METADATA_BYTES:
                raise ValueError
            raw = header.encode("ascii")
            metadata: HtmlAdmission | ExtractRequest
            try:
                metadata = HtmlAdmission.decode(raw)
            except ValueError:
                metadata = ExtractRequest.decode(raw)
        except ValueError, RecursionError:
            return _failure_v2("invalid_request", status_code=400)
        size = (
            metadata.transfer_size
            if isinstance(metadata, HtmlAdmission)
            else metadata.original_size
        )
        if (
            request.headers.getlist("content-length") != [str(size)]
            or "transfer-encoding" in request.headers
            or not size <= metadata.limit <= active_settings.max_request_bytes
            or metadata.character_limit > active_settings.max_extracted_characters
        ):
            return _failure_v2("invalid_request", status_code=400)
        body = await _read_request_body(request, maximum_bytes=size)
        if body is None or len(body) != size:
            return _failure_v2("invalid_request", status_code=400)
        try:
            if isinstance(metadata, ExtractRequest):
                result_html = await run_in_threadpool(isolated.extract, body, metadata)
                return Response(
                    result_html.model_dump_json(), media_type=PARSER_RESPONSE_CONTENT_TYPE
                )
            result = await run_in_threadpool(isolated.admit, body, metadata)
        except ParserTransportError, ParserCapacityError, ParserExecutionTimeoutError:
            return _failure_v2("internal_error", status_code=503)
        except DocumentParserError:
            return _failure_v2("parse_failed", status_code=422)
        return Response(result.model_dump_json(), media_type=PARSER_RESPONSE_CONTENT_TYPE)

    @application.post(PARSER_V2_HTTP_PATH, include_in_schema=False)
    async def parse_document_v2(request: Request) -> Response:
        """Validate and execute one media-aware parse in a terminable child."""

        content_type = request.headers.get("Content-Type", "").partition(";")[0].strip().lower()
        if content_type not in PARSER_V2_REQUEST_CONTENT_TYPES:
            return _failure_v2("invalid_request", status_code=415)

        metadata = _parse_metadata_v2(request)
        if metadata is None or metadata.media_type != content_type:
            return _failure_v2("invalid_request", status_code=400)
        if (
            parser_for_profile(metadata.parser_version, metadata.parser_config_version) is None
            or metadata.max_input_bytes > active_settings.max_request_bytes
            or metadata.max_extracted_characters > active_settings.max_extracted_characters
            or (
                metadata.max_pdf_pages is not None
                and metadata.max_pdf_pages > active_settings.max_pdf_pages
            )
        ):
            return _failure_v2("invalid_request", status_code=400)

        declared_size = _declared_request_size(request)
        if declared_size is not None and declared_size < 0:
            return _failure_v2("invalid_request", status_code=400)
        maximum_input_bytes = min(
            metadata.max_input_bytes,
            active_settings.max_request_bytes,
        )
        if declared_size is not None and declared_size > maximum_input_bytes:
            return _failure_v2("request_too_large", status_code=413)

        body = await _read_request_body(request, maximum_bytes=maximum_input_bytes)
        if body is None:
            return _failure_v2("request_too_large", status_code=413)

        try:
            document = await run_in_threadpool(active_v2_runner.parse, body, metadata)
        except ParserExecutionTimeoutError:
            return _failure_v2("timeout", status_code=504)
        except ParserCapacityError:
            return _failure_v2("internal_error", status_code=503)
        except ParserLimitExceededError:
            return _failure_v2("limit_exceeded", status_code=422)
        except DocumentParserError:
            return _failure_v2("parse_failed", status_code=422)
        except ParserTransportError:
            return _failure_v2("internal_error", status_code=500)
        except Exception:
            return _failure_v2("internal_error", status_code=500)

        if not _v2_document_within_request(document, metadata):
            return _failure_v2("response_too_large", status_code=500)
        response = ParserResponseV2(
            parser_version=metadata.parser_version,
            parser_config_version=metadata.parser_config_version,
            document=document,
        )
        response_body = response.model_dump_json().encode("utf-8")
        if len(response_body) > parser_response_v2_byte_limit(metadata):
            return _failure_v2("response_too_large", status_code=500)
        return Response(
            content=response_body,
            status_code=200,
            media_type=PARSER_RESPONSE_CONTENT_TYPE,
        )

    @application.post(PARSER_PAGE_VIEW_PATH, include_in_schema=False)
    async def view_page(request: Request) -> Response:
        """Render one page and locate one passage in a terminable child."""

        if request.headers.getlist("content-type") != [PARSER_PAGE_VIEW_CONTENT_TYPE]:
            return _failure_v2("invalid_request", status_code=415)
        metadata = _page_view_metadata(request)
        if (
            metadata is None
            or not pdfium_installed()
            or metadata.original_bytes > active_settings.max_request_bytes
            or metadata.max_pdf_pages > active_settings.max_pdf_pages
        ):
            return _failure_v2("invalid_request", status_code=400)
        size = metadata.passage_bytes + metadata.original_bytes
        if _declared_request_size(request) != size:
            return _failure_v2("invalid_request", status_code=400)
        body = await _read_request_body(request, maximum_bytes=size)
        if body is None or len(body) != size:
            return _failure_v2("invalid_request", status_code=400)

        try:
            view = await run_in_threadpool(isolated.view, body, metadata)
        except ParserExecutionTimeoutError:
            return _failure_v2("timeout", status_code=504)
        except ParserCapacityError:
            return _failure_v2("internal_error", status_code=503)
        except ParserLimitExceededError:
            return _failure_v2("limit_exceeded", status_code=422)
        except DocumentParserError:
            return _failure_v2("parse_failed", status_code=422)
        except Exception:
            return _failure_v2("internal_error", status_code=500)
        content = view.model_dump_json()
        if len(content) > MAX_PAGE_VIEW_RESPONSE_BYTES:
            return _failure_v2("response_too_large", status_code=500)
        return Response(content, media_type=PARSER_RESPONSE_CONTENT_TYPE)

    return application


def _v2_document_within_request(
    document: ParsedDocumentV2,
    request: ParserRequestV2,
) -> bool:
    """Recheck media-specific child output against the caller-owned ceilings."""

    if document.extracted_character_count > request.max_extracted_characters:
        return False
    if request.media_type == "application/pdf":
        return (
            document.kind == "PDF"
            and request.max_pdf_pages is not None
            and document.physical_page_count <= request.max_pdf_pages
        )
    return document.kind == "PASTED_TEXT"


def main() -> None:
    """Run the private parser listener from non-secret parser settings only."""

    settings = get_parser_settings()
    run(
        create_parser_app(settings),
        host=settings.parser_host,
        port=settings.parser_port,
        access_log=False,
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
