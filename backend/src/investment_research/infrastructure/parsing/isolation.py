"""Terminable child-process boundary for one untrusted parser input."""

import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from io import BytesIO
from multiprocessing import get_context
from multiprocessing.connection import Connection
from threading import BoundedSemaphore
from time import monotonic
from typing import Final

from pydantic import BaseModel, ValidationError

from investment_research.infrastructure.parsing.media import parser_for_profile
from investment_research.modules.processing.contracts import (
    PDFIUM_PARSER_CONFIG_VERSION,
    ParsedDocumentV2,
    ParserFailureCode,
    ParserFailureV2,
    ParserLimits,
    ParserRequestV2,
    ParserResponseV2,
)
from investment_research.modules.processing.image_text import (
    MAX_OCR_RESPONSE_BYTES,
    OcrPage,
    OcrRequest,
)
from investment_research.modules.processing.page_images import (
    MAX_PAGE_IMAGE_RESPONSE_BYTES,
    MAX_SURVEY_RESPONSE_BYTES,
    ImageSurvey,
    ImageSurveyRequest,
    PageImage,
    PageImageRequest,
)
from investment_research.modules.processing.page_view import (
    MAX_PAGE_VIEW_RESPONSE_BYTES,
    PageView,
    PageViewRequest,
)
from investment_research.modules.processing.ports import (
    DocumentParserError,
    ParserLimitExceededError,
    ParserProtocolError,
    ParserTransportError,
)
from investment_research.modules.sec.html_extraction import ExtractionResult, ExtractRequest
from investment_research.modules.sec.html_transfer import HtmlAdmission, HtmlReceipt

# Two children and their parent must fit into the 640 MiB parser container.
NATIVE_CHILD_BYTES: Final = 256 * 1024**2
SUCCESS_PREFIX: Final = b"S"
FAILURE_PREFIX: Final = b"F"
type ParseChildTarget = Callable[[Connection, bytes, str], None]


class ParserExecutionTimeoutError(ParserTransportError):
    """Report that a child exceeded its server-owned wall-clock deadline."""


class ParserCapacityError(ParserTransportError):
    """Report that all bounded parser child slots are currently occupied."""


