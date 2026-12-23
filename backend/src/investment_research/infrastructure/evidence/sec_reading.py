"""Bounded SEC reading pages from the immutable published block manifest."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.sec_extraction import (
    ExtractionSummary,
    html_original,
)
from investment_research.infrastructure.database.session import SessionFactory
from investment_research.modules.documents.domain import OriginalArtifact, SourceLocatorKind
from investment_research.modules.documents.ports import ObjectStorage
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.domain import ProcessingState, StructureBlock
from investment_research.modules.processing.html_publication import verify_manifest_block
from investment_research.modules.processing.html_sections import (
    TAIL_BLOCKS,
    SectionBlock,
    excludes_section,
    section_key,
    standard_sections,
)
from investment_research.modules.processing.persistence import (
    ChunkSetRow,
    ProcessingRunRow,
    StructureBlockRow,
)
from investment_research.modules.sec.html_extraction import (
    NORMALIZATION,
    READABLE_PARSERS,
    ExtractBlock,
    ExtractRequest,
)
from investment_research.modules.sec.html_transfer import MAX_HTML
from investment_research.modules.sec.persistence import SecHtmlExtractionRow
from investment_research.modules.sec.sources import SecSourceUnavailableError

PAGE_SIZE = 400


@dataclass(frozen=True, slots=True)
class ReadingPage:
    version: UUID
    run: UUID
    parser: str
    page: int
    pages: int
    total: int
    withheld: int
    images: int
    previous_ordinal: int
    blocks: tuple[ExtractBlock, ...]
    standard_ordinals: frozenset[int] = frozenset()


def read_page(
    db: Session,
    record: SecHtmlExtractionRow,
    summary: ExtractionSummary,
    page: int | None,
    *,
    anchor: int | None = None,
) -> ReadingPage:
    """Page by published position. Original ordinals are sparse and never renumbered."""
    count = summary.block_count
    if not count or summary.status == "REVIEW_REQUIRED":
        raise SecSourceUnavailableError
    entries = record.block_manifest
    if page is None:
        page = (
            0
            if anchor is None
            else next(i for i, item in enumerate(entries) if item["ordinal"] == anchor) // PAGE_SIZE
        )
    start = page * PAGE_SIZE
    if not 0 <= start < count:
        raise SecSourceUnavailableError
    # Include the complete footer on either side of a page boundary. Only the
    # requested page is returned. Never infer a section from a partial page.
    end = min(start + PAGE_SIZE, count)
    key = section_key(entries[0])
    overlaps = key is None and end > count - TAIL_BLOCKS
    lower = min(start, max(0, count - TAIL_BLOCKS)) if overlaps else start
    selected = entries[lower : count if overlaps else end]
    rows = db.scalars(
        select(StructureBlockRow)
        .where(
            StructureBlockRow.workspace_id == record.workspace_id,
            StructureBlockRow.document_version_id == record.document_version_id,
            StructureBlockRow.processing_run_id == record.processing_run_id,
            StructureBlockRow.source_locator_kind == SourceLocatorKind.HTML_BLOCK,
            StructureBlockRow.ordinal.between(selected[0]["ordinal"], selected[-1]["ordinal"]),
        )
        .order_by(StructureBlockRow.ordinal)
        .limit(PAGE_SIZE + TAIL_BLOCKS + 1)
    )
    blocks = tuple(
        verify_manifest_block(StructureBlock.model_validate(row, from_attributes=True), entry)
        for row, entry in zip(rows, selected, strict=True)
    )
    standard = (
        standard_sections(
            [
                SectionBlock(b.ordinal, b.text, b.kind, b.continues_paragraph)
                for b in blocks[-TAIL_BLOCKS:]
            ]
        )
        if overlaps
        else {}
    )
    marked = (
        frozenset(standard)
        if overlaps
        else frozenset(
            b.ordinal
            for b, entry in zip(blocks, selected, strict=True)
            if key and excludes_section(key, entry.get(key))
        )
    )
    previous = entries[start - 1]["ordinal"] if start else -1
    if type(previous) is not int:
        raise SecSourceUnavailableError
    return ReadingPage(
        record.document_version_id,
        record.processing_run_id,
        record.parser_version,
        page,
        (count + PAGE_SIZE - 1) // PAGE_SIZE,
        count,
        summary.withheld_blocks,
        summary.omitted_images,
        previous,
        blocks[start - lower : end - lower],
        marked,
    )


def verify_original(
    storage: ObjectStorage, context: WorkspaceContext, original: OriginalArtifact
) -> None:
    request = ExtractRequest.create(original.byte_size, original.checksum_sha256, MAX_HTML, 2000000)
    with storage.open(context, original.storage_key) as stream:
        request.verify(stream.read(original.byte_size + 1))


def current_page(
    sessions: SessionFactory,
    storage: ObjectStorage,
    context: WorkspaceContext,
    version: UUID,
    run: UUID,
    page: int,
) -> ReadingPage:
    """Do not authorize an inactive version or a pending replacement by ID."""
    scope = context.workspace_id

    def snapshot() -> tuple[ReadingPage, OriginalArtifact]:
        with sessions() as db:
            db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            original = db.scalar(html_original(scope, version))
            record = db.get(SecHtmlExtractionRow, (scope, run))
            processing = db.scalar(
                select(ProcessingRunRow)
                .join(ChunkSetRow, ChunkSetRow.processing_run_id == ProcessingRunRow.id)
                .where(
                    ProcessingRunRow.workspace_id == scope,
                    ProcessingRunRow.document_version_id == version,
                    ProcessingRunRow.id == run,
                    ProcessingRunRow.state == ProcessingState.SEARCHABLE,
                    ProcessingRunRow.parser_config_version == NORMALIZATION,
                    ChunkSetRow.workspace_id == scope,
                    ChunkSetRow.document_version_id == version,
                    ChunkSetRow.lexical_config_version == ProcessingRunRow.lexical_config_version,
                    ChunkSetRow.is_active.is_(True),
                )
            )
            if (
                not original
                or not record
                or not processing
                or record.document_version_id != version
                or record.original_sha256 != original.checksum_sha256
                or record.normalization_version != NORMALIZATION
                or (processing.parser_version, record.parser_version) not in READABLE_PARSERS
            ):
                raise SecSourceUnavailableError
            return read_page(
                db, record, ExtractionSummary.from_record(record), page
            ), original.to_domain()

    result, original = snapshot()
    verify_original(storage, context, original)
    if snapshot() != (result, original):
        raise SecSourceUnavailableError
    return result
