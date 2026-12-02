"""Project verified transcript turns onto block-local source ranges."""

from collections.abc import Sequence
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from investment_research.modules.processing.domain import StructureBlock
from investment_research.modules.processing.transcript_bio import find_bio_transcript_exchanges
from investment_research.modules.processing.transcript_exchanges import (
    TranscriptPassage,
    find_colon_transcript_exchanges,
)
from investment_research.modules.processing.transcript_qa import find_factset_transcript_exchanges

TRANSCRIPT_CONTEXT_BLOCK_LIMIT = 512
_TRANSCRIPT_CONTEXT_CHARACTER_LIMIT = 250_000
_SPEAKER_LABEL_LIMIT = 256
_QUESTION_EXCERPT_LIMIT = 320


class TranscriptSourceContext(BaseModel):
    """Bounded original context for a wholly contained question or answer quote."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    start_character: int = Field(ge=0)
    end_character: int = Field(gt=0)
    role: Literal["question", "answer"]
    speaker_label: str | None = Field(
        default=None, min_length=1, max_length=_SPEAKER_LABEL_LIMIT, repr=False
    )
    question_excerpt: str | None = Field(
        default=None, min_length=1, max_length=_QUESTION_EXCERPT_LIMIT, repr=False
    )

    @model_validator(mode="after")
    def require_valid_context(self) -> Self:
        if self.end_character <= self.start_character or (
            self.role == "question"
            and (self.speaker_label is not None or self.question_excerpt is not None)
        ):
            raise ValueError("invalid transcript context")
        return self

    def contains(self, start: int, end: int) -> bool:
        return self.start_character <= start < end <= self.end_character

    @property
    def context_character_count(self) -> int:
        return len(self.speaker_label or "") + len(self.question_excerpt or "")


def build_transcript_source_context(
    blocks: Sequence[StructureBlock],
) -> dict[UUID, tuple[TranscriptSourceContext, ...]]:
    """Try supported layouts and retain exact ranges from one bounded canonical snapshot."""
    if (
        not blocks
        or len(blocks) > TRANSCRIPT_CONTEXT_BLOCK_LIMIT
        or (sum(len(block.text) for block in blocks) > _TRANSCRIPT_CONTEXT_CHARACTER_LIMIT)
    ):
        return {}
    ordinals = {block.ordinal for block in blocks}
    if len(ordinals) != len(blocks) or max(ordinals) - min(ordinals) + 1 != len(blocks):
        return {}
    exchanges = (
        find_bio_transcript_exchanges(blocks)
        or find_factset_transcript_exchanges(blocks)
        or find_colon_transcript_exchanges(blocks)
    )
    if not exchanges:
        return {}

    original = {block.id: block.text for block in blocks}

    def excerpt(passage: TranscriptPassage) -> str:
        return original[passage.structure_block_id][passage.start_character : passage.end_character]

    contexts: dict[UUID, list[TranscriptSourceContext]] = {}
    for exchange in exchanges:
        for part in exchange.question:
            contexts.setdefault(part.structure_block_id, []).append(
                TranscriptSourceContext(
                    start_character=part.start_character,
                    end_character=part.end_character,
                    role="question",
                )
            )
        question = excerpt(exchange.question[-1])[-_QUESTION_EXCERPT_LIMIT:].strip()
        for reply in exchange.replies:
            label = excerpt(reply.label).strip()
            for part in reply.passages:
                contexts.setdefault(part.structure_block_id, []).append(
                    TranscriptSourceContext(
                        start_character=part.start_character,
                        end_character=part.end_character,
                        role="answer",
                        speaker_label=label if len(label) <= _SPEAKER_LABEL_LIMIT else None,
                        question_excerpt=question or None,
                    )
                )
    return {block_id: tuple(values) for block_id, values in contexts.items()}