@dataclass(slots=True)
class IsolatedParseRunner:
    """Run each parse in a fresh spawn child with bounded time and capacity."""

    timeout_seconds: int
    max_concurrent_children: int
    child_target: ParseChildTarget = field(
        default_factory=lambda: _parse_in_child,
        repr=False,
    )
    _capacity: BoundedSemaphore = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if self.timeout_seconds < 1:
            raise ValueError("parser child timeout must be positive")
        if self.max_concurrent_children < 1:
            raise ValueError("parser child capacity must be positive")
        self._capacity = BoundedSemaphore(self.max_concurrent_children)

    def parse(self, body: bytes, request: ParserRequestV2) -> ParsedDocumentV2:
        """Return validated child output or one safe application-owned error."""

        return _decode_child_result(self._run(body, request, self.child_target))

    def admit(self, body: bytes, request: HtmlAdmission) -> HtmlReceipt:
        payload = self._run(
            body, request, _admit_in_child, maximum=4097, timeout_seconds=self._html_timeout
        )
        if payload[:1] != SUCCESS_PREFIX:
            _decode_child_result(payload)
            raise ParserProtocolError("unexpected child response")
        try:
            receipt = HtmlReceipt.decode(payload[1:])
        except ValueError:
            raise ParserProtocolError("invalid receipt") from None
        if receipt.request != request:
            raise ParserProtocolError("unbound receipt")
        return receipt

    def extract(self, body: bytes, request: ExtractRequest) -> ExtractionResult:
        payload = self._run(
            body,
            request,
            _extract_in_child,
            maximum=request.response_limit + 1,
            timeout_seconds=self._html_timeout,
        )
        if payload[:1] != SUCCESS_PREFIX:
            _decode_child_result(payload)
            raise ParserProtocolError("unexpected child response")
        try:
            return ExtractionResult.checked(payload[1:], request)
        except ValueError, RecursionError:
            raise ParserProtocolError("invalid extraction") from None

    def view(self, body: bytes, request: PageViewRequest) -> PageView:
        """Render one page in a child. The body is the passage followed by the original."""

        view = self._run_model(
            body, request, _view_in_child, PageView, maximum=MAX_PAGE_VIEW_RESPONSE_BYTES + 1
        )
        if view.page_number != request.page_number:
            raise ParserProtocolError("unbound page view")
        return view

    def survey(self, body: bytes, request: ImageSurveyRequest) -> ImageSurvey:
        """Find images without readable text in a child."""

        maximum = MAX_SURVEY_RESPONSE_BYTES + 1
        return self._run_model(body, request, _survey_in_child, ImageSurvey, maximum=maximum)

    def render(self, body: bytes, request: PageImageRequest) -> PageImage:
        """Render one page for the OCR service in a child."""

        maximum = MAX_PAGE_IMAGE_RESPONSE_BYTES + 1
        image = self._run_model(body, request, _render_in_child, PageImage, maximum=maximum)
        if (image.page_number, image.longest_side) != (request.page_number, request.longest_side):
            raise ParserProtocolError("unbound page image")
        return image

    def read(self, body: bytes, request: OcrRequest) -> OcrPage:
        """Read the text of one page image in a child of the OCR service."""

        maximum = MAX_OCR_RESPONSE_BYTES + 1
        return self._run_model(body, request, _read_in_child, OcrPage, maximum=maximum)

    @property
    def _html_timeout(self) -> int:
        return min(20, self.timeout_seconds)

    def _run_model[T: BaseModel](
        self,
        body: bytes,
        request: BaseModel,
        target: ParseChildTarget,
        result: type[T],
        *,
        maximum: int,
    ) -> T:
        """Run one child and validate its complete JSON result."""

        payload = self._run(body, request, target, maximum=maximum)
        if payload[:1] != SUCCESS_PREFIX:
            _decode_child_result(payload)
            raise ParserProtocolError("unexpected child response")
        try:
            return result.model_validate_json(payload[1:])
        except ValidationError:
            raise ParserProtocolError("isolated parser child returned invalid output") from None

    def _run(
        self,
        body: bytes,
        request: BaseModel,
        target: ParseChildTarget,
        *,
        maximum: int | None = None,
        timeout_seconds: int | None = None,
    ) -> bytes:
        """Return the raw message of one child. Limit its size before copying it."""

        if not self._capacity.acquire(blocking=False):
            raise ParserCapacityError("isolated parser capacity is exhausted")

        context = get_context("spawn")
        receive_connection, send_connection = context.Pipe(duplex=False)
        process = context.Process(
            target=target,
            args=(send_connection, body, request.model_dump_json()),
            daemon=True,
        )
        try:
            process.start()
            deadline = monotonic() + (timeout_seconds or self.timeout_seconds)
            send_connection.close()
            if not receive_connection.poll(max(0.0, deadline - monotonic())):
                _terminate_and_reap(process)
                raise ParserExecutionTimeoutError("isolated parser deadline exceeded")

            try:
                payload = receive_connection.recv_bytes(maximum)
            except (EOFError, OSError) as error:
                raise ParserTransportError("isolated parser exited without a result") from error
            process.join(timeout=max(0.0, deadline - monotonic()))
            if process.is_alive():
                _terminate_and_reap(process)
                raise ParserExecutionTimeoutError("isolated parser deadline exceeded")
            if process.exitcode != 0:
                raise ParserTransportError("isolated parser child failed")
            return payload
        finally:
            if process.is_alive():
                _terminate_and_reap(process)
            receive_connection.close()
            send_connection.close()
            process.close()
            self._capacity.release()


def _extract_in_child(connection: Connection, body: bytes, serialized_request: str) -> None:
    try:
        from .sec_html import extract_original

        request = ExtractRequest.decode(serialized_request.encode("ascii"))
        raw = extract_original(body, request)
        connection.send_bytes(SUCCESS_PREFIX + raw)
    except Exception:
        _send_failure(connection, "parse_failed")
    finally:
        connection.close()


def _view_in_child(connection: Connection, body: bytes, serialized_request: str) -> None:
    from .pdfium_page import view_page

    _send_result(
        connection,
        lambda: view_page(body, PageViewRequest.model_validate_json(serialized_request)),
        NATIVE_CHILD_BYTES,
    )


def _survey_in_child(connection: Connection, body: bytes, serialized_request: str) -> None:
    from .pdfium_images import survey_images

    _send_result(
        connection,
        lambda: survey_images(body, ImageSurveyRequest.model_validate_json(serialized_request)),
        NATIVE_CHILD_BYTES,
    )


def _render_in_child(connection: Connection, body: bytes, serialized_request: str) -> None:
    from .pdfium_images import render_image

    _send_result(
        connection,
        lambda: render_image(body, PageImageRequest.model_validate_json(serialized_request)),
        NATIVE_CHILD_BYTES,
    )


