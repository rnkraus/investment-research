"""Document-aware grouping for offline PDF upgrades and text comparisons."""

import re
from collections import defaultdict
from dataclasses import dataclass
from itertools import groupby
from uuid import UUID

from investment_research.modules.documents.domain import DocumentCategory, SourceLocatorKind

from .chunk_layout import LayoutBlock, PackedChunk, pack_segments
from .domain import StructureBlock, StructureBlockType
from .pdf_table_units import has_table_number_rows, pdf_page_table_unit_header
from .transcript_bio import find_bio_speaker_changes
from .transcript_context import TRANSCRIPT_CONTEXT_BLOCK_LIMIT, TRANSCRIPT_CONTEXT_CHARACTER_LIMIT
from .transcript_qa import detect_factset_transcript_layout
from .transcript_speakers import find_colon_speaker_changes

PREVIEW_CHUNKER = "shared-blocks-preview-v2"
_REPORT_HEADING = re.compile(
    r"(?:item[ \t]+\d{1,2}[a-z]?\.?[ \t]+[^\r\n]{1,100}|risk factors|financial highlights|"
    r"business outlook|outlook|guidance|prepared remarks|questions and answers|"
    r"question and answer section|management['\u2019]s discussion and analysis)",
    re.IGNORECASE,
)
_TURN = re.compile(r"^[ \t]*(Q|Question|A|Answer)[ \t]*:", re.I | re.M)


def preview_config(document_type: str) -> str:
    mode = "transcript" if document_type == DocumentCategory.TRANSCRIPT else "report"
    return f"shared-{mode}-2000-64-preview-v2"


def _turns(blocks: tuple[StructureBlock, ...]) -> dict[UUID, list[str]]:
    """Only explicit labels and detected roles influence grouping, never attribution."""
    roles: dict[UUID, list[str]] = defaultdict(list)
    explicit: set[tuple[UUID, int]] = set()
    for block in blocks:
        for label in _TURN.finditer(block.text):
            explicit.add((block.id, label.start(1)))
            roles[block.id].append("analyst" if label[1].lower().startswith("q") else "speaker")
    if (
        len(blocks) > TRANSCRIPT_CONTEXT_BLOCK_LIMIT
        or sum(len(b.text) for b in blocks) > TRANSCRIPT_CONTEXT_CHARACTER_LIMIT
    ):
        return roles
    changes = find_bio_speaker_changes(blocks) or detect_factset_transcript_layout(blocks)[0]
    if not any(change.role in ("analyst", "speaker") for change in changes):
        changes = find_colon_speaker_changes(blocks, include_unconfirmed=True)
    for change in changes:
        if (change.structure_block_id, change.start_character) not in explicit:
            roles[change.structure_block_id].append(change.role)
    return roles


@dataclass(frozen=True, slots=True)
class PreviewLayout:
    chunks: tuple[PackedChunk, ...]
    # Per-chunk ordinals. Paired turns precede adjacent parts of the same segment.
    neighbors: tuple[tuple[int, ...], ...]


def build_preview_layout(
    blocks: tuple[StructureBlock, ...], *, locator: SourceLocatorKind, document_type: str
) -> tuple[PackedChunk, ...]:
    return plan_preview(blocks, locator=locator, document_type=document_type).chunks


def plan_preview(
    blocks: tuple[StructureBlock, ...], *, locator: SourceLocatorKind, document_type: str
) -> PreviewLayout:
    """Partition canonical blocks without creating, relabelling or rewriting source text."""
    if locator not in (SourceLocatorKind.PDF_PAGE, SourceLocatorKind.TEXT_PASSAGE):
        raise ValueError("preview requires PDF or pasted text")
    if any(b.ordinal != i for i, b in enumerate(blocks)):
        raise ValueError("preview requires complete ordered blocks")
    turns = _turns(blocks) if document_type == DocumentCategory.TRANSCRIPT else {}
    segments: list[list[LayoutBlock]] = []
    pairs: list[tuple[UUID, UUID]] = []
    pending: StructureBlock | None = None
    for _, page in groupby(blocks, key=lambda b: b.page_number):
        items = tuple(page)
        tables = [
            b.block_type == StructureBlockType.TABLE
            or (locator == SourceLocatorKind.PDF_PAGE and has_table_number_rows(b.text))
            for b in items
        ]
        if len(items) > 1 and tables[1] and pdf_page_table_unit_header([b.text for b in items]):
            tables[0] = True
        question = isolate = False
        for i, block in enumerate(items):
            labels = turns.get(block.id, [])
            heading = block.block_type == StructureBlockType.HEADING or bool(
                _REPORT_HEADING.fullmatch(block.text.strip())
            )
            boundary = not i or isolate or heading or tables[i] != tables[i - 1]
            if pending is not None:
                next_page = (
                    not i
                    and pending.page_number is not None
                    and block.page_number == pending.page_number + 1
                    and not heading
                    and not tables[i]
                )
                if labels == ["speaker"] and (not boundary or next_page):
                    pairs.append((pending.id, block.id))
                if boundary or labels:
                    pending = None
            if boundary:
                question = False
            if boundary or (labels and not (question and labels == ["speaker"])):
                segments.append([])
            segments[-1].append(LayoutBlock(block))
            isolate = len(labels) > 1
            if labels:
                question = labels == ["analyst"]
                if question and not tables[i]:
                    pending = block
    chunks = pack_segments(tuple(tuple(s) for s in segments), locator=locator)
    indices = {m.block_id: i for i, c in enumerate(chunks) for m in c.members}
    neighbors: list[dict[int, None]] = [{} for _ in chunks]
    for question_id, reply_id in pairs:
        left, right = indices[question_id], indices[reply_id]
        if left != right:
            neighbors[left][right] = None
            neighbors[right][left] = None
    for segment in segments:
        first = indices[segment[0].block.id]
        last = indices[segment[-1].block.id]
        for i in range(first, last):
            neighbors[i][i + 1] = None
            neighbors[i + 1][i] = None
    return PreviewLayout(chunks, tuple(tuple(n) for n in neighbors))
