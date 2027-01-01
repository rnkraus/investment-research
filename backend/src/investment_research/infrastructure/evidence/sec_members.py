"""Canonical replay of selected mixed retrieval results."""

from collections import defaultdict
from dataclasses import dataclass, replace
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.sec_extraction import ExtractionSummary
from investment_research.infrastructure.database.session import SessionFactory
from investment_research.infrastructure.evidence.sec_periods import (
    load_period_lines,
    period_entries,
)
from investment_research.infrastructure.evidence.sec_tables import (
    load_html_table,
    table_entries,
)
from investment_research.infrastructure.search.postgresql import ImageRowReader
from investment_research.infrastructure.search.sec_lexical import MixedRetrievalProbe
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.evidence.application import eligible_dual_lane_origin
from investment_research.modules.evidence.contracts import (
    StatementSupportJudgment,
    ValidatedEvidenceReference,
)
from investment_research.modules.evidence.ports import StatementSupportEvaluator
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.domain import StructureBlock
from investment_research.modules.processing.html_chunking import (
    LEGACY_HTML_CHUNK_CONFIG,
    HtmlChunk,
    Member,
    build_html_chunks,
)
from investment_research.modules.processing.html_publication import (
    HtmlProcessingInput,
    PublishedHtmlBlock,
    verify_manifest_block,
)
from investment_research.modules.processing.html_tables import HtmlTable
from investment_research.modules.processing.persistence import (
    ChunkSourceRangeRow,
    StructureBlockRow,
)
from investment_research.modules.research.citable_unit_contracts import (
    M1_5_CITABLE_UNIT_LIMIT,
    CitableUnitError,
    CitableUnitLimitDetails,
    CitableUnitLimitError,
)
from investment_research.modules.research.contracts import (
    AnswerGenerationInput,
    AnswerGenerationSource,
    CanonicalCandidateSource,
    ResearchRetrievalResult,
    UnvalidatedGeneratedStatement,
)
from investment_research.modules.research.focus_selection import trim_for_budget
from investment_research.modules.research.member_citations import (
    BoundCandidate,
    BoundMember,
    MemberCatalog,
    build_member_catalog,
)
from investment_research.modules.search.contracts import (
    DenseQualificationRequest,
    DenseRetrievalHit,
    selects_image_evidence,
)
from investment_research.modules.search.domain import RetrievalMode
from investment_research.modules.search.limits import MAX_CONTEXT_CHUNKS
from investment_research.modules.search.persistence import RetrievalCandidateRow, RetrievalRunRow
from investment_research.modules.sec.persistence import SecHtmlExtractionRow
from investment_research.modules.sec.sources import SecSourceUnavailableError


def selected_members(
    db: Session, context: WorkspaceContext, run_id: UUID, request_id: UUID
) -> tuple[BoundCandidate, ...]:
    """Bind the entire selection to persisted rank, request, filters and active versions."""
    row = db.scalar(
        select(RetrievalRunRow).where(
            RetrievalRunRow.workspace_id == context.workspace_id,
            RetrievalRunRow.id == run_id,
            RetrievalRunRow.research_request_id == request_id,
        )
    )
    if row is None:
        raise CitableUnitError("foreign retrieval")
    run = row.to_domain()
    if (
        run.mode != RetrievalMode.DUAL_LANE
        or not run.embedding_config_version
        or not run.dense_index_config_version
    ):
        raise CitableUnitError("invalid retrieval bounds")
    c = RetrievalCandidateRow
    selected = db.scalars(
        select(c)
        .where(
            c.workspace_id == context.workspace_id,
            c.retrieval_run_id == run_id,
            c.selection_rank.is_not(None),
        )
        .order_by(c.selection_rank)
        .limit(MAX_CONTEXT_CHUNKS + 1)
    ).all()
    if not 0 < len(selected) <= min(MAX_CONTEXT_CHUNKS, run.context_chunk_limit or 0):
        raise CitableUnitError("incomplete retrieval")
    request = DenseQualificationRequest(
        provider_hits=tuple(
            DenseRetrievalHit(chunk_id=item.chunk_id, raw_score=item.raw_score) for item in selected
        ),
        filters=run.filters,
        lexical_config_version=run.lexical_config_version,
        embedding_config_version=run.embedding_config_version,
        dense_index_config_version=run.dense_index_config_version,
    )
    eligible = {hit.chunk_id: hit for hit in MixedRetrievalProbe(db).qualify(context, request)}
    if run.selector_config_version and selects_image_evidence(run.selector_config_version):
        eligible |= ImageRowReader(db).qualify(context, request)
    current = [eligible[item.chunk_id] for item in selected if item.chunk_id in eligible]
    if len(current) != len(selected) or sum(len(hit.text) for hit in current) > (
        run.context_character_limit or 0
    ):
        raise CitableUnitError("incomplete retrieval")
    sources = []
    for rank, (candidate, hit) in enumerate(zip(selected, current, strict=True), 1):
        if candidate.selection_rank != rank or not eligible_dual_lane_origin(
            candidate.origin, run.selector_config_version, hit.source_locator_kind
        ):
            raise CitableUnitError("changed candidate")
        sources.append(
            CanonicalCandidateSource(
                retrieval_candidate_id=candidate.id, **hit.model_dump(exclude={"raw_score"})
            )
        )
    return _members(db, context, tuple(sources))


