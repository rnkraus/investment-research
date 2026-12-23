"""Offline-only checks for the frozen 7.12 corpus. Never log queries or source text."""

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from investment_research.infrastructure.evidence.sec_members import _bind_html
from investment_research.infrastructure.search.sec_lexical import SecLexicalProbe
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.application import M0_0_PROCESSING_PROFILE
from investment_research.modules.processing.domain import StructureBlock
from investment_research.modules.processing.html_sections import excludes_section, section_key
from investment_research.modules.processing.persistence import ChunkRow, ChunkSourceRangeRow
from investment_research.modules.research.citable_unit_contracts import CitableUnitError
from investment_research.modules.research.contracts import (
    CanonicalCandidateSource,
    UnvalidatedEvidenceReference,
)
from investment_research.modules.research.member_citations import (
    BoundCandidate,
    build_member_catalog,
)
from investment_research.modules.search.contracts import LexicalSearchQuery
from investment_research.modules.search.domain import RetrievalFilters
from investment_research.modules.sec.persistence import SecHtmlExtractionRow

CORPUS = "3cad245b6105f9bb9707ba3f6908d9bd119773fa8014b64bdee988d4bf4c1feb"
CONTROLS = {1: "data center", 5: "ai cloud", 7: "arr"}


@dataclass(frozen=True)
class Reference:
    phrase: str
    ordinal: int
    digest: str

    def identify(self, blocks: Sequence[StructureBlock]) -> UUID:
        (block,) = (b for b in blocks if b.ordinal == self.ordinal)
        if sha256(block.text.encode()).hexdigest() != self.digest:
            raise ValueError("8-K reference block changed")
        return block.id


REFERENCES = {
    3: Reference(
        "executive officers", 42, "ae0eea0b1b9e0a2ad823fd381275d215bf4e1c6069457f0a2a3b3e5506a7a60a"
    ),
    8: Reference(
        "financial results", 40, "29752155dd938ccaf544992be60ecf758d6a2ea5accc382439b03b9465ba869c"
    ),
    11: Reference(
        "annual meeting", 45, "f7d9ff94a9cfd71447687af28e21254fc3d723338daf153c9ba131b733ffd822"
    ),
    13: Reference(
        "board of directors", 41, "f081f419bedee3230354a63088bbcd0356bec5ae529abc80da71623fc729c74d"
    ),
    15: Reference(
        "compensatory arrangements",
        41,
        "fc77cf2022f293a572bb41401d5968af1b48efc4bd4f5eb6260c4e721516cd64",
    ),
}


def topic(position: int) -> str:
    if position in CONTROLS:
        return CONTROLS[position]
    if position in (3, 8, 11, 13, 15):
        return "exhibit"
    if position in (4, 16, 17):
        return "revenue"
    if position == 18:
        return "report"
    return "cash flows"


@dataclass(frozen=True)
class Measurement:
    position: int
    rank: int | None
    chunks: int
    members: int
    withheld: int
    units: int
    boundaries: int
    reduced: bool
    lexical_hits: int = 0
    phrase_in_blocks: bool = False
    plural_rank: int | None = None


# Keep the original 7.12 contract separate from 9.1's v4 packing.
# Totals are (chunks, searchable members, parser-withheld blocks).
STEP_7_TOTALS = (3773, 50219, 96)
V4_TOTALS = (295 + 3489, 3765 + 46436 - 8, 113 + 1)


def accepted(
    results: Sequence[Measurement], *, labelled: bool = False, current: bool = False
) -> bool:
    expected = V4_TOTALS if current else STEP_7_TOTALS
    return (
        [r.position for r in results] == list(range(1, 25))
        and (
            sum(r.chunks for r in results),
            sum(r.members for r in results),
            sum(r.withheld for r in results),
        )
        == expected
        and all(r.units >= r.members > 0 and r.boundaries == r.members - r.chunks for r in results)
        and all(r.rank is None or 1 <= r.rank <= 5 for r in results)
        and sum(r.rank is not None for r in results) >= 22
        and all(r.rank is not None for r in results if r.position in CONTROLS)
        and (not labelled or all(r.rank is not None for r in results if r.position in REFERENCES))
    )


