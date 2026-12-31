"""Request handling shared by the private services that open untrusted content."""

from collections.abc import Callable

from fastapi import Request, Response
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from investment_research.infrastructure.parsing.http_protocol import (
    MAX_PARSER_REQUEST_METADATA_BYTES,
    PARSER_PAGE_VIEW_CONTENT_TYPE,
    PARSER_REQUEST_METADATA_HEADER,
    PARSER_RESPONSE_CONTENT_TYPE,
)
from investment_research.infrastructure.parsing.isolation import (
    ParserCapacityError,
    ParserExecutionTimeoutError,
)
from investment_research.modules.processing.contracts import ParserFailureCode, ParserFailureV2
from investment_research.modules.processing.ports import (
    DocumentParserError,
    ParserLimitExceededError,
    ParserTransportError,
)


def failure_response(code: ParserFailureCode, *, status_code: int) -> Response:
    """Return one safe v2 failure category without input or implementation details."""

    return Response(
        content=ParserFailureV2(code=code).model_dump_json(),
        status_code=status_code,
        media_type=PARSER_RESPONSE_CONTENT_TYPE,
    )


def declared_request_size(request: Request) -> int | None:
    """Parse one non-negative Content-Length or report invalid input as negative."""

    raw_length = request.headers.get("Content-Length")
    if raw_length is None:
        return None
    try:
        length = int(raw_length)
    except ValueError:
        return -1
    return length if length >= 0 else -1


async def read_request_body(request: Request, *, maximum_bytes: int) -> bytes | None:
    """Read at most one configured body plus the first observed overflow chunk."""

    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > maximum_bytes:
            return None
    return bytes(body)


def _metadata[T: BaseModel](request: Request, kind: type[T]) -> T | None:
    """Validate one bounded ASCII metadata header without reading the body."""

    headers = request.headers.getlist(PARSER_REQUEST_METADATA_HEADER)
    if len(headers) != 1 or len(headers[0]) > MAX_PARSER_REQUEST_METADATA_BYTES:
        return None
    try:
        return kind.model_validate_json(headers[0].encode("ascii"))
    except ValueError:
        return None


async def answer_in_child[T: BaseModel](
    request: Request,
    kind: type[T],
    body_size: Callable[[T], int],
    run_child: Callable[[bytes, T], BaseModel],
    maximum_bytes: int,
) -> Response:
    """Check one binary request and answer it in a terminable child.

    The body size is the exact one of an acceptable request, or zero.
    """

    if request.headers.getlist("content-type") != [PARSER_PAGE_VIEW_CONTENT_TYPE]:
        return failure_response("invalid_request", status_code=415)
    metadata = _metadata(request, kind)
    size = body_size(metadata) if metadata is not None else 0
    if metadata is None or not size or declared_request_size(request) != size:
        return failure_response("invalid_request", status_code=400)
    body = await read_request_body(request, maximum_bytes=size)
    if body is None or len(body) != size:
        return failure_response("invalid_request", status_code=400)

    try:
        result = await run_in_threadpool(run_child, body, metadata)
    except ParserExecutionTimeoutError:
        return failure_response("timeout", status_code=504)
    except ParserCapacityError:
        return failure_response("internal_error", status_code=503)
    except ParserLimitExceededError:
        return failure_response("limit_exceeded", status_code=422)
    except ParserTransportError:
        # The child crashed or could not start. That says nothing about the content.
        return failure_response("internal_error", status_code=500)
    except DocumentParserError:
        return failure_response("parse_failed", status_code=422)
    except Exception:
        return failure_response("internal_error", status_code=500)
    content = result.model_dump_json().encode("utf-8")
    if len(content) > maximum_bytes:
        return failure_response("response_too_large", status_code=500)
    return Response(content, media_type=PARSER_RESPONSE_CONTENT_TYPE)
