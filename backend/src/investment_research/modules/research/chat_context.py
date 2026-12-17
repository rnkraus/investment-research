"""Ephemeral, non-citable context for follow-up requests."""

import json
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

Question = Annotated[str, Field(min_length=1, max_length=2000)]


class HistoryStatement(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    text: str = Field(min_length=1, max_length=600, repr=False)
    references: tuple[UUID, ...] = Field(min_length=1, max_length=10)


class HistoryTurn(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    question: Question = Field(repr=False)
    search_question: Question = Field(repr=False)
    statements: tuple[HistoryStatement, ...] = Field(min_length=1, max_length=6, repr=False)


History = Annotated[tuple[HistoryTurn, ...], Field(max_length=3)]


class ChatContext(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    original_question: Question = Field(repr=False)
    history: History = Field(min_length=1, repr=False)

    def payload(self) -> dict[str, object]:
        aliases: dict[UUID, str] = {}
        turns = []
        for turn in self.history:
            statements = [
                {
                    "text": statement.text,
                    "historical_references": [
                        aliases.setdefault(ref, f"history-{len(aliases) + 1}")
                        for ref in statement.references
                    ],
                }
                for statement in turn.statements
            ]
            turns.append(
                {
                    "question": turn.question,
                    "search_question": turn.search_question,
                    "statements": statements,
                }
            )
        return {"original_question": self.original_question, "history": turns}

    def input_units(self) -> int:
        return len(json.dumps(self.payload(), ensure_ascii=False, separators=(",", ":")).encode())
