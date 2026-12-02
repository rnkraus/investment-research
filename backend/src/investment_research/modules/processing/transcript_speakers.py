"""Detect supported colon-prefixed speaker changes in existing original text blocks."""

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from investment_research.modules.processing.domain import StructureBlock

_LABEL = re.compile(r"^[ \t]*(?P<name>[^,:\r\n]{1,60})(?:,[^:\r\n]{1,60})?:", re.MULTILINE)
_NAME_PART = re.compile(r"[^\W\d_](?:[^\W\d_]|[.'\u2019-])*")
_NAME_PARTICLES = frozenset({"da", "de", "del", "di", "la", "van", "von"})
_ROSTER_HEADING = re.compile(
    r"^[ \t]*(?:(?P<company>corporate participants|company participants)"
    r"|other participants|analysts):?[ \t\r]*$",
    re.IGNORECASE | re.MULTILINE,
)
_ROSTER_SECTION_END = re.compile(
    r"(?:prepared remarks|presentation|(?:question and answer|q&a)(?: section)?)\b"
)
_QUESTION_INTRO = re.compile(
    r"\bquestions? (?:comes?|is|will be) from (?:the line of )?"
    r"|\b(?:our|your|the) (?:first|next|last|final) question (?:is )?from (?:the line of )?"
)
_HANDOFF = re.compile(r"\b(?:turn|hand|pass) (?:the call|the conference|it) over to ")
_CALL_GREETING = re.compile(r"\b(?:welcome to|thank you for joining)\b")
_CALL_PARTICIPANTS = re.compile(
    r"\b(?:on (?:today's|the) (?:conference )?call with me"
    r"|(?:with me|participants) on (?:today's|the) (?:conference )?call) (?:is|are) "
)
_NAME_TITLE = re.compile(r"\b(?:dr|mr|mrs|ms|prof)\.(?=\s)")
_SENTENCE_END = re.compile(r"[.!?](?:\s|$)")
_SPOKEN_OPENING = re.compile(
    r"^(?:thank(?:s| you)|good (?:morning|afternoon|evening)|yeah|yes|hi|hello)\b"
)
_MAX_ANNOUNCEMENT_CHARACTERS = 2_000
_MAX_ROSTER_LINES = 40

type TranscriptSpeakerRole = Literal["operator", "analyst", "speaker", "unknown"]


@dataclass(frozen=True, slots=True)
class TranscriptSpeakerChange:
    """One confirmed label range, in code points relative to its original source block."""

    structure_block_id: UUID
    start_character: int
    end_character: int
    role: TranscriptSpeakerRole
    speaker_name: str | None


@dataclass(frozen=True, slots=True)
class _Candidate:
    block_id: UUID
    start: int
    end: int
    text_offset: int
    name: str

    @property
    def key(self) -> str:
        return _normalize(self.name)


def _normalize(text: str) -> str:
    return " ".join(text.replace("\u2019", "'").casefold().split())


def looks_like_transcript_name(label: str) -> bool:
    """Check the shape of a name before looking for evidence of the person's role."""
    parts = label.split()
    return (
        bool(parts)
        and len(parts) <= 6
        and all(
            part in _NAME_PARTICLES or (part[0].isupper() and _NAME_PART.fullmatch(part))
            for part in parts
        )
    )


def _roster_names(text: str, candidates: set[str]) -> tuple[set[str], set[str]]:
    company_names: set[str] = set()
    analyst_names: set[str] = set()
    for heading in _ROSTER_HEADING.finditer(text):
        names = company_names if heading["company"] else analyst_names
        lines = text[heading.end() : heading.end() + _MAX_ANNOUNCEMENT_CHARACTERS].splitlines()
        for line in lines[:_MAX_ROSTER_LINES]:
            value = _normalize(line)
            if (
                ":" in value
                or _ROSTER_SECTION_END.fullmatch(value)
                or _ROSTER_HEADING.fullmatch(value)
            ):
                break
            name = re.split(r"\s+[-\u2013\u2014]\s+", value, maxsplit=1)[0]
            if name in candidates:
                names.add(name)
    return company_names, analyst_names


