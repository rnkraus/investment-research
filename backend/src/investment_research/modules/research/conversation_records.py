"""Canonical records behind conversation turns, shared by the read port and its adapter."""

from dataclasses import dataclass
from uuid import UUID

from pydantic import Field

from investment_research.modules.evidence.domain import EvidenceRelationship
from investment_research.modules.research.domain import (
    Answer,
    ImmutableResearchModel,
    ResearchRequest,
    StatementText,
)
from investment_research.modules.search.domain import RetrievalFilters


class WarningRange(ImmutableResearchModel):
    """Review-only pointer into the original candidate, never an evidence span."""

    candidate_id: UUID
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class WarningPassage(ImmutableResearchModel):
    title: str
    page_number: int | None
    text: str


class SupportWarning[T](ImmutableResearchModel):
    """An unverified claim displayed separately from accepted answer statements."""

    ordinal: int = Field(ge=0)
    text: StatementText
    reason: str = Field(min_length=1, max_length=500)
    passages: tuple[T, ...] = Field(min_length=1)


@dataclass(frozen=True, slots=True)
class ConversationCitationRecord:
    """Reference to one evidence span; its text is resolved by the access-checked span reader."""

    evidence_span_id: UUID
    relationship: EvidenceRelationship
    display_order: int
    sec_answer_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class ConversationStatementRecord:
    """One validated answer statement in display order with its citation references."""

    statement_id: UUID
    ordinal: int
    text: str
    citations: tuple[ConversationCitationRecord, ...]


@dataclass(frozen=True, slots=True)
class ResearchTurnRecord:
    """Canonical records behind one turn's research request."""

    request: ResearchRequest
    filters: RetrievalFilters | None
    answer: Answer | None
    statements: tuple[ConversationStatementRecord, ...]
    cited_document_ids: frozenset[UUID]
    support_warnings: tuple[SupportWarning[WarningPassage], ...] = ()
