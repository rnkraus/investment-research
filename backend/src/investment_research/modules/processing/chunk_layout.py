"""Pack immutable source blocks without changing their evidence coordinates."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import groupby
from uuid import UUID

from investment_research.modules.documents.domain import SourceLocatorKind

from .domain import StructureBlock

TARGET = 2000
MEMBERS = 64


@dataclass(frozen=True, slots=True)
class LayoutBlock:
    block: StructureBlock = field(repr=False)
    cell: tuple[int, int, int] | None = None
    continues_paragraph: bool = False


@dataclass(frozen=True, slots=True)
class Member:
    block_id: UUID
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class PackedChunk:
    text: str = field(repr=False)
    members: tuple[Member, ...]


def _render(items: list[LayoutBlock]) -> PackedChunk:
    pieces: list[str] = []
    members: list[Member] = []
    end = 0
    for i, item in enumerate(items):
        if i:
            previous = items[i - 1].cell
            if (
                not item.continues_paragraph
                and previous
                and item.cell
                and previous[:2] == item.cell[:2]
            ):
                pieces.append("\t")
            else:
                pieces.append(" " if item.continues_paragraph else "\n")
            end += 1
        pieces.append(item.block.text)
        members.append(Member(item.block.id, end, end + len(item.block.text)))
        end = members[-1].end
    return PackedChunk("".join(pieces), tuple(members))


def _pack(segment: tuple[LayoutBlock, ...]) -> Iterator[PackedChunk]:
    pending: list[LayoutBlock] = []
    width = 0
    # Charge one separator per member except the first one.
    for _, group in groupby(
        segment, key=lambda x: (x.block.page_number, x.cell[:2] if x.cell else x.block.ordinal)
    ):
        row = list(group)
        first = row[0]
        if pending and (
            pending[-1].block.page_number != first.block.page_number
            or (pending[-1].cell or ())[:1] != (first.cell or ())[:1]
            or first.block.block_type == "HEADING"
            or len(pending) + len(row) > MEMBERS
            or width + sum(len(x.block.text) + 1 for x in row) > TARGET
        ):
            yield _render(pending)
            pending = []
            width = 0
        for item in row:
            length = len(item.block.text)
            if pending and (len(pending) == MEMBERS or width + length + 1 > TARGET):
                yield _render(pending)
                pending = []
                width = 0
            width += length + bool(pending)
            pending.append(item)
    if pending:
        yield _render(pending)


def pack_segments(
    segments: tuple[tuple[LayoutBlock, ...], ...],
    *,
    locator: SourceLocatorKind,
    excluded: frozenset[int] = frozenset(),
) -> tuple[PackedChunk, ...]:
    """Validate all input, including excluded blocks. Never pack across gaps."""
    if not segments or not segments[0]:
        raise ValueError("empty layout")
    first = segments[0][0].block
    seen: set[UUID] = set()
    previous = -1
    for segment in segments:
        if not segment:
            raise ValueError("empty segment")
        for index, item in enumerate(segment):
            block = item.block
            if (
                block.workspace_id != first.workspace_id
                or block.processing_run_id != first.processing_run_id
                or block.document_version_id != first.document_version_id
                or block.source_locator_kind != locator
                or block.id in seen
                or block.ordinal <= previous
                or (index and block.ordinal != previous + 1)
            ):
                raise ValueError("invalid source block sequence")
            seen.add(block.id)
            previous = block.ordinal
    return tuple(
        chunk
        for segment in segments
        for hidden, group in groupby(segment, key=lambda x: x.block.ordinal in excluded)
        if not hidden
        for chunk in _pack(tuple(group))
    )
