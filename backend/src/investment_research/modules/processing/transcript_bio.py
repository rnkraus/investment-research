"""Detect Q/A speaker labels with BIO tags in canonical transcript blocks."""

import re
from collections.abc import Sequence

from investment_research.modules.processing.domain import StructureBlock
from investment_research.modules.processing.transcript_exchanges import (
    TranscriptExchange,
    pair_transcript_exchanges,
)
from investment_research.modules.processing.transcript_speakers import (
    TranscriptSpeakerChange,
    TranscriptSpeakerRole,
    looks_like_transcript_name,
    order_transcript_blocks,
)

_QA_SECTION = re.compile(
    r"^[ \t]*Questions[ \t]+And[ \t]+Answers[ \t]*\r?$", re.IGNORECASE | re.MULTILINE
)
_BOUNDARY = re.compile(
    r"^[ \t]*(?:(?P<operator>Operator)(?:[ \t]*:|(?=[ \t]*\r?$))"
    r"|(?P<marker>[QA])[ \t]+[-\u2013\u2014][ \t]+)",
    re.MULTILINE,
)
_BIO_HEADER = re.compile(
    r"(?P<name>[^{\r\n]{1,80}?)[ \t]+\{BIO[ \t]+[0-9]+[ \t]+<GO>[ \t]*\}"
    r"(?=[ \t\r\n]|$)"
)


def find_bio_speaker_changes(
    blocks: Sequence[StructureBlock],
) -> tuple[TranscriptSpeakerChange, ...]:
    """Recognize BIO-tagged speaker headers inside the question-and-answer section."""
    changes: list[TranscriptSpeakerChange] = []
    in_qa = False
    for block in order_transcript_blocks(blocks):
        start = 0
        if not in_qa:
            section = _QA_SECTION.search(block.text)
            if section is None:
                continue
            start = section.end()
            in_qa = True
        for boundary in _BOUNDARY.finditer(block.text, start):
            name: str | None = None
            end = boundary.end()
            if boundary["operator"]:
                role: TranscriptSpeakerRole = "operator"
            elif (header := _BIO_HEADER.match(block.text, end)) and looks_like_transcript_name(
                header["name"].strip()
            ):
                end = header.end()
                role = "speaker" if boundary["marker"] == "A" else "analyst"
                if role == "speaker":
                    name = " ".join(header["name"].split())
            else:
                # A damaged Q/A label still ends the previous speaker's turn.
                role = "unknown"
            changes.append(TranscriptSpeakerChange(block.id, boundary.start(), end, role, name))
    return tuple(changes)


def find_bio_transcript_exchanges(
    blocks: Sequence[StructureBlock],
) -> tuple[TranscriptExchange, ...]:
    """Use BIO-tagged speaker boundaries with the shared exchange pairing."""
    return pair_transcript_exchanges(blocks, find_bio_speaker_changes(blocks))
