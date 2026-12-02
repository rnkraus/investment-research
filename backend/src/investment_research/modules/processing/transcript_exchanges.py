"""Pair transcript turns without depending on the format of their speaker labels."""

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from uuid import UUID

from investment_research.modules.processing.domain import StructureBlock
from investment_research.modules.processing.transcript_speakers import (
    TranscriptSpeakerChange,
    find_colon_speaker_changes,
    order_transcript_blocks,
)


@dataclass(frozen=True, slots=True)
class TranscriptPassage:
    """A range in one original block, with an exclusive end offset."""

    structure_block_id: UUID
    start_character: int
    end_character: int


@dataclass(frozen=True, slots=True)
class TranscriptReply:
    passages: tuple[TranscriptPassage, ...]
    speaker_name: str | None


@dataclass(frozen=True, slots=True)
class TranscriptExchange:
    question: tuple[TranscriptPassage, ...]
    replies: tuple[TranscriptReply, ...]


def _passages_between(
    blocks: Sequence[StructureBlock], start: tuple[int, int], stop: tuple[int, int]
) -> tuple[TranscriptPassage, ...]:
    parts: list[TranscriptPassage] = []
    for index in range(start[0], stop[0] + 1):
        block = blocks[index]
        left = start[1] if index == start[0] else 0
        right = stop[1] if index == stop[0] else len(block.text)
        text = block.text[left:right]
        if text.strip():
            parts.append(
                TranscriptPassage(
                    block.id,
                    left + len(text) - len(text.lstrip()),
                    left + len(text.rstrip()),
                )
            )
    return tuple(parts)


def pair_transcript_exchanges(
    blocks: Sequence[StructureBlock], changes: Sequence[TranscriptSpeakerChange]
) -> tuple[TranscriptExchange, ...]:
    """Pair analyst turns with consecutive speaker turns using ordered label bounds."""
    ordered = order_transcript_blocks(blocks)
    if not changes:
        return ()
    indices = {block.id: index for index, block in enumerate(ordered)}
    if len(indices) != len(ordered) or any(
        following.ordinal != previous.ordinal + 1 for previous, following in pairwise(ordered)
    ):
        raise ValueError("transcript exchanges require unique blocks in contiguous source order")

    positions: list[tuple[int, int]] = []
    previous_end = (-1, 0)
    for change in changes:
        index = indices.get(change.structure_block_id)
        if index is None or not (
            0 <= change.start_character < change.end_character <= len(ordered[index].text)
        ):
            raise ValueError("speaker label must refer to a valid source block range")
        position = (index, change.start_character)
        if position < previous_end:
            raise ValueError("speaker labels must be ordered and non-overlapping")
        positions.append(position)
        previous_end = (index, change.end_character)

    end_of_text = (len(ordered) - 1, len(ordered[-1].text))
    stops = (*positions[1:], end_of_text)
    exchanges: list[TranscriptExchange] = []
    question: tuple[TranscriptPassage, ...] = ()
    replies: list[TranscriptReply] = []
    for change, (index, _), stop in zip(changes, positions, stops, strict=True):
        if change.role == "speaker":
            if question:
                parts = _passages_between(ordered, (index, change.end_character), stop)
                if parts:
                    replies.append(TranscriptReply(parts, change.speaker_name))
            continue
        if replies:
            exchanges.append(TranscriptExchange(question, tuple(replies)))
            replies.clear()
        question = ()
        if change.role == "analyst":
            question = _passages_between(ordered, (index, change.end_character), stop)

    if replies:
        exchanges.append(TranscriptExchange(question, tuple(replies)))
    return tuple(exchanges)


def find_colon_transcript_exchanges(
    blocks: Sequence[StructureBlock],
) -> tuple[TranscriptExchange, ...]:
    """Detect every plausible colon boundary before pairing confirmed participants."""
    return pair_transcript_exchanges(
        blocks, find_colon_speaker_changes(blocks, include_unconfirmed=True)
    )
