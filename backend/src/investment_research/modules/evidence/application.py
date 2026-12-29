"""Application service for fail-closed canonical evidence validation."""

from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
from threading import Lock
from time import monotonic
from uuid import UUID, uuid4

from pydantic import ValidationError

from investment_research.modules.documents.domain import (
    RESEARCH_LOCATORS,
    DocumentLifecycleState,
    SourceLocatorKind,
)
from investment_research.modules.evidence.contracts import (
    MAX_CITATION_WHITESPACE,
    CanonicalEvidenceSource,
    ContextualStatementSupportInput,
    EvidenceSpanAdjacency,
    EvidenceValidationDecision,
    ResolvedEvidenceSpan,
    StatementSupportJudgment,
    ValidatedEvidenceReference,
    ValidatedStatementProposal,
    ValidationFinding,
)
from investment_research.modules.evidence.domain import EvidenceSpan, ValidationRule
from investment_research.modules.evidence.ports import (
    CanonicalEvidenceSourceReader,
    ContextualStatementSupportEvaluator,
    ContextualSupportBatch,
    EvaluateContextualSupportBatch,
    EvidenceReadUnitOfWorkFactory,
    StatementSupportContextBuilder,
    StatementSupportEvaluator,
    StatementSupportProviderContractError,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.domain import ProcessingState, StructureBlock
from investment_research.modules.processing.image_evidence import IMAGE_EVIDENCE_PROFILE
from investment_research.modules.research.citable_unit_contracts import CitableUnitError
from investment_research.modules.research.contracts import (
    UnvalidatedEvidenceReference,
    UnvalidatedGeneratedAnswer,
)
from investment_research.modules.research.domain import CoverageStatus
from investment_research.modules.search.contracts import selects_image_evidence
from investment_research.modules.search.domain import RetrievalMode, RetrievalOrigin
from investment_research.modules.search.fusion_contracts import (
    COMPANY_PAGE_RRF_SELECTOR_VERSIONS,
    LUNA_RERANK_SELECTOR_VERSIONS,
)
from investment_research.modules.search.page_context import PAGE_SELECTOR_VERSIONS
from investment_research.modules.search.text_neighbors import TEXT_NEIGHBOR_SELECTOR_VERSIONS

_EXPANDING_SELECTORS = frozenset(
    {
        *PAGE_SELECTOR_VERSIONS,
        *COMPANY_PAGE_RRF_SELECTOR_VERSIONS,
        *LUNA_RERANK_SELECTOR_VERSIONS,
    }
)


def eligible_dual_lane_origin(
    origin: RetrievalOrigin, selector: str | None, locator: SourceLocatorKind
) -> bool:
    """Only legacy PDF and text hits may come from structured context expansion.

    Rows read from images can only come from there, and only if the run added them.
    """
    if locator is SourceLocatorKind.PDF_IMAGE_REGION:
        return (
            origin is RetrievalOrigin.STRUCTURED
            and selector in _EXPANDING_SELECTORS
            and selects_image_evidence(selector)
        )
    if origin in (RetrievalOrigin.LEXICAL, RetrievalOrigin.DENSE):
        return True
    if origin != RetrievalOrigin.STRUCTURED or locator not in RESEARCH_LOCATORS:
        return False
    return selector in _EXPANDING_SELECTORS or (
        selector in TEXT_NEIGHBOR_SELECTOR_VERSIONS and locator == SourceLocatorKind.TEXT_PASSAGE
    )


def _is_image_row_eligible(source: CanonicalEvidenceSource, retrieval_run_id: UUID) -> bool:
    """Accept a row of the active reading only beside the text layer that this run searched.

    The canonical reader sets image_row only if the page image and that text layer exist.
    """
    return (
        source.image_row is not None
        and source.retrieval_run_id == retrieval_run_id
        and source.retrieval_mode is RetrievalMode.DUAL_LANE
        and source.selection_rank is not None
        and source.chunk_set_is_active
        and source.chunk_set_lexical_config_version == IMAGE_EVIDENCE_PROFILE
        and source.processing_lexical_config_version == IMAGE_EVIDENCE_PROFILE
        and source.processing_state is ProcessingState.LEXICAL_READY
        and eligible_dual_lane_origin(
            source.origin, source.retrieval_selector_config_version, source.source_locator_kind
        )
    )


class EvidenceSpanUnavailableError(Exception):
    """Hide whether a citation span is unknown, inaccessible, stale, or unlinked."""


def _span_adjacency(
    span: EvidenceSpan, block: StructureBlock | None
) -> EvidenceSpanAdjacency | None:
    if (
        block is None
        # Each row read from an image has its own places on the page, so it is shown alone.
        or span.source_locator_kind is SourceLocatorKind.PDF_IMAGE_REGION
        or block.id != span.structure_block_id
        or block.workspace_id != span.workspace_id
        or block.document_version_id != span.document_version_id
        or block.source_locator_kind != span.source_locator_kind
        or block.page_number != span.page_number
        or block.text[span.start_character : span.end_character] != span.exact_text
    ):
        return None

    before = block.text[: span.start_character]
    after = block.text[span.end_character :]
    prefix = after[:MAX_CITATION_WHITESPACE]
    return EvidenceSpanAdjacency(
        processing_run_id=block.processing_run_id,
        block_ordinal=block.ordinal,
        starts_block=not before.strip(),
        ends_block=not after.strip(),
        following_whitespace=prefix[: len(prefix) - len(prefix.lstrip())],
    )


class ResolveEvidenceSpanService:
    """Authorize one exact citation against current canonical archive state."""

    _TEMPORARY_LIMIT = 4096
    _TEMPORARY_SECONDS = 3600

    def __init__(self, unit_of_work_factory: EvidenceReadUnitOfWorkFactory) -> None:
        self._unit_of_work_factory = unit_of_work_factory
        self._temporary: OrderedDict[UUID, tuple[float, WorkspaceContext, UUID]] = OrderedDict()
        self._lock = Lock()

    def issue_incognito_reference(self, context: WorkspaceContext, span_id: UUID) -> UUID:
        """Issue a local, identity-bound reference for a validated outgoing citation."""
        with self._lock:
            now = monotonic()
            while self._temporary and (
                len(self._temporary) >= self._TEMPORARY_LIMIT
                or next(iter(self._temporary.values()))[0] <= now
            ):
                self._temporary.popitem(last=False)
            reference = uuid4()
            self._temporary[reference] = (now + self._TEMPORARY_SECONDS, context, span_id)
            return reference

    def _temporary_span(self, context: WorkspaceContext, reference: UUID) -> UUID | None:
        with self._lock:
            entry = self._temporary.get(reference)
            if entry is None:
                return None
            expires, owner, span_id = entry
            if expires <= monotonic() or owner != context:
                raise EvidenceSpanUnavailableError("evidence span is unavailable")
            return span_id

    def require_incognito_span_id(self, context: WorkspaceContext, reference: UUID) -> UUID:
        """Resolve only a live owner-bound reference, never a caller-supplied span ID."""
        span_id = self._temporary_span(context, reference)
        if span_id is None:
            raise EvidenceSpanUnavailableError("evidence span is unavailable")
        return span_id

    def resolve(
        self,
        context: WorkspaceContext,
        evidence_span_id: UUID,
    ) -> ResolvedEvidenceSpan:
        """Return one current validated span or the uniform unavailable outcome."""

        temporary = self._temporary_span(context, evidence_span_id)
        span_id = temporary or evidence_span_id
        with self._unit_of_work_factory() as unit_of_work:
            source = unit_of_work.evidence_spans.get_span_source(
                context,
                span_id,
            )

        if (
            source is None
            or source.span.source_locator_kind
            not in (*RESEARCH_LOCATORS, SourceLocatorKind.PDF_IMAGE_REGION)
            or source.span.id != span_id
            or source.span.workspace_id != context.workspace_id
            or source.document_lifecycle_state is not DocumentLifecycleState.ACTIVE
            or source.document_current_version_id != source.span.document_version_id
            or (temporary is None and not source.linked_to_streamed_answer)
        ):
            raise EvidenceSpanUnavailableError("evidence span is unavailable")

        return ResolvedEvidenceSpan(
            span=source.span,
            document_id=source.document_id,
            document_title=source.document_title,
            author_name=source.author_name,
            username=source.username,
            published_at=source.published_at,
            adjacency=_span_adjacency(source.span, source.structure_block),
        )


type StatementRules = tuple[tuple[ValidationRule, bool, str], ...]


@dataclass(frozen=True, slots=True)
class _PreparedStatement:
    text: str
    references: tuple[ValidatedEvidenceReference, ...]
    rules: StatementRules


class ValidateGeneratedAnswerService:
    """Recheck every generated claim against canonical scoped source state."""

    def __init__(
        self,
        *,
        source_reader: CanonicalEvidenceSourceReader,
        support_evaluator: StatementSupportEvaluator,
        support_context_builder: StatementSupportContextBuilder | None = None,
        evaluate_support_batch: EvaluateContextualSupportBatch | None = None,
    ) -> None:
        if support_context_builder is not None and not isinstance(
            support_evaluator, ContextualStatementSupportEvaluator
        ):
            raise ValueError("support context requires a contextual evaluator")
        if evaluate_support_batch is not None and support_context_builder is None:
            raise ValueError("support batching requires a contextual input builder")
        self._source_reader = source_reader
        self._support_evaluator = support_evaluator
        self._support_context_builder = support_context_builder
        self._evaluate_support_batch = evaluate_support_batch

    @classmethod
    def is_source_eligible(
        cls,
        context: WorkspaceContext,
        retrieval_run_id: UUID,
        source: CanonicalEvidenceSource,
    ) -> bool:
        """Qualify a complete canonical source before exposing it to generation."""

        return (
            source.workspace_id == context.workspace_id
            and source.document_lifecycle_state is DocumentLifecycleState.ACTIVE
            and source.document_current_version_id == source.document_version_id
            and (
                source.html_binding is not None or source.chunk_text == source.structure_block_text
            )
            and cls._is_retrieval_candidate_eligible(source, retrieval_run_id)
            and cls._is_temporally_eligible(source)
        )

    def validate(
        self,
        context: WorkspaceContext,
        retrieval_run_id: UUID,
        generated_answer: UnvalidatedGeneratedAnswer,
        *,
        observation_question: str | None = None,
        fulfillment_question: str | None = None,
        expected_unsupported: frozenset[int] = frozenset(),
    ) -> EvidenceValidationDecision:
        """Return only content that survives every server-side evidence rule."""

        if generated_answer.coverage_status is CoverageStatus.INSUFFICIENT:
            return EvidenceValidationDecision(
                accepted=True,
                coverage_status=CoverageStatus.INSUFFICIENT,
                statements=(),
                findings=(
                    ValidationFinding(
                        rule=ValidationRule.COVERAGE,
                        passed=True,
                    ),
                ),
            )

        sources: dict[UUID, CanonicalEvidenceSource | None] = {}
        prepared: list[_PreparedStatement] = []
        contextual_inputs: ContextualSupportBatch = {}
        judgments: dict[int, StatementSupportJudgment] = {}

        for ordinal, statement in enumerate(generated_answer.statements):
            statement_sources: list[CanonicalEvidenceSource | None] = []
            validated_references: list[ValidatedEvidenceReference] = []
            for reference in statement.evidence:
                if reference.retrieval_candidate_id not in sources:
                    sources[reference.retrieval_candidate_id] = self._source_reader.get_source(
                        context,
                        retrieval_run_id,
                        reference.retrieval_candidate_id,
                    )
                source = sources[reference.retrieval_candidate_id]
                statement_sources.append(source)
                validated_reference = self._validate_exact_reference(reference, source)
                if validated_reference is not None:
                    validated_references.append(validated_reference)

            rules, support_input = self._prepare_statement_rules(
                context=context,
                retrieval_run_id=retrieval_run_id,
                statement_text=statement.text,
                sources=statement_sources,
                validated_references=validated_references,
                expected_reference_count=len(statement.evidence),
            )
            prepared.append(_PreparedStatement(statement.text, tuple(validated_references), rules))
            if support_input is not None:
                if observation_question is not None or fulfillment_question is not None:
                    support_input = ContextualStatementSupportInput.model_validate(
                        support_input.model_dump()
                        | {
                            "observation_question": observation_question,
                            "fulfillment_question": fulfillment_question,
                        }
                    )
                contextual_inputs[ordinal] = support_input
            elif self._support_context_builder is None and len(validated_references) == len(
                statement.evidence
            ):
                judgments[ordinal] = self._support_evaluator.evaluate(
                    statement.text,
                    tuple(reference.exact_text for reference in validated_references),
                )

        if contextual_inputs:
            if self._evaluate_support_batch is not None:
                judgments = self._evaluate_support_batch(contextual_inputs)
                if judgments.keys() != contextual_inputs.keys():
                    raise StatementSupportProviderContractError(
                        "support judgments do not match the submitted statements"
                    )
            else:
                evaluator = self._support_evaluator
                if not isinstance(evaluator, ContextualStatementSupportEvaluator):
                    raise RuntimeError("contextual support inputs require a contextual evaluator")
                judgments = {
                    ordinal: evaluator.evaluate_contextual(request)
                    for ordinal, request in contextual_inputs.items()
                }

        findings: list[ValidationFinding] = []
        validated_statements: list[ValidatedStatementProposal] = []
        for ordinal, statement_input in enumerate(prepared):
            judgment = judgments.get(ordinal)
            supported = judgment is not None and judgment.decision.supported
            rule_results = (
                *statement_input.rules,
                (
                    ValidationRule.STATEMENT_SUPPORT,
                    supported,
                    "Canonical evidence does not support the complete statement.",
                ),
            )
            findings.extend(
                ValidationFinding(
                    rule=rule,
                    statement_ordinal=ordinal,
                    passed=passed,
                    reason=None if passed else reason,
                    support_reason=(
                        judgment.diagnostic_reason
                        if rule is ValidationRule.STATEMENT_SUPPORT
                        and not supported
                        and judgment is not None
                        else None
                    ),
                )
                for rule, passed, reason in rule_results
            )
            if all(passed for _, passed, _ in rule_results):
                validated_statements.append(
                    ValidatedStatementProposal(
                        ordinal=ordinal,
                        text=statement_input.text,
                        evidence=statement_input.references,
                    )
                )

        # Only the canonical replay can retain a subset. Every original source must
        # still qualify and every recorded judgment must match its original ordinal.
        unsupported = frozenset(
            ordinal for ordinal, judgment in judgments.items() if not judgment.decision.supported
        )
        if (
            expected_unsupported
            and unsupported == expected_unsupported
            and validated_statements
            and len(validated_statements) + len(unsupported) == len(prepared)
            and all(f.passed or f.rule is ValidationRule.STATEMENT_SUPPORT for f in findings)
        ):
            positions = {item.ordinal: index for index, item in enumerate(validated_statements)}
            return EvidenceValidationDecision(
                accepted=True,
                coverage_status=CoverageStatus.PARTIAL,
                statements=tuple(
                    item.model_copy(update={"ordinal": positions[item.ordinal]})
                    for item in validated_statements
                ),
                findings=(
                    *(
                        f.model_copy(update={"statement_ordinal": positions[f.statement_ordinal]})
                        for f in findings
                        if f.statement_ordinal is not None and f.statement_ordinal in positions
                    ),
                    ValidationFinding(rule=ValidationRule.COVERAGE, passed=True),
                ),
            )

        all_statements_valid = len(validated_statements) == len(generated_answer.statements)
        findings.append(
            ValidationFinding(
                rule=ValidationRule.COVERAGE,
                passed=all_statements_valid,
                reason=(
                    None if all_statements_valid else "Answer contains unvalidated statements."
                ),
            )
        )
        if not all_statements_valid:
            return EvidenceValidationDecision(
                accepted=False,
                coverage_status=None,
                statements=(),
                findings=tuple(findings),
            )
        return EvidenceValidationDecision(
            accepted=True,
            coverage_status=generated_answer.coverage_status,
            statements=tuple(validated_statements),
            findings=tuple(findings),
        )

    def _prepare_statement_rules(
        self,
        *,
        context: WorkspaceContext,
        retrieval_run_id: UUID,
        statement_text: str,
        sources: list[CanonicalEvidenceSource | None],
        validated_references: list[ValidatedEvidenceReference],
        expected_reference_count: int,
    ) -> tuple[StatementRules, ContextualStatementSupportInput | None]:
        """Check canonical eligibility before preparing any contextual provider input."""

        source_present = all(source is not None for source in sources)
        workspace_valid = source_present and all(
            source is not None and source.workspace_id == context.workspace_id for source in sources
        )
        candidate_valid = source_present and all(
            source is not None and self._is_retrieval_candidate_eligible(source, retrieval_run_id)
            for source in sources
        )
        active_version_valid = source_present and all(
            source is not None
            and source.document_lifecycle_state is DocumentLifecycleState.ACTIVE
            and source.document_current_version_id == source.document_version_id
            for source in sources
        )
        temporal_valid = source_present and all(
            source is not None and self._is_temporally_eligible(source) for source in sources
        )
        exact_span_valid = len(validated_references) == expected_reference_count
        support_input = None
        if self._support_context_builder is not None and all(
            (
                workspace_valid,
                candidate_valid,
                active_version_valid,
                temporal_valid,
                exact_span_valid,
            )
        ):
            try:
                support_input = self._support_context_builder(
                    context=context,
                    retrieval_run_id=retrieval_run_id,
                    statement=statement_text,
                    references=validated_references,
                    sources={
                        source.retrieval_candidate_id: source
                        for source in sources
                        if source is not None
                    },
                )
            except ValidationError:
                support_input = None
        rules = (
            (
                ValidationRule.WORKSPACE_SCOPE,
                workspace_valid,
                "Evidence source is unavailable in the active workspace.",
            ),
            (
                ValidationRule.RETRIEVAL_CANDIDATE,
                candidate_valid,
                "Evidence is not an eligible candidate from this retrieval run.",
            ),
            (
                ValidationRule.ACTIVE_DOCUMENT_VERSION,
                active_version_valid,
                "Evidence does not resolve to the active document version.",
            ),
            (
                ValidationRule.TEMPORAL_ELIGIBILITY,
                temporal_valid,
                "Evidence is outside the research request's temporal scope.",
            ),
            (
                ValidationRule.EXACT_SOURCE_SPAN,
                exact_span_valid,
                "Proposed evidence does not match the canonical source span.",
            ),
        )

        return rules, support_input

    @staticmethod
    def _is_retrieval_candidate_eligible(
        source: CanonicalEvidenceSource,
        retrieval_run_id: UUID,
    ) -> bool:
        """Accept only canonical candidates eligible for their recorded retrieval mode."""

        if source.source_locator_kind is SourceLocatorKind.PDF_IMAGE_REGION:
            return _is_image_row_eligible(source, retrieval_run_id)
        if (
            (
                source.source_locator_kind not in RESEARCH_LOCATORS
                and not (
                    source.source_locator_kind is SourceLocatorKind.HTML_BLOCK
                    and source.html_binding is not None
                    and source.retrieval_mode is RetrievalMode.DUAL_LANE
                )
            )
            or source.retrieval_run_id != retrieval_run_id
            or not source.chunk_set_is_active
            or source.chunk_set_lexical_config_version != source.retrieval_lexical_config_version
            or source.processing_lexical_config_version != source.retrieval_lexical_config_version
        ):
            return False

        if source.retrieval_mode is RetrievalMode.LEXICAL:
            return (
                source.origin is RetrievalOrigin.LEXICAL
                and source.processing_state is ProcessingState.LEXICAL_READY
            )

        if source.retrieval_mode is RetrievalMode.DUAL_LANE:
            eligible_origin = eligible_dual_lane_origin(
                source.origin, source.retrieval_selector_config_version, source.source_locator_kind
            )
            return (
                eligible_origin
                and source.selection_rank is not None
                and source.processing_state is ProcessingState.SEARCHABLE
                and source.retrieval_embedding_config_version is not None
                and source.retrieval_dense_index_config_version is not None
                and source.processing_embedding_config_version
                == source.retrieval_embedding_config_version
                and source.processing_dense_index_config_version
                == source.retrieval_dense_index_config_version
            )

        return False

    @staticmethod
    def _validate_exact_reference(
        reference: UnvalidatedEvidenceReference,
        source: CanonicalEvidenceSource | None,
    ) -> ValidatedEvidenceReference | None:
        """Derive an exact immutable block range only from matching canonical text."""

        if source is None:
            return None
        if (
            source.source_locator_kind is SourceLocatorKind.HTML_BLOCK
            or source.html_binding is not None
        ):
            if source.html_binding is None:
                return None
            try:
                return source.html_binding.replay(reference)
            except CitableUnitError:
                return None
        if source.chunk_text != source.structure_block_text:
            return None
        if reference.end_character > len(source.chunk_text):
            return None
        if (
            source.chunk_text[reference.start_character : reference.end_character]
            != reference.exact_text
        ):
            return None

        source_start_character = None
        source_end_character = None
        if source.source_locator_kind is SourceLocatorKind.TEXT_PASSAGE:
            source_start_character = (
                source.structure_block_start_character + reference.start_character
            )
            source_end_character = source.structure_block_start_character + reference.end_character
            if source_end_character > source.structure_block_end_character:
                return None

        return ValidatedEvidenceReference(
            retrieval_candidate_id=source.retrieval_candidate_id,
            document_id=source.document_id,
            document_version_id=source.document_version_id,
            structure_block_id=source.structure_block_id,
            source_locator_kind=source.source_locator_kind,
            page_number=source.page_number,
            source_start_character=source_start_character,
            source_end_character=source_end_character,
            start_character=reference.start_character,
            end_character=reference.end_character,
            exact_text=reference.exact_text,
            text_sha256=sha256(reference.exact_text.encode("utf-8")).hexdigest(),
        )

    @staticmethod
    def _is_temporally_eligible(source: CanonicalEvidenceSource) -> bool:
        """Reapply the persisted document and timestamp filters to canonical state."""

        filters = source.retrieval_filters
        if filters.document_ids and source.document_id not in filters.document_ids:
            return False
        if not filters.matches_publication(source.version_published_at):
            return False
        if filters.available_at_cutoff is not None and (
            source.version_available_at is None
            or source.version_available_at > filters.available_at_cutoff
        ):
            return False
        return not (
            filters.captured_at_cutoff is not None
            and source.version_captured_at > filters.captured_at_cutoff
        )
