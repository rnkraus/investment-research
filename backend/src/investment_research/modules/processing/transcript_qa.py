"""Detect the FactSet-style Q/A layout in canonical transcript blocks."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from investment_research.modules.processing.domain import StructureBlock
from investment_research.modules.processing.transcript_exchanges import (
    TranscriptExchange,
    TranscriptPassage,
    pair_transcript_exchanges,
)
from investment_research.modules.processing.transcript_speakers import (
    TranscriptSpeakerChange,
    TranscriptSpeakerRole,
    looks_like_transcript_name,
    order_transcript_blocks,
)

_QA_HEADING = "QUESTION AND ANSWER SECTION"
_RULE = re.compile(r"[.]{20,}")
_ROLE_MARKER = re.compile(r"[^,]{1,140}, .{1,160}[ \t]+(?P<marker>[QA])")
_OPERATOR = re.compile(r"Operator[ \t]*:", re.IGNORECASE)
_HEADER_DATE = re.compile(r"\d{1,2}\s*-\s*[A-Za-z]{3}\s*-\s*\d{4}")


@dataclass(frozen=True, slots=True)
class _Line:
    block_id: UUID
    start: int
    end: int
    text: str
    after_page_furniture: bool


def _is_page_furniture(lines: list[str]) -> bool:
    return (
        3 <= len(lines) <= 5
        and lines[-2] == "Corrected Transcript"
        and _HEADER_DATE.fullmatch(lines[-1]) is not None
    ) or (
        len(lines) == 3
        and lines[0].startswith("1-877-FACTSET")
        and lines[1].isdigit()
        and lines[2].startswith("Copyright")
    )


def detect_factset_transcript_layout(
    blocks: Sequence[StructureBlock],
) -> tuple[tuple[TranscriptSpeakerChange, ...], tuple[TranscriptPassage, ...]]:
    """Return common speaker boundaries and exact layout ranges to omit."""
    lines: list[_Line] = []
    excluded: list[TranscriptPassage] = []
    in_qa = False
    after_page_furniture = False
    for block in order_transcript_blocks(blocks):
        if not in_qa:
            in_qa = block.text.strip().upper() == _QA_HEADING
            continue
        source_lines = block.text.splitlines(keepends=True)
        if _is_page_furniture([line.strip() for line in source_lines if line.strip()]):
            excluded.append(TranscriptPassage(block.id, 0, len(block.text)))
            after_page_furniture = True
            continue
        offset = 0
        for raw_line in source_lines:
            if stripped := raw_line.strip():
                start = offset + len(raw_line) - len(raw_line.lstrip())
                lines.append(
                    _Line(
                        block.id,
                        start,
                        offset + len(raw_line.rstrip()),
                        stripped,
                        after_page_furniture,
                    )
                )
                after_page_furniture = False
            offset += len(raw_line)

    changes: list[TranscriptSpeakerChange] = []
    for index, line in enumerate(lines):
        if match := _OPERATOR.match(line.text):
            changes.append(
                TranscriptSpeakerChange(
                    line.block_id, line.start, line.start + match.end(), "operator", None
                )
            )
            continue
        is_divider = _RULE.fullmatch(line.text) is not None
        if is_divider:
            excluded.append(TranscriptPassage(line.block_id, line.start, line.end))
            start = index + 1
        elif line.after_page_furniture and (
            index == 0 or not _RULE.fullmatch(lines[index - 1].text)
        ):
            start = index
        else:
            continue
        header = lines[start : start + 2]
        if header and _OPERATOR.match(header[0].text):
            continue
        if (
            len(header) == 2
            and header[0].block_id == header[1].block_id
            and looks_like_transcript_name(header[0].text)
            and (role_marker := _ROLE_MARKER.fullmatch(header[1].text))
        ):
            name, role_line = header
            role: TranscriptSpeakerRole = "analyst" if role_marker["marker"] == "Q" else "speaker"
            changes.append(
                TranscriptSpeakerChange(
                    name.block_id,
                    name.start,
                    role_line.end,
                    role,
                    name.text if role == "speaker" else None,
                )
            )
        elif is_divider:
            # Undecodable dividers still stop attribution to the previous speaker.
            changes.append(
                TranscriptSpeakerChange(line.block_id, line.start, line.end, "unknown", None)
            )
    return tuple(changes), tuple(excluded)


def find_factset_transcript_exchanges(
    blocks: Sequence[StructureBlock],
) -> tuple[TranscriptExchange, ...]:
    """Pass Q/A markers and layout exclusions to the shared turn pairing."""
    changes, excluded = detect_factset_transcript_layout(blocks)
    return pair_transcript_exchanges(blocks, changes, excluded_passages=excluded)