def _read_in_child(connection: Connection, body: bytes, serialized_request: str) -> None:
    from .rapidocr import OCR_CHILD_BYTES, read_image

    _send_result(
        connection,
        lambda: read_image(body, OcrRequest.model_validate_json(serialized_request)),
        OCR_CHILD_BYTES,
    )


def _send_result(
    connection: Connection, operation: Callable[[], BaseModel], memory_bytes: int
) -> None:
    """Run native code under a memory limit. Send its result or one safe failure category."""

    try:
        _limit_native_memory(memory_bytes)
        connection.send_bytes(SUCCESS_PREFIX + operation().model_dump_json().encode("utf-8"))
    except ParserLimitExceededError:
        _send_failure(connection, "limit_exceeded")
    except DocumentParserError:
        _send_failure(connection, "parse_failed")
    except Exception:
        _send_failure(connection, "internal_error")
    finally:
        connection.close()


def _admit_in_child(connection: Connection, body: bytes, serialized_request: str) -> None:
    try:
        from .sec_admission import admit_html

        request = HtmlAdmission.decode(serialized_request.encode("ascii"))
        receipt = admit_html(body, request)
        connection.send_bytes(SUCCESS_PREFIX + receipt.model_dump_json().encode("ascii"))
    except Exception:
        _send_failure(connection, "parse_failed")
    finally:
        connection.close()


def _parse_in_child(
    connection: Connection,
    body: bytes,
    serialized_request: str,
) -> None:
    """Parse one body without returning input text or implementation details on failure."""

    try:
        request = ParserRequestV2.model_validate_json(serialized_request)
        parser = parser_for_profile(request.parser_version, request.parser_config_version)
        if parser is None:
            raise RuntimeError("parser profile is unavailable")
        if request.parser_config_version == PDFIUM_PARSER_CONFIG_VERSION:
            _limit_native_memory(NATIVE_CHILD_BYTES)
        document = parser.parse(
            BytesIO(body),
            limits=ParserLimits(
                max_pages=request.max_pdf_pages or 1,
                max_extracted_characters=request.max_extracted_characters,
            ),
            media_type=request.media_type,
        )
        response = ParserResponseV2(
            parser_version=request.parser_version,
            parser_config_version=request.parser_config_version,
            document=document,
        )
        connection.send_bytes(SUCCESS_PREFIX + response.model_dump_json().encode("utf-8"))
    except ParserLimitExceededError:
        _send_failure(connection, "limit_exceeded")
    except DocumentParserError:
        _send_failure(connection, "parse_failed")
    except Exception:
        _send_failure(connection, "internal_error")
    finally:
        connection.close()


def _limit_native_memory(maximum_bytes: int) -> None:
    """End this child before native allocations exhaust the shared container."""

    if sys.platform == "linux":
        from resource import RLIMIT_DATA, setrlimit

        setrlimit(RLIMIT_DATA, (maximum_bytes, maximum_bytes))


def _send_failure(connection: Connection, code: ParserFailureCode) -> None:
    """Serialize one bounded failure category across the private process pipe."""

    failure = ParserFailureV2(code=code)
    connection.send_bytes(FAILURE_PREFIX + failure.model_dump_json().encode("utf-8"))


def _decode_child_result(payload: bytes) -> ParsedDocumentV2:
    """Validate the complete child message before trusting its parsed content."""

    prefix, body = payload[:1], payload[1:]
    if prefix == SUCCESS_PREFIX:
        try:
            return ParserResponseV2.model_validate_json(body).document
        except ValidationError:
            raise ParserProtocolError("isolated parser child returned invalid output") from None
    if prefix == FAILURE_PREFIX:
        try:
            failure = ParserFailureV2.model_validate_json(body)
        except ValidationError:
            raise ParserProtocolError("isolated parser child returned invalid failure") from None
        if failure.code == "limit_exceeded":
            raise ParserLimitExceededError("isolated parser safety limit exceeded")
        if failure.code == "parse_failed":
            raise DocumentParserError("isolated parser rejected the document")
        raise ParserTransportError("isolated parser child failed internally")
    raise ParserProtocolError("isolated parser child returned an unknown message")


def _terminate_and_reap(process: object) -> None:
    """Terminate and synchronously reap one multiprocessing child."""

    if not hasattr(process, "terminate") or not hasattr(process, "join"):
        raise TypeError("parser process does not support termination")
    process.terminate()
    process.join()
