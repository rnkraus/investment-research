"""Read the canonical research records behind conversation turns across module tables.

This read-only adapter joins research, retrieval, evidence, and document rows, like the deletion
adapters, because no single module owns all of them. Every query is workspace-scoped and returns
validated citations by reference. Warning passages are separately checked against active sources.
"""

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from hashlib import sha256
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import select
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.document_titles import display_title
from investment_research.modules.documents.domain import DocumentLifecycleState, SourceLocatorKind
from investment_research.modules.documents.persistence import DocumentRow, DocumentVersionRow
from investment_research.modules.evidence.persistence import EvidenceSpanRow, StatementEvidenceRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.persistence import ChunkRow, StructureBlockRow
from investment_research.modules.research.conversation_records import (
    ConversationCitationRecord,
    ConversationStatementRecord,
    ResearchTurnRecord,
    SupportWarning,
    WarningPassage,
    WarningRange,
)
from investment_research.modules.research.domain import Answer
from investment_research.modules.research.persistence import (
    AnswerRow,
    AnswerStatementRow,
    ResearchRequestRow,
)
from investment_research.modules.search.domain import RetrievalFilters
from investment_research.modules.search.persistence import RetrievalCandidateRow, RetrievalRunRow

_WARNING_LIST = TypeAdapter(tuple[SupportWarning[WarningRange], ...])


