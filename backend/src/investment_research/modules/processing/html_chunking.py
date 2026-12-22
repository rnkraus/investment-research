"""Lossless retrieval layout for the versioned SEC HTML profile."""

from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import groupby
from uuid import UUID

from .html_publication import HtmlProcessingInput, PublishedHtmlBlock
from .html_sections import TAIL_BLOCKS, SectionBlock, document_sections, standard_sections

HTML_CHUNKER = "sec-html-blocks-v1"
LEGACY_HTML_CHUNK_CONFIG = "sec-html-2000-64-v1"
FOOTER_CONFIG = "sec-html-2000-64-v2"
HTML_CHUNK_CONFIG = "sec-html-2000-64-v3"
READABLE_CONFIGS = (LEGACY_HTML_CHUNK_CONFIG, FOOTER_CONFIG, HTML_CHUNK_CONFIG)
TARGET = 2000
MEMBERS = 64


@dataclass(frozen=True, slots=True)
class Member:
    block_id: UUID
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class HtmlChunk:
    text: str = field(repr=False)
    members: tuple[Member, ...]


def _render(items: list[PublishedHtmlBlock]) -> HtmlChunk:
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
    return HtmlChunk("".join(pieces), tuple(members))


def _pack(segment: tuple[PublishedHtmlBlock, ...]) -> Iterator[HtmlChunk]:
    pending: list[PublishedHtmlBlock] = []
    width = 0
    # Charge one separator per member except the first one.
    for _, group in groupby(segment, key=lambda x: x.cell[:2] if x.cell else x.block.ordinal):
        row = list(group)
        first = row[0]
        if pending and (
            (pending[-1].cell or ())[:1] != (first.cell or ())[:1]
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


def build_html_chunks(
    source: HtmlProcessingInput, *, config: str = HTML_CHUNK_CONFIG
) -> tuple[HtmlChunk, ...]:
    """Pack only verified segments. Never infer adjacency from compacted positions."""
    seen: set[UUID] = set()
    for segment in source.segments:
        if not segment:
            raise ValueError("empty HTML segment")
        for i, item in enumerate(segment):
            if item.block.id in seen or item.block.ordinal != segment[0].block.ordinal + i:
                raise ValueError("invalid HTML segment")
            seen.add(item.block.id)
    if not seen:
        raise ValueError("empty HTML source")
    if config not in READABLE_CONFIGS:
        raise ValueError("unknown HTML chunk profile")
    excluded: set[int] = set()
    if config == HTML_CHUNK_CONFIG:
        if source.standard_ordinals is not None:
            excluded.update(source.standard_ordinals)
        else:
            excluded.update(
                document_sections(
                    [
                        SectionBlock(
                            i.block.ordinal,
                            i.block.text,
                            i.block.block_type.value,
                            i.continues_paragraph,
                        )
                        for segment in source.segments
                        for i in segment
                    ]
                )
            )
    elif config == FOOTER_CONFIG:
        tail = deque((item for segment in source.segments for item in segment), maxlen=TAIL_BLOCKS)
        excluded.update(
            standard_sections(
                [
                    SectionBlock(
                        i.block.ordinal,
                        i.block.text,
                        i.block.block_type.value,
                        i.continues_paragraph,
                    )
                    for i in tail
                ]
            )
        )
    return tuple(
        chunk
        for segment in source.segments
        for hidden, group in groupby(segment, key=lambda x: x.block.ordinal in excluded)
        if not hidden
        for chunk in _pack(tuple(group))
    )
