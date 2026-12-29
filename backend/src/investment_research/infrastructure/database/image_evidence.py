"""Store the citable table rows of one page together with the image they were read from."""

from collections import defaultdict
from datetime import datetime
from io import BytesIO
from uuid import uuid5

from sqlalchemy import and_, select, update
from sqlalchemy.orm import Session

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.documents.ports import (
    ObjectAlreadyExistsError,
    ObjectStorage,
    ObjectStorageError,
    StoredObject,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.domain import (
    M0_DISABLED_DENSE_INDEX_CONFIG_VERSION,
    M0_DISABLED_EMBEDDING_CONFIG_VERSION,
    Chunk,
    ChunkSet,
    ProcessingRun,
    ProcessingState,
    StructureBlock,
    StructureBlockType,
)
from investment_research.modules.processing.image_evidence import (
    IMAGE_EVIDENCE_CHUNKER,
    IMAGE_EVIDENCE_PROFILE,
    image_evidence_run_id,
    image_storage_key,
)
from investment_research.modules.processing.image_evidence_build import (
    NativePage,
    build_image_evidence,
    image_search_words,
    image_unit_header,
    read_native_page,
)
from investment_research.modules.processing.image_evidence_persistence import ImageEvidenceRow
from investment_research.modules.processing.image_reading import PageReading
from investment_research.modules.processing.image_text_runs import ImageTextRun
from investment_research.modules.processing.page_images import PageImage
from investment_research.modules.processing.page_view import MAX_PAGE_IMAGE_BYTES, PAGE_VIEW_PIXELS
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ProcessingRunRow,
    StructureBlockRow,
)

# Leaves room for the parts of one page in the order of the document.
_PARTS_PER_PAGE = 1_000


def publish_image_evidence(
    db: Session,
    storage: ObjectStorage,
    context: WorkspaceContext,
    run: ImageTextRun,
    reading: PageReading,
    *,
    now: datetime,
) -> None:
    """Add the rows of one page while the caller holds the document and the run.

    The image is stored before the commit. A failed commit leaves an object without a row. The
    next try replaces it, and a permanent deletion removes it.
    """
    text, image = reading
    if max(image.width, image.height) > PAGE_VIEW_PIXELS or (
        len(image.image_png) > MAX_PAGE_IMAGE_BYTES
    ):
        return
    parts = build_image_evidence(text, _native_pages(db, run))
    if not parts:
        return
    key = image_storage_key(context.workspace_id, run.id, image.page_number)
    stored = _store(storage, context, key, image)
    chunk_set = _chunk_set(db, run, now)
    blocks = [
        StructureBlock(
            id=uuid5(chunk_set.id, f"block:{image.page_number}:{number}"),
            workspace_id=run.workspace_id,
            processing_run_id=chunk_set.processing_run_id,
            document_version_id=run.document_version_id,
            source_locator_kind=SourceLocatorKind.PDF_IMAGE_REGION,
            page_number=image.page_number,
            block_type=StructureBlockType.TABLE,
            ordinal=image.page_number * _PARTS_PER_PAGE + number,
            text=part.text,
            start_character=0,
            end_character=len(part.text),
            created_at=now,
        )
        for number, part in enumerate(parts)
    ]
    db.add_all(StructureBlockRow.from_domain(block) for block in blocks)
    db.flush()
    words, unit = image_search_words(text), image_unit_header(text)
    db.add_all(
        ChunkRow.from_domain(
            Chunk(
                id=uuid5(block.id, "chunk"),
                workspace_id=run.workspace_id,
                processing_run_id=chunk_set.processing_run_id,
                document_version_id=run.document_version_id,
                chunk_set_id=chunk_set.id,
                structure_block_id=block.id,
                ordinal=block.ordinal,
                text=block.text,
                search_context=words,
                token_count=len(block.text.split()),
                created_at=now,
            )
        )
        for block in blocks
    )
    db.add_all(
        ImageEvidenceRow(
            workspace_id=run.workspace_id,
            structure_block_id=block.id,
            image_text_run_id=run.id,
            page_number=image.page_number,
            marks=[mark.model_dump(mode="json") for mark in part.marks],
            unit_header=unit,
            image_sha256=stored.checksum_sha256,
            image_bytes=stored.byte_size,
            image_width=image.width,
            image_height=image.height,
        )
        for block, part in zip(blocks, parts, strict=True)
    )


