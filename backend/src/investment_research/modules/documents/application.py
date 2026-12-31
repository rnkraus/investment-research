"""Application services for secure immutable document originals."""

import re
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from logging import getLogger
from tempfile import SpooledTemporaryFile
from typing import BinaryIO, Final, cast
from uuid import UUID, uuid4

from investment_research.modules.delivery.domain import OutboxEvent
from investment_research.modules.documents.contracts import (
    CaptureDocumentResult,
    DocumentCaptureMetadata,
    PastedTextCaptureInput,
    PdfCaptureInput,
)
from investment_research.modules.documents.domain import (
    Document,
    DocumentLifecycleState,
    DocumentVersion,
    OriginalArtifact,
    OriginalMediaType,
    StoredMediaType,
)
from investment_research.modules.documents.ports import (
    BinaryReadable,
    CaptureCommitUncertainError,
    CaptureUnitOfWork,
    CaptureUnitOfWorkFactory,
    DocumentReadUnitOfWorkFactory,
    ObjectNotFoundError,
    ObjectStorage,
    ObjectStorageError,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.application import (
    M0_0_PROCESSING_PROFILE,
    ProcessingProfile,
    create_captured_processing_run,
    html_processing_profile,
)
from investment_research.modules.processing.contracts import ProcessingJobV1
from investment_research.modules.processing.ports import (
    ProcessingDispatcher,
    ProcessingDispatchError,
    ProcessingOriginal,
)

PDF_HEADER_PATTERN: Final = re.compile(rb"%PDF-(?:1\.[0-9]|2\.0)")
PDF_HEADER_LENGTH: Final = 8
READ_CHUNK_SIZE: Final = 1024 * 1024
LOGGER = getLogger("investment_research.documents.capture")

type Clock = Callable[[], datetime]
type IdentifierFactory = Callable[[], UUID]
type CaptureTransaction = Callable[
    [CaptureDocumentResult, OriginalArtifact], AbstractContextManager[CaptureUnitOfWork]
]


class DocumentCaptureError(Exception):
    """Base error safe for translation at the API boundary."""


class UnsupportedDocumentTypeError(DocumentCaptureError):
    """Raised when upload metadata does not describe an allowed PDF."""


class InvalidPdfSignatureError(DocumentCaptureError):
    """Raised when content does not begin with a supported PDF signature."""


class InvalidPastedTextError(DocumentCaptureError):
    """Raised when pasted text cannot become one canonical plain-text original."""


class UploadTooLargeError(DocumentCaptureError):
    """Raised as soon as an upload exceeds its configured byte limit."""


class OriginalUnavailableError(Exception):
    """Hide whether document identifiers are unknown, foreign, or ineligible."""


class OriginalIntegrityError(Exception):
    """Raised when stored bytes no longer match canonical original metadata."""


@dataclass(slots=True)
class OriginalDownload:
    """Verified original plus safe response metadata and owned stream lifecycle."""

    media_type: OriginalMediaType
    byte_size: int
    filename: str
    _content: SpooledTemporaryFile[bytes]

    def iter_bytes(self) -> Generator[bytes]:
        """Yield bounded chunks and always close the prepared content afterward."""

        try:
            while chunk := self._content.read(READ_CHUNK_SIZE):
                yield chunk
        finally:
            self.close()

    def close(self) -> None:
        """Release memory or the private temporary file idempotently."""

        self._content.close()


@dataclass(slots=True)
class PreparedOriginal:
    """Validated immutable bytes plus the metadata required by common capture."""

    media_type: StoredMediaType
    filename_extension: str
    byte_size: int
    checksum_sha256: str
    content: SpooledTemporaryFile[bytes] | BytesIO


class OpenOriginalService:
    """Resolve and verify one eligible immutable original before download."""

    def __init__(
        self,
        *,
        object_storage: ObjectStorage,
        unit_of_work_factory: DocumentReadUnitOfWorkFactory,
    ) -> None:
        self._object_storage = object_storage
        self._unit_of_work_factory = unit_of_work_factory

    def open_original(
        self,
        context: WorkspaceContext,
        document_id: UUID,
        version_id: UUID,
    ) -> OriginalDownload:
        """Return verified content only for the active in-scope document version."""

        with self._unit_of_work_factory() as unit_of_work:
            original = unit_of_work.documents.get_original_artifact(
                context,
                document_id,
                version_id,
            )
        if original is None or not isinstance(original.media_type, OriginalMediaType):
            raise OriginalUnavailableError("original is unavailable")

        return self._prepare_download(
            context,
            original,
            filename=self._download_filename(document_id, version_id, original.media_type),
        )

    @contextmanager
    def open_for_processing(
        self,
        context: WorkspaceContext,
        document_version_id: UUID,
    ) -> Generator[ProcessingOriginal]:
        """Yield one verified typed original for an internal processing run."""

        with self._unit_of_work_factory() as unit_of_work:
            original = unit_of_work.documents.get_original_artifact_by_version_id(
                context,
                document_version_id,
            )
            title = unit_of_work.documents.get_current_title(context, document_version_id)
        if original is None or not isinstance(original.media_type, OriginalMediaType):
            raise OriginalUnavailableError("original is unavailable")

        download = self._prepare_download(
            context,
            original,
            filename=self._download_filename(
                None,
                document_version_id,
                original.media_type,
            ),
        )
        try:
            yield ProcessingOriginal(
                content=cast(BinaryIO, download._content),
                media_type="application/pdf"
                if original.media_type is OriginalMediaType.PDF
                else "text/plain",
                title=title,
            )
        finally:
            download.close()

    def _prepare_download(
        self,
        context: WorkspaceContext,
        original: OriginalArtifact,
        *,
        filename: str,
    ) -> OriginalDownload:
        """Copy and verify one canonical original into a private bounded spool."""

        prepared = SpooledTemporaryFile[bytes](
            max_size=min(original.byte_size, READ_CHUNK_SIZE),
            mode="w+b",
        )
        try:
            digest = sha256()
            byte_size = 0
            with self._object_storage.open(context, original.storage_key) as stored_file:
                while chunk := stored_file.read(READ_CHUNK_SIZE):
                    if not isinstance(chunk, bytes):
                        raise OriginalIntegrityError("stored original is not a binary stream")
                    byte_size += len(chunk)
                    if byte_size > original.byte_size:
                        raise OriginalIntegrityError("stored original exceeds its recorded size")
                    digest.update(chunk)
                    prepared.write(chunk)
        except ObjectNotFoundError as error:
            prepared.close()
            raise OriginalIntegrityError("stored original is unavailable") from error
        except BaseException:
            prepared.close()
            raise

        if byte_size != original.byte_size or digest.hexdigest() != original.checksum_sha256:
            prepared.close()
            raise OriginalIntegrityError("stored original does not match canonical metadata")

        prepared.seek(0)
        return OriginalDownload(
            media_type=OriginalMediaType(original.media_type),
            byte_size=original.byte_size,
            filename=filename,
            _content=prepared,
        )

    @staticmethod
    def _download_filename(
        document_id: UUID | None,
        version_id: UUID,
        media_type: OriginalMediaType,
    ) -> str:
        """Create a server-owned safe filename that matches the immutable media type."""

        extension = "pdf" if media_type is OriginalMediaType.PDF else "txt"
        prefix = f"document-{document_id}-" if document_id is not None else "document-"
        return f"{prefix}version-{version_id}.{extension}"


class CaptureDocumentService:
    """Validate and atomically record one immutable document capture."""

    def __init__(
        self,
        *,
        object_storage: ObjectStorage,
        unit_of_work_factory: CaptureUnitOfWorkFactory,
        max_upload_bytes: int,
        processing_dispatcher: ProcessingDispatcher,
        processing_profile: ProcessingProfile = M0_0_PROCESSING_PROFILE,
        pdf_profile: ProcessingProfile | None = None,
        review_sec_notices: bool = False,
        clock: Clock = lambda: datetime.now(UTC),
        identifier_factory: IdentifierFactory = uuid4,
    ) -> None:
        if max_upload_bytes < PDF_HEADER_LENGTH:
            raise ValueError(f"max_upload_bytes must be at least {PDF_HEADER_LENGTH} bytes")
        self._object_storage = object_storage
        self._unit_of_work_factory = unit_of_work_factory
        self._max_upload_bytes = max_upload_bytes
        self._processing_dispatcher = processing_dispatcher
        self._processing_profile = processing_profile
        self._pdf_profile = pdf_profile or processing_profile
        self._review_sec_notices = review_sec_notices
        self._clock = clock
        self._identifier_factory = identifier_factory

    def capture_pdf(
        self,
        context: WorkspaceContext,
        capture_input: PdfCaptureInput,
        content: BinaryReadable,
        *,
        transaction: CaptureTransaction | None = None,
    ) -> CaptureDocumentResult:
        """Validate, preserve, and record one PDF plus its processing intent."""

        self._validate_declared_type(capture_input)
        with SpooledTemporaryFile[bytes](
            max_size=min(self._max_upload_bytes, READ_CHUNK_SIZE),
            mode="w+b",
        ) as validated_content:
            byte_size, checksum = self._copy_validated_pdf(content, validated_content)
            validated_content.seek(0)
            return self._capture_prepared(
                context,
                capture_input,
                PreparedOriginal(
                    media_type=OriginalMediaType.PDF,
                    filename_extension="pdf",
                    byte_size=byte_size,
                    checksum_sha256=checksum,
                    content=validated_content,
                ),
                transaction=transaction,
            )

    def capture_sec_html(
        self,
        context: WorkspaceContext,
        capture_input: DocumentCaptureMetadata,
        content: bytes,
        *,
        transaction: CaptureTransaction,
    ) -> CaptureDocumentResult:
        """Internal SEC capture only. The mandatory transaction binds the parser receipt."""
        if not content or len(content) > min(4 * 1024 * 1024, self._max_upload_bytes):
            raise UploadTooLargeError("invalid SEC HTML size")
        with BytesIO(content) as stream:
            return self._capture_prepared(
                context,
                capture_input,
                PreparedOriginal(
                    media_type="text/html",
                    filename_extension="html",
                    byte_size=len(content),
                    checksum_sha256=sha256(content).hexdigest(),
                    content=stream,
                ),
                transaction=transaction,
            )

    def capture_text(
        self,
        context: WorkspaceContext,
        capture_input: PastedTextCaptureInput,
    ) -> CaptureDocumentResult:
        """Normalize, preserve, and record one pasted-text original."""

        normalized_text = capture_input.text.replace("\r\n", "\n").replace("\r", "\n")
        if "\x00" in normalized_text:
            raise InvalidPastedTextError("pasted text must not contain NUL")
        if not any(not character.isspace() for character in normalized_text):
            raise InvalidPastedTextError("pasted text must contain visible content")
        try:
            content_bytes = normalized_text.encode("utf-8", errors="strict")
        except UnicodeEncodeError as error:
            raise InvalidPastedTextError("pasted text must be valid Unicode") from error
        if len(content_bytes) > self._max_upload_bytes:
            raise UploadTooLargeError(
                f"document exceeds the {self._max_upload_bytes}-byte upload limit"
            )

        with SpooledTemporaryFile[bytes](
            max_size=min(self._max_upload_bytes, READ_CHUNK_SIZE),
            mode="w+b",
        ) as validated_content:
            validated_content.write(content_bytes)
            validated_content.seek(0)
            return self._capture_prepared(
                context,
                capture_input,
                PreparedOriginal(
                    media_type=OriginalMediaType.PLAIN_TEXT,
                    filename_extension="txt",
                    byte_size=len(content_bytes),
                    checksum_sha256=sha256(content_bytes).hexdigest(),
                    content=validated_content,
                ),
            )

    def _capture_prepared(
        self,
        context: WorkspaceContext,
        capture_input: DocumentCaptureMetadata,
        prepared: PreparedOriginal,
        *,
        transaction: CaptureTransaction | None = None,
    ) -> CaptureDocumentResult:
        """Store and commit one already validated canonical original."""

        captured_at = self._aware_utc_now()
        document_id = self._identifier_factory()
        document_version_id = self._identifier_factory()
        original_artifact_id = self._identifier_factory()
        processing_run_id = self._identifier_factory()
        storage_key = (
            f"workspaces/{context.workspace_id}/originals/{original_artifact_id}."
            f"{prepared.filename_extension}"
        )
        stored_object = self._object_storage.store_immutable(
            context,
            storage_key,
            prepared.content,
        )

        try:
            if (
                stored_object.storage_key != storage_key
                or stored_object.byte_size != prepared.byte_size
                or stored_object.checksum_sha256 != prepared.checksum_sha256
            ):
                raise ObjectStorageError("stored object verification failed")
            result = self._record_capture(
                context=context,
                capture_input=capture_input,
                captured_at=captured_at,
                document_id=document_id,
                document_version_id=document_version_id,
                original_artifact_id=original_artifact_id,
                processing_run_id=processing_run_id,
                storage_key=storage_key,
                media_type=prepared.media_type,
                byte_size=prepared.byte_size,
                checksum=prepared.checksum_sha256,
                transaction=transaction,
            )
        except CaptureCommitUncertainError:
            # A successful server commit can lose its acknowledgement. Never remove its original.
            raise
        except BaseException as capture_error:
            try:
                self._object_storage.discard_uncommitted(context, storage_key)
            except BaseException as cleanup_error:
                capture_error.add_note(
                    f"uncommitted object cleanup failed: {type(cleanup_error).__name__}"
                )
            raise

        self._dispatch_processing(context, result.processing_run_id)
        return result

    def _dispatch_processing(
        self,
        context: WorkspaceContext,
        processing_run_id: UUID,
    ) -> None:
        """Publish after commit while preserving canonical state on broker failure."""

        job = ProcessingJobV1.create(
            workspace_id=context.workspace_id,
            processing_run_id=processing_run_id,
        )
        try:
            self._processing_dispatcher.dispatch(job)
        except ProcessingDispatchError:
            LOGGER.warning(
                "processing.dispatch.failed",
                extra={
                    "workspace_id": context.workspace_id,
                    "job_id": processing_run_id,
                },
            )

    def _record_capture(
        self,
        *,
        context: WorkspaceContext,
        capture_input: DocumentCaptureMetadata,
        captured_at: datetime,
        document_id: UUID,
        document_version_id: UUID,
        original_artifact_id: UUID,
        processing_run_id: UUID,
        storage_key: str,
        media_type: StoredMediaType,
        byte_size: int,
        checksum: str,
        transaction: CaptureTransaction | None,
    ) -> CaptureDocumentResult:
        """Build and atomically commit canonical metadata for a stored object."""

        document = Document(
            id=document_id,
            workspace_id=context.workspace_id,
            document_type=capture_input.document_type,
            lifecycle_state=DocumentLifecycleState.ACTIVE,
            current_version_id=document_version_id,
            created_at=captured_at,
        )
        version = DocumentVersion(
            id=document_version_id,
            workspace_id=context.workspace_id,
            document_id=document_id,
            version_number=1,
            title=capture_input.title,
            language=capture_input.language,
            content_sha256=checksum,
            author_name=capture_input.author_name,
            username=capture_input.username,
            published_at=capture_input.published_at,
            available_at=capture_input.available_at,
            captured_at=captured_at,
        )
        original = OriginalArtifact(
            id=original_artifact_id,
            workspace_id=context.workspace_id,
            document_version_id=document_version_id,
            storage_key=storage_key,
            media_type=media_type,
            byte_size=byte_size,
            checksum_sha256=checksum,
            captured_at=captured_at,
        )
        profile = self._processing_profile
        if media_type == "text/html":
            profile = html_processing_profile(profile, review_notices=self._review_sec_notices)
        elif media_type == OriginalMediaType.PDF:
            profile = self._pdf_profile
        processing_run = create_captured_processing_run(
            context=context,
            document_version_id=document_version_id,
            processing_run_id=processing_run_id,
            created_at=captured_at,
            profile=profile,
        )

        result = CaptureDocumentResult(
            document_id=document_id,
            document_version_id=document_version_id,
            original_artifact_id=original_artifact_id,
            processing_run_id=processing_run_id,
            state=processing_run.state,
        )

        # Importers may join their own canonical records to this same transaction.
        scope = (
            self._unit_of_work_factory() if transaction is None else transaction(result, original)
        )
        with scope as unit_of_work:
            unit_of_work.documents.add_capture(context, document, version, original)
            if capture_input.company_selection:
                companies = unit_of_work.companies
                assigned = companies.resolve_selection(
                    context, capture_input.company_selection, captured_at
                )
                if assigned:
                    companies.apply_changes(
                        context,
                        document_id,
                        removed=set(),
                        added={company.company_id for company in assigned},
                        revision=1,
                        reviewed_at=captured_at,
                    )
            unit_of_work.processing.add_run(context, processing_run)
            unit_of_work.outbox.add_processing_event(
                context,
                OutboxEvent.for_processing(
                    workspace_id=context.workspace_id,
                    processing_run_id=processing_run_id,
                    created_at=captured_at,
                ),
            )

        return result

    @staticmethod
    def _validate_declared_type(capture_input: PdfCaptureInput) -> None:
        """Require both an allowed filename extension and declared media type."""

        if not capture_input.filename.casefold().endswith(".pdf"):
            raise UnsupportedDocumentTypeError("only .pdf files are supported")
        if capture_input.media_type.casefold() != OriginalMediaType.PDF.value:
            raise UnsupportedDocumentTypeError("only application/pdf is supported")

    def _copy_validated_pdf(
        self,
        source: BinaryReadable,
        destination: SpooledTemporaryFile[bytes],
    ) -> tuple[int, str]:
        """Copy a bounded PDF to a private spool while calculating its checksum."""

        header = self._read_header(source)
        if PDF_HEADER_PATTERN.fullmatch(header) is None:
            raise InvalidPdfSignatureError("content does not have a supported PDF signature")

        digest = sha256()
        digest.update(header)
        destination.write(header)
        byte_size = len(header)

        while chunk := source.read(READ_CHUNK_SIZE):
            if not isinstance(chunk, bytes):
                raise TypeError("document content must be opened in binary mode")
            byte_size += len(chunk)
            if byte_size > self._max_upload_bytes:
                raise UploadTooLargeError(
                    f"document exceeds the {self._max_upload_bytes}-byte upload limit"
                )
            digest.update(chunk)
            destination.write(chunk)

        return byte_size, digest.hexdigest()

    @staticmethod
    def _read_header(source: BinaryReadable) -> bytes:
        """Read a complete signature even when the source returns short chunks."""

        header = bytearray()
        while len(header) < PDF_HEADER_LENGTH:
            chunk = source.read(PDF_HEADER_LENGTH - len(header))
            if not isinstance(chunk, bytes):
                raise TypeError("document content must be opened in binary mode")
            if not chunk:
                break
            header.extend(chunk)
        return bytes(header)

    def _aware_utc_now(self) -> datetime:
        """Require an aware clock and normalize its instant before any write."""

        current_time = self._clock()
        if current_time.tzinfo is None or current_time.utcoffset() is None:
            raise RuntimeError("capture clock must return a timezone-aware datetime")
        return current_time.astimezone(UTC)
