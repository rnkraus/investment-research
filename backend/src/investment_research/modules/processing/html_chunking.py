"""Lossless retrieval layout for the versioned SEC HTML profile."""

from collections import deque

from investment_research.modules.documents.domain import SourceLocatorKind

from .chunk_layout import MEMBERS as MEMBERS
from .chunk_layout import TARGET as TARGET
from .chunk_layout import Member as Member
from .chunk_layout import PackedChunk, pack_segments
from .html_publication import HtmlProcessingInput
from .html_sections import (
    REVIEW_KEY,
    SECTION_KEY,
    TAIL_BLOCKS,
    V4_KEY,
    V5_KEY,
    SectionBlock,
    document_sections,
    standard_sections,
)
from .html_sections_v4 import classify_sections

HtmlChunk = PackedChunk

HTML_CHUNKER = "sec-html-blocks-v1"
LEGACY_HTML_CHUNK_CONFIG = "sec-html-2000-64-v1"
FOOTER_CONFIG = "sec-html-2000-64-v2"
V3_CONFIG = "sec-html-2000-64-v3"
HTML_CHUNK_CONFIG = "sec-html-2000-64-v4"
V5_CONFIG = "sec-html-2000-64-v5"
REVIEW_CONFIG = "sec-html-2000-64-v6"
REVIEW_CONFIGS = (V5_CONFIG, REVIEW_CONFIG)
SECTION_LAYOUTS = {
    V5_CONFIG: (V5_KEY, None),
    REVIEW_CONFIG: (REVIEW_KEY, None),
    V3_CONFIG: (SECTION_KEY, document_sections),
    HTML_CHUNK_CONFIG: (V4_KEY, classify_sections),
}
READABLE_CONFIGS = (LEGACY_HTML_CHUNK_CONFIG, FOOTER_CONFIG, *SECTION_LAYOUTS)


def build_html_chunks(
    source: HtmlProcessingInput, *, config: str = HTML_CHUNK_CONFIG
) -> tuple[HtmlChunk, ...]:
    """Pack only verified segments. Never infer adjacency from compacted positions."""
    if config not in READABLE_CONFIGS:
        raise ValueError("unknown HTML chunk profile")
    excluded: set[int] = set()
    if config in SECTION_LAYOUTS:
        key, classify = SECTION_LAYOUTS[config]
        if config in REVIEW_CONFIGS and (
            source.section_layout != key or source.standard_ordinals is None
        ):
            raise ValueError("missing stored SEC review")
        if source.section_layout and source.section_layout != key:
            raise ValueError("mismatched SEC section layout")
        if source.standard_ordinals is not None:
            excluded.update(source.standard_ordinals)
        elif classify is not None:
            excluded.update(
                classify(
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
    return pack_segments(
        source.segments, locator=SourceLocatorKind.HTML_BLOCK, excluded=frozenset(excluded)
    )
