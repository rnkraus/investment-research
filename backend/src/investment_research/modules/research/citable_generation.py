"""Prepare canonical source-unit catalogs in a short, provider-free read scope."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from pydantic import ValidationError

from investment_research.modules.documents.domain import PAGE_LOCATORS, SourceLocatorKind
from investment_research.modules.evidence.application import ValidateGeneratedAnswerService
from investment_research.modules.evidence.ports import CanonicalEvidenceSourceReader
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.domain import StructureBlock
from investment_research.modules.research.citable_unit_contracts import (
    CitableAnswerGenerationInput,
    CitableUnitError,
    CitableUnitSource,
)
from investment_research.modules.research.citable_units import build_citable_unit_catalog
from investment_research.modules.research.company_priority import CompanyPriorityReader
from investment_research.modules.research.contracts import ResearchRetrievalResult
from investment_research.modules.search.report_source_context import (
    requested_citation_report,
    requested_report_period,
)


class CitableSourceReader(CanonicalEvidenceSourceReader, Protocol):
    """Reload selected candidate state and its original block in the same read scope."""

    def get_structure_block(
        self, context: WorkspaceContext, structure_block_id: UUID
    ) -> StructureBlock | None:
        """Return a detached immutable block inside the trusted workspace only."""


class CitableSourceUnitOfWork(Protocol):
    @property
    def sources(self) -> CitableSourceReader:
        """Return canonical readers bound to one short database session."""


type CitableSourceUnitOfWorkFactory = Callable[[], AbstractContextManager[CitableSourceUnitOfWork]]


@dataclass(frozen=True, slots=True)
class CitableGenerationInputBuilder:
    """Detach eligible blocks before catalog preparation or any model call."""

    unit_of_work_factory: CitableSourceUnitOfWorkFactory
    company_reader: CompanyPriorityReader | None = None

    def build(
        self, context: WorkspaceContext, retrieval_result: ResearchRetrievalResult
    ) -> CitableAnswerGenerationInput:
        if (
            retrieval_result.request.workspace_id != context.workspace_id
            or retrieval_result.retrieval_run.workspace_id != context.workspace_id
            or retrieval_result.retrieval_run.research_request_id != retrieval_result.request.id
        ):
            raise CitableUnitError("source-unit preparation scope is invalid")
        requested_report = requested_citation_report(retrieval_result.request.search_question)
        company_documents = (
            self._report_company_documents(context, retrieval_result, requested_report.issuer)
            if requested_report is not None
            else None
        )
        sources: list[CitableUnitSource] = []
        with self.unit_of_work_factory() as unit_of_work:
            for selected in retrieval_result.sources:
                canonical = unit_of_work.sources.get_source(
                    context, retrieval_result.retrieval_run.id, selected.retrieval_candidate_id
                )
                if canonical is None or not ValidateGeneratedAnswerService.is_source_eligible(
                    context, retrieval_result.retrieval_run.id, canonical
                ):
                    raise CitableUnitError("selected source is no longer eligible")
                if (
                    canonical.retrieval_candidate_id != selected.retrieval_candidate_id
                    or canonical.chunk_id != selected.chunk_id
                    or canonical.document_id != selected.document_id
                    or canonical.document_version_id != selected.document_version_id
                    or canonical.structure_block_id != selected.structure_block_id
                    or canonical.source_locator_kind != selected.source_locator_kind
                    or canonical.page_number != selected.page_number
                    or canonical.chunk_text != selected.text
                ):
                    raise CitableUnitError("selected source does not match canonical state")
                report_title = (
                    canonical.document_title
                    if canonical.document_category is not None
                    and canonical.source_locator_kind
                    in (*PAGE_LOCATORS, SourceLocatorKind.HTML_BLOCK)
                    else None
                )
                if requested_report is not None and company_documents is not None:
                    if (
                        canonical.document_id not in company_documents
                        or canonical.document_title is None
                        or requested_report_period(
                            canonical.document_title,
                            requested_report,
                            category=canonical.document_category,
                        )
                        is None
                    ):
                        continue
                    report_title = canonical.document_title
                tail: tuple[StructureBlock, ...] = ()
                table = canonical.html_binding.table if canonical.html_binding else None
                periods = canonical.html_binding.periods if canonical.html_binding else {}
                if (
                    selected.source_locator_kind == SourceLocatorKind.HTML_BLOCK
                    or canonical.html_binding is not None
                ):
                    binding = canonical.html_binding
                    if binding is None or binding.source != selected or not binding.members:
                        raise CitableUnitError("selected mapped source has no matching binding")
                    block: StructureBlock | None = binding.members[0].block
                    tail = tuple(member.block for member in binding.members[1:])
                else:
                    block = unit_of_work.sources.get_structure_block(
                        context, selected.structure_block_id
                    )
                if block is None or (
                    block.workspace_id != context.workspace_id
                    or block.start_character != canonical.structure_block_start_character
                    or block.end_character != canonical.structure_block_end_character
                ):
                    raise CitableUnitError("selected source has no matching canonical block")
                if table is not None and table.not_citable.issuperset(
                    item.id for item in (block, *tail)
                ):
                    # Without one certain value or other text, this passage cannot support anything.
                    continue
                try:
                    sources.append(
                        CitableUnitSource(
                            source=selected,
                            block=block,
                            html_tail=tail,
                            transcript_contexts=canonical.candidate_turns(),
                            table_unit_header=canonical.table_unit_header,
                            table_pair=canonical.table_pair,
                            html_table=table,
                            html_periods=periods,
                            report_title=report_title,
                            text_source_author=canonical.text_source_author,
                        )
                    )
                except ValidationError:
                    raise CitableUnitError("selected source has an invalid block mapping") from None
        catalog = build_citable_unit_catalog(
            context=context,
            research_request_id=retrieval_result.request.id,
            sources=tuple(sources),
        )
        return CitableAnswerGenerationInput.from_catalog(
            context=context, question=retrieval_result.request.search_question, catalog=catalog
        )

    def _report_company_documents(
        self,
        context: WorkspaceContext,
        retrieval_result: ResearchRetrievalResult,
        issuer: str | None,
    ) -> frozenset[UUID] | None:
        """Use the explicit company filter or a uniquely resolved reviewed company."""

        documents = frozenset(source.document_id for source in retrieval_result.sources)
        if issuer is None and retrieval_result.retrieval_run.filters.has_single_company_scope:
            return documents
        if self.company_reader is None:
            return None
        if issuer is not None:
            match = self.company_reader.resolve(context, issuer, documents, explicit_mention=True)
            return match.document_ids if match.matched_company_count == 1 else None
        question = retrieval_result.request.search_question
        match = self.company_reader.resolve(context, question, documents)
        without_possessives = question.replace("\u2019s ", " ").replace("'s ", " ")
        if match.reason == "no_company_match" and without_possessives != question:
            match = self.company_reader.resolve(context, without_possessives, documents)
        return match.document_ids if match.matched_company_count == 1 else None
