"""Private mixed-source catalog. Chunk offsets never escape as evidence coordinates."""

from dataclasses import dataclass, field
from hashlib import sha256
from typing import Final
from uuid import UUID, uuid5

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.evidence.contracts import ValidatedEvidenceReference
from investment_research.modules.processing.domain import StructureBlock
from investment_research.modules.research.citable_unit_contracts import (
    M1_5_CITABLE_UNIT_LIMIT,
    CitableUnitError,
    CitableUnitLimitError,
)
from investment_research.modules.research.citable_units import citable_source_ranges
from investment_research.modules.research.contracts import (
    M1_5_DEFAULT_STATEMENT_EVIDENCE_LIMIT,
    CanonicalCandidateSource,
    UnvalidatedEvidenceReference,
)
from investment_research.modules.search.contracts import M1_CONTEXT_CHARACTER_LIMIT
from investment_research.modules.search.limits import MAX_CONTEXT_CHUNKS

MEMBER_POLICY: Final = "sec-mixed-units-v1"


@dataclass(frozen=True, slots=True)
class BoundMember:
    """One verified whole block, with its location inside a selected candidate."""

    ordinal: int
    start: int
    block: StructureBlock = field(repr=False)


@dataclass(frozen=True, slots=True)
class BoundCandidate:
    source: CanonicalCandidateSource = field(repr=False)
    members: tuple[BoundMember, ...] = field(repr=False)
    original_sha256: str | None = None

    def replay(self, proposal: UnvalidatedEvidenceReference) -> ValidatedEvidenceReference:
        """Translate exactly one contained chunk interval into a block-local interval."""
        left, right = proposal.start_character, proposal.end_character
        if (
            proposal.retrieval_candidate_id != self.source.retrieval_candidate_id
            or not 0 <= left < right <= len(self.source.text)
            or self.source.text[left:right] != proposal.exact_text
            or not proposal.exact_text.strip()
        ):
            raise CitableUnitError("invalid candidate quote")
        for member in self.members:
            block = member.block
            start, end = left - member.start, right - member.start
            if not 0 <= start < end <= len(block.text):
                continue
            if block.text[start:end] != proposal.exact_text:
                raise CitableUnitError("invalid block quote")
            pasted = block.source_locator_kind == SourceLocatorKind.TEXT_PASSAGE
            return ValidatedEvidenceReference(
                retrieval_candidate_id=proposal.retrieval_candidate_id,
                document_id=self.source.document_id,
                document_version_id=block.document_version_id,
                structure_block_id=block.id,
                source_locator_kind=block.source_locator_kind,
                page_number=block.page_number,
                source_start_character=block.start_character + start if pasted else None,
                source_end_character=block.start_character + end if pasted else None,
                start_character=start,
                end_character=end,
                exact_text=proposal.exact_text,
                text_sha256=sha256(proposal.exact_text.encode()).hexdigest(),
            )
        raise CitableUnitError("quote crosses a source boundary")


@dataclass(frozen=True, slots=True)
class MemberUnit:
    id: UUID
    member_ordinal: int
    proposal: UnvalidatedEvidenceReference = field(repr=False)


@dataclass(frozen=True, slots=True)
class MemberCatalog:
    workspace_id: UUID
    request_id: UUID
    run_id: UUID
    candidates: tuple[BoundCandidate, ...] = field(repr=False)
    units: tuple[MemberUnit, ...] = field(repr=False)
    reduced_coverage: bool

    def resolve(self, ids: tuple[UUID, ...]) -> tuple[ValidatedEvidenceReference, ...]:
        """Resolve only server-issued handles, never a provider-supplied block or offset."""
        if not 1 <= len(ids) <= M1_5_DEFAULT_STATEMENT_EVIDENCE_LIMIT or len(set(ids)) != len(ids):
            raise CitableUnitError("invalid source unit selection")
        units = {unit.id: unit for unit in self.units}
        candidates = {c.source.retrieval_candidate_id: c for c in self.candidates}
        if any(key not in units for key in ids):
            raise CitableUnitError("unknown source unit")
        return tuple(
            candidates[units[key].proposal.retrieval_candidate_id].replay(units[key].proposal)
            for key in ids
        )


def build_member_catalog(
    workspace_id: UUID,
    request_id: UUID,
    run_id: UUID,
    candidates: tuple[BoundCandidate, ...],
) -> MemberCatalog:
    """Keep a ranked prefix of complete candidates, never a partial row or paragraph."""
    if (
        len(candidates) > MAX_CONTEXT_CHUNKS
        or sum(len(c.source.text) for c in candidates) > M1_CONTEXT_CHARACTER_LIMIT
    ):
        raise CitableUnitLimitError("mixed citation context exceeds limits")
    units: list[MemberUnit] = []
    seen: set[UUID] = set()
    for i, candidate in enumerate(candidates):
        source = candidate.source
        pending: list[MemberUnit] = []
        for ordinal, member in enumerate(candidate.members):
            block = member.block
            if (
                block.workspace_id != workspace_id
                or block.document_version_id != source.document_version_id
                or block.id in seen
                or member.ordinal != ordinal
            ):
                raise CitableUnitError("invalid member identity")
            seen.add(block.id)
            for start, end in citable_source_ranges(
                block.text, pdf=block.source_locator_kind == SourceLocatorKind.PDF_PAGE
            ):
                if len(units) + len(pending) >= M1_5_CITABLE_UNIT_LIMIT:
                    if not i:
                        raise CitableUnitLimitError("first candidate exceeds unit budget")
                    return MemberCatalog(
                        workspace_id, request_id, run_id, candidates[:i], tuple(units), True
                    )
                identity = (
                    f"{MEMBER_POLICY}:{workspace_id}:{run_id}:{source.retrieval_candidate_id}:"
                    f"{ordinal}:{block.processing_run_id}:{block.id}:{start}:{end}"
                )
                proposal = UnvalidatedEvidenceReference(
                    retrieval_candidate_id=source.retrieval_candidate_id,
                    start_character=member.start + start,
                    end_character=member.start + end,
                    exact_text=block.text[start:end],
                )
                pending.append(MemberUnit(uuid5(request_id, identity), ordinal, proposal))
        if not pending:
            raise CitableUnitError("empty source candidate")
        units.extend(pending)
    return MemberCatalog(workspace_id, request_id, run_id, candidates, tuple(units), False)