def _native_pages(db: Session, run: ImageTextRun) -> list[NativePage]:
    """Return the text layer of the active document, page by page."""
    block, active = StructureBlockRow, ChunkSetRow
    pages: dict[int | None, list[str]] = defaultdict(list)
    for page, text in db.execute(
        select(block.page_number, block.text)
        .join(
            active,
            and_(
                active.workspace_id == block.workspace_id,
                active.processing_run_id == block.processing_run_id,
                active.document_version_id == block.document_version_id,
            ),
        )
        .where(
            block.workspace_id == run.workspace_id,
            block.document_version_id == run.document_version_id,
            block.source_locator_kind == SourceLocatorKind.PDF_PAGE,
            active.is_active.is_(True),
        )
        .order_by(block.page_number, block.ordinal)
    ):
        pages[page].append(text)
    return [read_native_page("\n".join(texts)) for texts in pages.values()]


def _store(
    storage: ObjectStorage, context: WorkspaceContext, key: str, image: PageImage
) -> StoredObject:
    try:
        try:
            return storage.store_immutable(context, key, BytesIO(image.image_png))
        except ObjectAlreadyExistsError:
            # An earlier try stored the image but could not commit its rows.
            storage.discard_uncommitted(context, key)
            return storage.store_immutable(context, key, BytesIO(image.image_png))
    except OSError:
        raise ObjectStorageError("page image could not be stored") from None


def _chunk_set(db: Session, run: ImageTextRun, now: datetime) -> ChunkSet:
    """Return the active set of this reading. It replaces the one of an older reader."""
    run_id = image_evidence_run_id(run.id)
    chunk_set = ChunkSet(
        id=uuid5(run_id, "chunk-set"),
        workspace_id=run.workspace_id,
        processing_run_id=run_id,
        document_version_id=run.document_version_id,
        chunker_version=IMAGE_EVIDENCE_CHUNKER,
        chunking_config_version=IMAGE_EVIDENCE_PROFILE,
        lexical_config_version=IMAGE_EVIDENCE_PROFILE,
        is_active=True,
        created_at=now,
    )
    stored = select(ChunkSetRow.id).where(
        ChunkSetRow.workspace_id == run.workspace_id, ChunkSetRow.id == chunk_set.id
    )
    if db.scalar(stored) is not None:
        return chunk_set
    db.execute(
        update(ChunkSetRow)
        .where(
            ChunkSetRow.workspace_id == run.workspace_id,
            ChunkSetRow.document_version_id == run.document_version_id,
            ChunkSetRow.chunker_version == IMAGE_EVIDENCE_CHUNKER,
            ChunkSetRow.is_active.is_(True),
        )
        .values(is_active=False)
    )
    db.add(
        ProcessingRunRow.from_domain(
            ProcessingRun(
                id=run_id,
                workspace_id=run.workspace_id,
                document_version_id=run.document_version_id,
                state=ProcessingState.LEXICAL_READY,
                parser_version=run.reader,
                parser_config_version=run.renderer,
                chunker_version=IMAGE_EVIDENCE_CHUNKER,
                chunking_config_version=IMAGE_EVIDENCE_PROFILE,
                lexical_config_version=IMAGE_EVIDENCE_PROFILE,
                embedding_config_version=M0_DISABLED_EMBEDDING_CONFIG_VERSION,
                dense_index_config_version=M0_DISABLED_DENSE_INDEX_CONFIG_VERSION,
                created_at=now,
                attempt_count=1,
                started_at=now,
                completed_at=now,
            )
        )
    )
    db.flush()
    db.add(ChunkSetRow.from_domain(chunk_set))
    db.flush()
    return chunk_set