def order_transcript_blocks(blocks: Sequence[StructureBlock]) -> list[StructureBlock]:
    """Validate the source scope and return blocks in original order."""
    scope = {(b.workspace_id, b.document_version_id, b.processing_run_id) for b in blocks}
    if len(scope) > 1 or len({block.ordinal for block in blocks}) != len(blocks):
        raise ValueError("transcript blocks must share one processing scope and unique ordinals")
    return sorted(blocks, key=lambda block: block.ordinal)


def find_colon_speaker_changes(
    blocks: Sequence[StructureBlock], *, include_unconfirmed: bool = False
) -> tuple[TranscriptSpeakerChange, ...]:
    """Recognize colon labels. Include unconfirmed labels as cutoffs when pairing turns."""

    ordered = order_transcript_blocks(blocks)
    text = "\n".join(block.text for block in ordered)
    candidates: list[_Candidate] = []
    base = 0
    for block in ordered:
        for match in _LABEL.finditer(block.text):
            name = match["name"].strip()
            if name.casefold() == "operator" or looks_like_transcript_name(name):
                candidates.append(
                    _Candidate(block.id, match.start("name"), match.end(), base, name)
                )
        base += len(block.text) + 1
    if not candidates:
        return ()

    opening_texts: list[str] = []
    for candidate, following in zip(candidates, (*candidates[1:], None), strict=True):
        start = candidate.text_offset + candidate.end
        next_label = following.text_offset + following.start if following else len(text)
        end = min(start + _MAX_ANNOUNCEMENT_CHARACTERS, next_label)
        opening_texts.append(_normalize(text[start:end]))
    operator_names = {"operator"}
    first = candidates[0]
    intro = opening_texts[0]
    if " " not in first.key and "welcome" in intro and re.search(r"\blisten[- ]only\b", intro):
        operator_names.add(first.key)

    counts = Counter(candidate.key for candidate in candidates)
    known_names, analysts = _roster_names(text, set(counts))
    full_names = sorted((name for name in counts if " " in name), key=len, reverse=True)
    if full_names:
        names = re.compile(
            r"(?<![\w'-])(?:" + "|".join(map(re.escape, full_names)) + r")(?![\w'-])"
        )
        for candidate, opening in zip(candidates, opening_texts, strict=True):
            if candidate.key not in operator_names:
                continue
            for pattern, confirmed in ((_QUESTION_INTRO, analysts), (_HANDOFF, known_names)):
                for announcement in pattern.finditer(opening):
                    if name := names.match(opening, announcement.end()):
                        confirmed.add(name[0])

        for candidate, opening in zip(candidates, opening_texts, strict=True):
            if candidate.key in operator_names:
                continue
            # Only the opening host can introduce the people already on the call.
            introduction = _CALL_PARTICIPANTS.search(opening)
            if introduction and _CALL_GREETING.search(opening, 0, introduction.start()):
                introduced_people = _NAME_TITLE.sub("", opening[introduction.end() :])
                participants = _SENTENCE_END.split(introduced_people, maxsplit=1)[0]
                known_names.update(name[0] for name in names.finditer(participants))
                known_names.add(candidate.key)
            break

    repeated_speakers = {
        candidate.key
        for candidate, opening in zip(candidates, opening_texts, strict=True)
        if " " in candidate.key and counts[candidate.key] > 1 and _SPOKEN_OPENING.match(opening)
    }
    changes: list[TranscriptSpeakerChange] = []
    for candidate in candidates:
        if candidate.key in operator_names:
            role: TranscriptSpeakerRole = "operator"
        elif candidate.key in analysts:
            role = "analyst"
        elif candidate.key in known_names:
            role = "speaker"
        elif include_unconfirmed or candidate.key in repeated_speakers:
            role = "unknown"
        else:
            continue
        changes.append(
            TranscriptSpeakerChange(
                structure_block_id=candidate.block_id,
                start_character=candidate.start,
                end_character=candidate.end,
                role=role,
                speaker_name=" ".join(candidate.name.split()) if role == "speaker" else None,
            )
        )
    return tuple(changes)