def _bind_html(
    source: CanonicalCandidateSource,
    rows: list[tuple[ChunkSourceRangeRow, StructureBlock]],
    record: SecHtmlExtractionRow,
    manifest: dict[int, dict[str, object]],
) -> BoundCandidate:
    blocks: list[PublishedHtmlBlock] = []
    members: list[BoundMember] = []
    ranges: list[Member] = []
    for ordinal, (mapping, block) in enumerate(rows):
        if (
            mapping.ordinal != ordinal
            or block.processing_run_id != record.processing_run_id
            or block.document_version_id != source.document_version_id
            or record.document_version_id != source.document_version_id
            or block.source_locator_kind != SourceLocatorKind.HTML_BLOCK
            or block.ordinal not in manifest
        ):
            raise CitableUnitError("invalid HTML membership")
        checked = verify_manifest_block(block, manifest[block.ordinal])
        cell = checked.cell
        blocks.append(
            PublishedHtmlBlock(
                block,
                None if cell is None else (cell[0], cell[1], cell[2]),
                checked.continues_paragraph,
            )
        )
        members.append(BoundMember(ordinal, mapping.chunk_start, block))
        ranges.append(Member(block.id, mapping.chunk_start, mapping.chunk_end))
    # Rebuild separators from physical coordinates and continuation flags.
    # Membership is already fixed. Never classify a single chunk as a document footer.
    plans = build_html_chunks(
        HtmlProcessingInput((tuple(blocks),), (), 0), config=LEGACY_HTML_CHUNK_CONFIG
    )
    if (
        plans != (HtmlChunk(source.text, tuple(ranges)),)
        or members[0].block.id != source.structure_block_id
    ):
        raise CitableUnitError("inconsistent HTML chunk")
    return BoundCandidate(source, tuple(members), record.original_sha256)


def _members(
    db: Session, context: WorkspaceContext, sources: tuple[CanonicalCandidateSource, ...]
) -> tuple[BoundCandidate, ...]:
    r = ChunkSourceRangeRow
    b = StructureBlockRow
    scope = context.workspace_id
    legacy = {
        s.structure_block_id
        for s in sources
        if s.source_locator_kind != SourceLocatorKind.HTML_BLOCK
    }
    singles = {
        row.id: StructureBlock.model_validate(row, from_attributes=True)
        for row in db.scalars(select(b).where(b.workspace_id == scope, b.id.in_(legacy)))
    }
    grouped: dict[UUID, list[tuple[ChunkSourceRangeRow, StructureBlock]]] = defaultdict(list)
    for mapping, row in db.execute(
        select(r, b)
        .join(
            b,
            and_(
                b.workspace_id == r.workspace_id,
                b.id == r.structure_block_id,
                b.processing_run_id == r.processing_run_id,
                b.document_version_id == r.document_version_id,
            ),
        )
        .where(r.workspace_id == scope, r.chunk_id.in_(s.chunk_id for s in sources))
        .order_by(r.chunk_id, r.ordinal)
    ):
        grouped[mapping.chunk_id].append(
            (mapping, StructureBlock.model_validate(row, from_attributes=True))
        )
    by_run: dict[UUID, list[CanonicalCandidateSource]] = defaultdict(list)
    bound: dict[UUID, BoundCandidate] = {}
    tables: dict[UUID, list[dict[str, object]]] = {}
    above: dict[UUID, list[dict[str, object]]] = {}
    for source in sources:
        if source.source_locator_kind == SourceLocatorKind.HTML_BLOCK:
            rows = grouped[source.chunk_id]
            if not rows:
                raise CitableUnitError("missing HTML member")
            by_run[rows[0][1].processing_run_id].append(source)
        elif (
            source.source_locator_kind == SourceLocatorKind.PDF_PAGE and source.chunk_id in grouped
        ):
            # selected_members already checked complete ranges, scope, order and page.
            members = tuple(
                BoundMember(mapping.ordinal, mapping.chunk_start, block)
                for mapping, block in grouped[source.chunk_id]
            )
            if (
                members[0].block.id != source.structure_block_id
                or "\n".join(m.block.text for m in members) != source.text
                or any(
                    m.block.page_number != source.page_number
                    or m.block.source_locator_kind != SourceLocatorKind.PDF_PAGE
                    for m in members
                )
            ):
                raise CitableUnitError("invalid PDF membership")
            bound[source.chunk_id] = BoundCandidate(source, members)
        else:
            block = singles[source.structure_block_id]
            if source.text != block.text or source.chunk_id in grouped:
                raise CitableUnitError("invalid legacy block")
            bound[source.chunk_id] = BoundCandidate(source, (BoundMember(0, 0, block),))

    # Stream one manifest at a time, retaining only the selected blocks across runs.
    e = SecHtmlExtractionRow
    records = (
        select(e)
        .where(e.workspace_id == scope, e.processing_run_id.in_(by_run.keys()))
        .execution_options(yield_per=1)
    )
    for record in db.scalars(records):
        ExtractionSummary.from_record(record)
        manifest: dict[int, dict[str, object]] = {}
        for entry in record.block_manifest:
            ordinal = entry["ordinal"]
            if type(ordinal) is not int:
                raise CitableUnitError("invalid block ordinal")
            manifest[ordinal] = entry
        for source in by_run[record.processing_run_id]:
            rows = grouped[source.chunk_id]
            bound[source.chunk_id] = _bind_html(source, rows, record, manifest)
            entries = table_entries(record.block_manifest, rows[0][1].ordinal)
            if entries is not None:
                tables[source.chunk_id] = entries
            lines = period_entries(record.block_manifest, [block for _, block in rows])
            if lines is not None:
                above[source.chunk_id] = lines
    loaded: dict[tuple[UUID, object], HtmlTable] = {}
    for chunk_id, entries in tables.items():
        block = bound[chunk_id].members[0].block
        # Several selected passages can come from one table.
        key = (block.processing_run_id, entries[-1]["ordinal"])
        if key not in loaded:
            loaded[key] = load_html_table(
                db, scope, block.document_version_id, block.processing_run_id, entries
            )
        bound[chunk_id] = replace(bound[chunk_id], table=loaded[key])
    for chunk_id, entries in above.items():
        block = bound[chunk_id].members[0].block
        periods = load_period_lines(
            db, scope, block.document_version_id, block.processing_run_id, entries
        )
        bound[chunk_id] = replace(bound[chunk_id], periods=periods)
    return tuple(bound[s.chunk_id] for s in sources)


