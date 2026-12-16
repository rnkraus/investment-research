"""Canonical records behind conversation turns, shared by the read port and its adapter."""

from dataclasses import dataclass
from uuid import UUID

from investment_research.modules.evidence.domain import EvidenceRelationship
from investment_research.modules.research.domain import Answer, ResearchRequest
from investment_research.modules.search.domain import RetrievalFilters


@dataclass(frozen=True, slots=True)
class ConversationCitationRecord:
    """Reference to one evidence span; its text is resolved by the access-checked span reader."""

    evidence_span_id: UUID
    relationship: EvidenceRelationship
    display_order: int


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
