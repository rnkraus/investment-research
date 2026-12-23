"""Private mixed-source catalog. Chunk offsets never escape as evidence coordinates."""

from dataclasses import dataclass, field
from typing import Final
from uuid import UUID, uuid5

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.evidence.contracts import (
    BoundCandidate as BoundCandidate,
)
from investment_research.modules.evidence.contracts import (
    BoundMember as BoundMember,
)
from investment_research.modules.evidence.contracts import (
    ValidatedEvidenceReference,
)
from investment_research.modules.research.citable_unit_contracts import (
    M1_5_CITABLE_UNIT_LIMIT,
    CitableUnitError,
    CitableUnitLimitError,
)
from investment_research.modules.research.citable_units import citable_source_ranges
from investment_research.modules.research.contracts import (
    M1_5_DEFAULT_STATEMENT_EVIDENCE_LIMIT,
    UnvalidatedEvidenceReference,
)
from investment_research.modules.search.contracts import M1_CONTEXT_CHARACTER_LIMIT
from investment_research.modules.search.limits import MAX_CONTEXT_CHUNKS

MEMBER_POLICY: Final = "sec-mixed-units-v1"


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


def _validate_mapping(candidate: BoundCandidate) -> None:
    """Require one lossless, ordered mapping before issuing any handles."""
    source = candidate.source
    if not candidate.members:
        raise CitableUnitError("empty source mapping")
    first = candidate.members[0].block
    if first.id != source.structure_block_id:
        raise CitableUnitError("wrong source anchor")
    end = 0
    for ordinal, member in enumerate(candidate.members):
        block = member.block
        if (
            block.processing_run_id != first.processing_run_id
            or block.ordinal != first.ordinal + ordinal
            or block.source_locator_kind != source.source_locator_kind
            or block.page_number != source.page_number
            or member.start != end + int(ordinal > 0)
        ):
            raise CitableUnitError("invalid source mapping")
        if ordinal and source.text[end : member.start] not in (" ", "\n", "\t"):
            raise CitableUnitError("invalid source separator")
        end = member.start + len(block.text)
        if source.text[member.start : end] != block.text:
            raise CitableUnitError("changed source block")
    if end != len(source.text):
        raise CitableUnitError("incomplete source mapping")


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
    if len({c.source.retrieval_candidate_id for c in candidates}) != len(candidates):
        raise CitableUnitError("duplicate candidate identity")
    units: list[MemberUnit] = []
    seen: set[UUID] = set()
    for i, candidate in enumerate(candidates):
        _validate_mapping(candidate)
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