def replay(context: WorkspaceContext, candidate: BoundCandidate) -> int:
    catalog = build_member_catalog(context.workspace_id, uuid4(), uuid4(), (candidate,))
    seen: set[UUID] = set()
    for unit in catalog.units:
        (ref,) = catalog.resolve((unit.id,))
        member = candidate.members[unit.member_ordinal]
        block = member.block
        assert (
            ref.structure_block_id == block.id
            and ref.document_version_id == block.document_version_id
        )
        assert ref.start_character == unit.proposal.start_character - member.start
        assert ref.end_character == unit.proposal.end_character - member.start
        exact = block.text[ref.start_character : ref.end_character]
        assert exact == ref.exact_text and ref.text_sha256 == sha256(exact.encode()).hexdigest()
        seen.add(block.id)
    assert len(seen) == len(candidate.members)
    for right in candidate.members[1:]:
        start, end = right.start - 2, right.start + 1
        crossing = UnvalidatedEvidenceReference(
            retrieval_candidate_id=candidate.source.retrieval_candidate_id,
            start_character=start,
            end_character=end,
            exact_text=candidate.source.text[start:end],
        )
        try:
            candidate.replay(crossing)
        except CitableUnitError:
            continue
        raise AssertionError("cross-member evidence accepted")
    return len(catalog.units)


def measure(
    db: Session,
    context: WorkspaceContext,
    position: int,
    document: UUID,
    record: SecHtmlExtractionRow,
    chunks: Sequence[ChunkRow],
    ranges: Sequence[ChunkSourceRangeRow],
    blocks: Sequence[StructureBlock],
    withheld: int,
    *,
    labelled: bool = False,
) -> Measurement:
    manifest = {
        int(i): item for item in record.block_manifest if isinstance(i := item["ordinal"], int)
    }
    by_id = {block.id: block for block in blocks}
    grouped: dict[UUID, list[tuple[ChunkSourceRangeRow, StructureBlock]]] = defaultdict(list)
    for item in ranges:
        grouped[item.chunk_id].append((item, by_id[item.structure_block_id]))
    assert len(by_id) == len(blocks) == len(manifest)
    searchable: set[UUID] = set()
    for block in blocks:
        entry = manifest[block.ordinal]
        key = section_key(entry)
        if key is None or not excludes_section(key, entry.get(key)):
            searchable.add(block.id)
    assert len(ranges) == len(searchable)
    assert searchable == {row.structure_block_id for row in ranges}
    reference = REFERENCES.get(position) if labelled else None
    expected = reference.identify(blocks) if reference else None
    query = LexicalSearchQuery(
        normalized_query=reference.phrase if reference else topic(position),
        filters=RetrievalFilters(document_ids=(document,)),
        lexical_config_version=M0_0_PROCESSING_PROFILE.lexical_config_version,
        lexical_strategy="websearch",
        candidate_limit=5,
    )
    probe = SecLexicalProbe(db)
    assert not probe.search(
        context, query.model_copy(update={"normalized_query": "zzsecabsentprobe"})
    )
    hits = probe.search(context, query)
    selected = {h.chunk_id: h for h in hits}
    bound: dict[UUID, BoundCandidate] = {}
    units = 0
    for chunk in chunks:
        source = CanonicalCandidateSource(
            retrieval_candidate_id=uuid4(),
            chunk_id=chunk.id,
            document_id=document,
            document_version_id=chunk.document_version_id,
            structure_block_id=chunk.structure_block_id,
            source_locator_kind=SourceLocatorKind.HTML_BLOCK,
            text=chunk.text,
        )
        candidate = _bind_html(source, grouped[chunk.id], record, manifest)
        units += replay(context, candidate)
        if chunk.id in selected:
            assert selected[chunk.id].model_dump(exclude={"raw_score"}) == source.model_dump(
                exclude={"retrieval_candidate_id"}
            )
            bound[chunk.id] = candidate
    assert len(bound) == len(hits) <= 5
    ranked = tuple(bound[h.chunk_id] for h in hits)
    catalog = build_member_catalog(context.workspace_id, uuid4(), uuid4(), ranked)
    pattern = re.compile(r"\b" + re.escape(query.normalized_query) + r"\b", re.IGNORECASE)
    ranks = {c.source.retrieval_candidate_id: i for i, c in enumerate(ranked, 1)}
    rank = plural_rank = None
    plural = re.compile(r"\bexhibits\b", re.IGNORECASE)
    for unit in catalog.units:
        (resolved,) = catalog.resolve((unit.id,))
        if expected is not None and resolved.structure_block_id != expected:
            continue
        exact = resolved.exact_text
        current = ranks[unit.proposal.retrieval_candidate_id]
        if pattern.search(exact):
            rank = current if rank is None else min(current, rank)
        # Diagnostic only. The frozen score still requires the literal singular.
        if query.normalized_query == "exhibit" and plural.search(exact):
            plural_rank = current if plural_rank is None else min(current, plural_rank)
    return Measurement(
        position,
        rank,
        len(chunks),
        len(searchable),
        withheld,
        units,
        len(ranges) - len(chunks),
        catalog.reduced_coverage,
        len(hits),
        any(pattern.search(block.text) for block in blocks),
        plural_rank,
    )