@dataclass(frozen=True, slots=True)
class MemberCitationProbe:
    sessions: SessionFactory

    def build(
        self, context: WorkspaceContext, retrieval_result: ResearchRetrievalResult
    ) -> AnswerGenerationInput:
        """Check the selected batch before handing any HTML to the simulated generator."""
        sources = retrieval_result.sources
        if any(s.source_locator_kind == SourceLocatorKind.HTML_BLOCK for s in sources):
            catalog = self.load(context, retrieval_result, allow_budget_trim=True)
            if catalog.reduced_coverage:
                raise CitableUnitLimitError(
                    "mixed unit budget exceeded",
                    details=CitableUnitLimitDetails(
                        kind="unit_count",
                        observed=M1_5_CITABLE_UNIT_LIMIT + 1,
                        limit=M1_5_CITABLE_UNIT_LIMIT,
                    ),
                )
        return AnswerGenerationInput(
            research_request_id=retrieval_result.request.id,
            question=retrieval_result.request.search_question,
            sources=tuple(AnswerGenerationSource.model_validate(s.model_dump()) for s in sources),
        )

    def load(
        self,
        context: WorkspaceContext,
        result: ResearchRetrievalResult,
        *,
        allow_budget_trim: bool = False,
    ) -> MemberCatalog:
        """Read a consistent bounded batch and detach it before support evaluation."""
        try:
            with self.sessions() as db:
                db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
                if result.request.workspace_id != context.workspace_id:
                    raise CitableUnitError("foreign retrieval")
                members = selected_members(db, context, result.retrieval_run.id, result.request.id)
                retained = tuple(m.source for m in members)
                if allow_budget_trim:
                    while len(retained) > len(result.sources):
                        retained = trim_for_budget(
                            retained, result.retrieval_run.filters.focus_versions
                        )
                if retained != result.sources:
                    raise CitableUnitError("changed candidate")
                return build_member_catalog(
                    context.workspace_id,
                    result.request.id,
                    result.retrieval_run.id,
                    tuple(m for m in members if m.source in retained),
                )
        except CitableUnitError:
            raise
        except ValueError, TypeError, KeyError, SecSourceUnavailableError:
            raise CitableUnitError("invalid citation snapshot") from None

    def check_statement(
        self,
        context: WorkspaceContext,
        result: ResearchRetrievalResult,
        catalog: MemberCatalog,
        statement: str,
        ids: tuple[UUID, ...],
        evaluator: StatementSupportEvaluator,
    ) -> tuple[tuple[ValidatedEvidenceReference, ...], StatementSupportJudgment]:
        """Only exact, current quotations enter the independent support check."""
        current = self.load(context, result)
        if current != catalog:
            raise CitableUnitError("stale citation snapshot")
        references = current.resolve(ids)
        proposals = {unit.id: unit.proposal for unit in current.units}
        checked = UnvalidatedGeneratedStatement(
            text=statement, evidence=tuple(proposals[key] for key in ids)
        )
        judgment = evaluator.evaluate(checked.text, tuple(ref.exact_text for ref in references))
        if self.load(context, result) != current:
            raise CitableUnitError("citation changed during support evaluation")
        return references, judgment
