"""Rebind private SEC extraction output to immutable, gap-safe processing input."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from uuid import UUID

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.processing.contracts import M1_MAX_BLOCK_CHARACTERS
from investment_research.modules.processing.domain import StructureBlock
from investment_research.modules.sec.html_extraction import ExtractBlock, ExtractDiagnostics

from .html_sections import REVIEW_KEYS, V4_KEY, excludes_section, section_key


@dataclass(frozen=True, slots=True)
class PublishedHtmlBlock:
    block: StructureBlock = field(repr=False)
    cell: tuple[int, int, int] | None
    continues_paragraph: bool


@dataclass(frozen=True, slots=True)
class HtmlProcessingInput:
    """Each segment ends before a withheld interval. Never join separate segments."""

    segments: tuple[tuple[PublishedHtmlBlock, ...], ...] = field(repr=False)
    withheld_ordinals: tuple[int, ...]
    omitted_images: int
    standard_ordinals: frozenset[int] | None = None
    section_layout: str | None = None


def _check_gap(missing: int, width: int) -> None:
    # Each withheld block contributes its nonempty text plus one LF separator.
    if not 2 * missing <= width <= (M1_MAX_BLOCK_CHARACTERS + 1) * missing:
        raise ValueError("inconsistent HTML block offsets")


def verify_manifest_block(block: StructureBlock, entry: dict[str, object]) -> ExtractBlock:
    """Check persisted block identity and the extraction digest before reuse."""
    key = section_key(entry)
    label = entry[key] if key else None
    if (
        (
            label not in (None, "about", "contact", "disclaimer")
            and not (key in (V4_KEY, *REVIEW_KEYS) and label == "footer")
        )
        or entry.keys() - ({key} if key else set())
        != {"id", "ordinal", "digest", "cell", "continues_paragraph"}
        or entry.get("id") != str(block.id)
        or entry.get("ordinal") != block.ordinal
    ):
        raise ValueError("inconsistent HTML block identity")
    # Reuse the wire validator for canonical text, digest and physical cell bounds.
    return ExtractBlock.model_validate(
        {
            **{field: value for field, value in entry.items() if field not in ("id", key)},
            "kind": block.block_type.value,
            "text": block.text,
            "start_character": block.start_character,
            "end_character": block.end_character,
        }
    )


def prepare_html_input(
    *,
    workspace_id: UUID,
    version_id: UUID,
    run_id: UUID,
    diagnostics: ExtractDiagnostics,
    manifest: Sequence[dict[str, object]],
    blocks: Sequence[StructureBlock],
) -> HtmlProcessingInput | None:
    """Reject inconsistent snapshots. Only document-wide review returns no input."""
    if diagnostics.expected_status == "REVIEW_REQUIRED":
        if blocks or manifest or diagnostics.withheld_ordinals:
            raise ValueError("review-only extraction has published content")
        return None

    withheld = set(diagnostics.withheld_ordinals)
    count = diagnostics.output_blocks
    if not blocks or len(blocks) + len(withheld) != count or len(manifest) != len(blocks):
        raise ValueError("incomplete HTML publication")

    layout = section_key(manifest[0])
    segments: list[list[PublishedHtmlBlock]] = []
    previous_end = -1
    previous_ordinal = -1
    last_cell: tuple[int, int, int] | None = None
    seen: set[UUID] = set()
    for block, entry in zip(blocks, manifest, strict=True):
        if (
            section_key(entry) != layout
            or block.workspace_id != workspace_id
            or block.document_version_id != version_id
            or block.processing_run_id != run_id
            or block.source_locator_kind is not SourceLocatorKind.HTML_BLOCK
            or block.id in seen
            or block.ordinal in withheld
            or not previous_ordinal < block.ordinal < count
        ):
            raise ValueError("inconsistent HTML block identity")
        seen.add(block.id)
        checked = verify_manifest_block(block, entry)
        missing = block.ordinal - previous_ordinal - 1
        skipped = block.start_character - previous_end - 1
        _check_gap(missing, skipped)
        if not segments or missing:
            segments.append([])
        segment = segments[-1]
        if checked.continues_paragraph and (
            checked.kind not in {"PARAGRAPH", "LIST_ITEM", "TABLE"}
            or not segment
            or segment[-1].block.block_type != checked.kind
            or segment[-1].cell != (tuple(checked.cell) if checked.cell else None)
            or len(segment[-1].block.text) + 1 + len(checked.text.partition(" ")[0]) <= 4000
        ):
            raise ValueError("disconnected HTML continuation")
        cell = None
        if checked.cell is not None:
            cell = (checked.cell[0], checked.cell[1], checked.cell[2])
            if last_cell is not None and (
                cell < last_cell
                or (cell == last_cell and (not segment or segment[-1].cell != cell))
            ):
                raise ValueError("disconnected HTML cell")
            last_cell = cell
        segment.append(PublishedHtmlBlock(block, cell, checked.continues_paragraph))
        previous_ordinal = block.ordinal
        previous_end = block.end_character

    tail = count - previous_ordinal - 1
    remaining = diagnostics.output_characters + count - 1 - previous_end
    _check_gap(tail, remaining)
    return HtmlProcessingInput(
        tuple(tuple(segment) for segment in segments),
        tuple(diagnostics.withheld_ordinals),
        diagnostics.warnings.get("image_omitted", 0),
        frozenset(
            block.ordinal
            for block, entry in zip(blocks, manifest, strict=True)
            if excludes_section(layout, entry.get(layout))
        )
        if layout
        else None,
        layout,
    )