class PostgresConversationHistoryReader:
    """Load requests, filters, latest answers, and citation references for turns."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def read_turns(
        self, context: WorkspaceContext, research_request_ids: Sequence[UUID]
    ) -> Mapping[UUID, ResearchTurnRecord]:
        """Return records for visible requests; foreign or missing identifiers are omitted."""

        if not research_request_ids:
            return {}
        workspace_id = context.workspace_id
        requests = {
            row.id: row.to_domain()
            for row in self._session.scalars(
                select(ResearchRequestRow).where(
                    ResearchRequestRow.workspace_id == workspace_id,
                    ResearchRequestRow.id.in_(research_request_ids),
                )
            )
        }
        if not requests:
            return {}

        filters: dict[UUID, RetrievalFilters] = {}
        for run in self._session.scalars(
            select(RetrievalRunRow)
            .where(
                RetrievalRunRow.workspace_id == workspace_id,
                RetrievalRunRow.research_request_id.in_(requests),
            )
            .order_by(RetrievalRunRow.started_at, RetrievalRunRow.id)
        ):
            # The first run carries the filters the request was submitted with.
            request_id = run.research_request_id
            if request_id not in filters:
                filters[request_id] = run.to_domain().filters
                request = requests[request_id]
                if run.query_text != request.question:
                    requests[request_id] = request.model_copy(
                        update={"resolved_question": run.query_text}
                    )

        answers: dict[UUID, Answer] = {}
        stored: dict[UUID, tuple[SupportWarning[WarningRange], ...]] = {}
        for answer_row in self._session.scalars(
            select(AnswerRow)
            .where(
                AnswerRow.workspace_id == workspace_id,
                AnswerRow.research_request_id.in_(requests),
            )
            .order_by(AnswerRow.version_number.desc())
        ):
            if answer_row.research_request_id not in answers:
                answers[answer_row.research_request_id] = answer_row.to_domain()
                if answer_row.support_warnings:
                    stored[answer_row.research_request_id] = _WARNING_LIST.validate_python(
                        answer_row.support_warnings
                    )

        warnings = self._warnings(context, answers, stored)
        statements, cited = self._statements(context, {a.id: a for a in answers.values()})
        return {
            request_id: ResearchTurnRecord(
                request=request,
                filters=filters.get(request_id),
                answer=answers.get(request_id),
                statements=statements.get(request_id, ()),
                support_warnings=warnings.get(request_id, ()),
                cited_document_ids=frozenset(cited.get(request_id, ())),
            )
            for request_id, request in requests.items()
        }

    def _warnings(
        self,
        context: WorkspaceContext,
        answers: Mapping[UUID, Answer],
        stored: Mapping[UUID, tuple[SupportWarning[WarningRange], ...]],
    ) -> dict[UUID, tuple[SupportWarning[WarningPassage], ...]]:
        """Resolve only unchanged original passages belonging to this answer's retrieval run."""
        if not stored:
            return {}
        ids = {
            ref.candidate_id for items in stored.values() for item in items for ref in item.passages
        }
        workspace = context.workspace_id
        rows = self._session.execute(
            select(
                RetrievalCandidateRow.id,
                RetrievalCandidateRow.retrieval_run_id,
                StructureBlockRow.text,
                StructureBlockRow.page_number,
                display_title(),
            )
            .select_from(RetrievalCandidateRow)
            .join(ChunkRow, ChunkRow.id == RetrievalCandidateRow.chunk_id)
            .join(StructureBlockRow, StructureBlockRow.id == ChunkRow.structure_block_id)
            .join(DocumentVersionRow, DocumentVersionRow.id == ChunkRow.document_version_id)
            .join(DocumentRow, DocumentRow.id == DocumentVersionRow.document_id)
            .where(
                RetrievalCandidateRow.workspace_id == workspace,
                RetrievalCandidateRow.id.in_(ids),
                ChunkRow.workspace_id == workspace,
                StructureBlockRow.workspace_id == workspace,
                StructureBlockRow.document_version_id == ChunkRow.document_version_id,
                StructureBlockRow.processing_run_id == ChunkRow.processing_run_id,
                DocumentVersionRow.workspace_id == workspace,
                DocumentRow.workspace_id == workspace,
                DocumentRow.current_version_id == DocumentVersionRow.id,
                DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
            )
        )
        sources = {
            (run, candidate): (text, page, title) for candidate, run, text, page, title in rows
        }
        result: dict[UUID, tuple[SupportWarning[WarningPassage], ...]] = {}
        for request_id, items in stored.items():
            resolved = []
            for item in items:
                passages = []
                for ref in item.passages:
                    source = sources.get((answers[request_id].retrieval_run_id, ref.candidate_id))
                    if source is None:
                        break
                    text, page, title = source
                    excerpt = text[ref.start : ref.end]
                    if (
                        ref.end > len(text)
                        or not excerpt
                        or sha256(excerpt.encode()).hexdigest() != ref.sha256
                    ):
                        break
                    passages.append(WarningPassage(title=title, page_number=page, text=excerpt))
                else:
                    resolved.append(
                        SupportWarning[WarningPassage](
                            ordinal=item.ordinal,
                            text=item.text,
                            reason=item.reason,
                            passages=tuple(passages),
                        )
                    )
            if len(resolved) == len(items):
                result[request_id] = tuple(resolved)
        return result

    def active_document_ids(
        self, context: WorkspaceContext, document_ids: Collection[UUID]
    ) -> frozenset[UUID]:
        """Return the given documents that are active; purge-pending ones are excluded."""

        if not document_ids:
            return frozenset()
        return frozenset(
            self._session.scalars(
                select(DocumentRow.id).where(
                    DocumentRow.workspace_id == context.workspace_id,
                    DocumentRow.id.in_(document_ids),
                    DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
                )
            )
        )

    def _statements(
        self, context: WorkspaceContext, answers: Mapping[UUID, Answer]
    ) -> tuple[
        dict[UUID, tuple[ConversationStatementRecord, ...]],
        dict[UUID, set[UUID]],
    ]:
        """Return statements per request and the documents their citations point to."""

        if not answers:
            return {}, {}
        workspace_id = context.workspace_id
        statement_rows = tuple(
            self._session.scalars(
                select(AnswerStatementRow)
                .where(
                    AnswerStatementRow.workspace_id == workspace_id,
                    AnswerStatementRow.answer_id.in_(answers),
                )
                .order_by(AnswerStatementRow.answer_id, AnswerStatementRow.ordinal)
            )
        )
        citations: dict[UUID, list[ConversationCitationRecord]] = defaultdict(list)
        cited_by_statement: dict[UUID, set[UUID]] = defaultdict(set)
        if statement_rows:
            answer_ids = {row.id: row.answer_id for row in statement_rows}
            rows = self._session.execute(
                select(
                    StatementEvidenceRow,
                    DocumentVersionRow.document_id,
                    EvidenceSpanRow.source_locator_kind,
                )
                .join(
                    EvidenceSpanRow,
                    (EvidenceSpanRow.workspace_id == StatementEvidenceRow.workspace_id)
                    & (EvidenceSpanRow.id == StatementEvidenceRow.evidence_span_id),
                )
                .join(
                    DocumentVersionRow,
                    (DocumentVersionRow.workspace_id == EvidenceSpanRow.workspace_id)
                    & (DocumentVersionRow.id == EvidenceSpanRow.document_version_id),
                )
                .where(
                    StatementEvidenceRow.workspace_id == workspace_id,
                    StatementEvidenceRow.answer_statement_id.in_(
                        [row.id for row in statement_rows]
                    ),
                )
                .order_by(
                    StatementEvidenceRow.answer_statement_id,
                    StatementEvidenceRow.display_order,
                )
            )
            for relationship, document_id, kind in rows:
                citations[relationship.answer_statement_id].append(
                    ConversationCitationRecord(
                        evidence_span_id=relationship.evidence_span_id,
                        relationship=relationship.relationship,
                        display_order=relationship.display_order,
                        sec_answer_id=(
                            answer_ids[relationship.answer_statement_id]
                            if kind == SourceLocatorKind.HTML_BLOCK
                            else None
                        ),
                    )
                )
                cited_by_statement[relationship.answer_statement_id].add(document_id)

        statements: dict[UUID, list[ConversationStatementRecord]] = defaultdict(list)
        cited: dict[UUID, set[UUID]] = defaultdict(set)
        for row in statement_rows:
            request_id = answers[row.answer_id].research_request_id
            statements[request_id].append(
                ConversationStatementRecord(
                    statement_id=row.id,
                    ordinal=row.ordinal,
                    text=row.text,
                    citations=tuple(citations[row.id]),
                )
            )
            cited[request_id] |= cited_by_statement[row.id]
        return {key: tuple(value) for key, value in statements.items()}, cited
