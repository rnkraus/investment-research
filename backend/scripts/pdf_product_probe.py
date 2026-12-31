"""A.9.7 and A.9.8 application replay inside the local API. Stdout is a private pipe."""

import json
import os
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from copy import copy
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from time import perf_counter
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from investment_research.bootstrap import ApiContainer, build_api_container
from investment_research.infrastructure.database.unit_of_work import (
    SqlAlchemyAnswerValidationRepositories,
    SqlAlchemyCitableSourceRepositories,
)
from investment_research.infrastructure.evidence.postgresql import (
    PostgresCanonicalEvidenceSourceReader,
)
from investment_research.infrastructure.generation.openai_citable_units import (
    OpenAICitableUnitAnswerGenerator,
)
from investment_research.infrastructure.openai_models import RESEARCH_MODEL_PRICES
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.evidence.persistence import SqlAlchemyEvidenceRepository
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import (
    ProviderCostPolicy,
    ProviderOperationAttempt,
    ProviderOperationCompletion,
    utc_month_window,
)
from investment_research.modules.operations.domain import ProviderOperationKind
from investment_research.modules.operations.persistence import SqlAlchemyProviderOperationRepository
from investment_research.modules.processing.application import M1_PROCESSING_PROFILE
from investment_research.modules.research.answer_validation import GenerateValidatedAnswerService
from investment_research.modules.research.citable_generation import CitableGenerationInputBuilder
from investment_research.modules.research.citable_unit_contracts import CitableAnswerGenerationInput
from investment_research.modules.research.contracts import (
    CanonicalCandidateSource,
    ResearchModel,
    ResearchRetrievalInput,
    ResearchRetrievalResult,
)
from investment_research.modules.research.domain import ResearchRequest
from investment_research.modules.research.persistence import (
    ResearchRequestRow,
    SqlAlchemyResearchRepository,
)
from investment_research.modules.search.domain import (
    RetrievalCandidate,
    RetrievalFilters,
    RetrievalMode,
    RetrievalOrigin,
    RetrievalRun,
)
from investment_research.modules.search.limits import MAX_CONTEXT_CHUNKS
from investment_research.modules.search.persistence import SqlAlchemyRetrievalRepository
from investment_research.settings import load_api_settings

VERSION = "pdf-pointwise-product-a97-v1"
SCORE_ONE_VERSION = "pdf-pointwise-product-a98-min1-v1"
MODEL = ResearchModel.LUNA_6
LIMIT = 1_000_000
KEYS = [
    "1A57",
    "2A10",
    "2A29",
    "2A50",
    "2A70",
    "2A34",
    "1A38",
    "1A97",
    "2A54",
    "1A22",
    "1A24",
    "2A07",
]
QUESTIONS = "02a549b3a46642167ba9ae77b727c33c102dff6a06c7dde4d9c0361879aa1ac6"
STAGES = {
    "profile",
    "duplicate",
    "budget",
    "snapshot",
    "catalog",
    "answer",
    "support",
    "validation",
    "recording",
}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Hit(Strict):
    document: UUID
    version: UUID
    run: UUID
    blocks: list[UUID] = Field(min_length=1, max_length=64)
    page: int | None = Field(ge=1)
    digest: str = Field(pattern="^[0-9a-f]{64}$")
    separators: str = Field(pattern=r"^[ \n\t]*$", max_length=63)
    grade: int = Field(ge=0, le=3)


class Case(Strict):
    key: str
    layout: Literal["baseline", "preview"]
    question: str = Field(repr=False)
    hits: list[Hit] = Field(min_length=1, max_length=8)


class Trial(Strict):
    workspace: UUID
    minimum_score: Literal[0, 1] = 0
    cases: list[Case] = Field(min_length=24, max_length=24, repr=False)

    @property
    def version(self) -> str:
        return SCORE_ONE_VERSION if self.minimum_score == 1 else VERSION

    def verify(self, ctx: WorkspaceContext) -> None:
        if any(hit.grade < self.minimum_score for case in self.cases for hit in case.hits):
            raise ValueError("below minimum score")
        pairs = [
            (key, layout)
            for i, key in enumerate(KEYS)
            for layout in (("baseline", "preview") if i % 2 == 0 else ("preview", "baseline"))
        ]
        if ctx.workspace_id != self.workspace or [(c.key, c.layout) for c in self.cases] != pairs:
            raise ValueError("scope or pairs")
        for layout in ("baseline", "preview"):
            questions = [c.question for c in self.cases if c.layout == layout]
            if sha256(json.dumps(questions).encode()).hexdigest() != QUESTIONS:
                raise ValueError("questions")


class Budget:
    """Additional cap on the ordinary application ledger, including outstanding reservations."""

    def __init__(self, owner: UUID) -> None:
        self.limit = LIMIT
        self.owner = owner
        self.calls = self.cost = self.pending = 0
        self.next: ProviderOperationKind | None = ProviderOperationKind.ANSWER_GENERATION

    def admit(self, attempt: ProviderOperationAttempt) -> None:
        rates = RESEARCH_MODEL_PRICES[MODEL]
        policy = ProviderCostPolicy(
            rates.input_micro_usd_per_million_tokens, rates.output_micro_usd_per_million_tokens
        )
        amount = policy.cost_for(attempt.maximum_usage)
        if (
            self.pending
            or self.calls >= 48
            or self.cost + amount > self.limit
            or amount <= 0
            or attempt.provider != "openai"
            or attempt.model != MODEL
            or attempt.cost_policy != policy
            or attempt.research_request_id != self.owner
            or attempt.correlation_id != self.owner
            or attempt.operation != self.next
            or self.next
            not in (
                ProviderOperationKind.ANSWER_GENERATION,
                ProviderOperationKind.STATEMENT_SUPPORT,
            )
        ):
            raise ValueError("invalid operation")
        self.pending = amount
        self.calls += 1

    def finish(
        self, attempt: ProviderOperationAttempt, completion: ProviderOperationCompletion
    ) -> None:
        if (
            not 0 <= completion.actual_cost_micro_usd <= self.pending
            or self.next != attempt.operation
        ):
            raise ValueError("usage mismatch")
        self.cost += completion.actual_cost_micro_usd
        self.pending = 0
        self.next = (
            ProviderOperationKind.STATEMENT_SUPPORT
            if attempt.operation == ProviderOperationKind.ANSWER_GENERATION
            else None
        )


def sources(app: ApiContainer, ctx: WorkspaceContext, case: Case) -> list[CanonicalCandidateSource]:
    return sources_for_hits(app, ctx, case.hits)


def sources_for_hits(
    app: ApiContainer, ctx: WorkspaceContext, hits: list[Hit]
) -> list[CanonicalCandidateSource]:
    ids = [b for hit in hits for b in hit.blocks]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate block")
    with app.database_engine.connect() as conn:
        rows = conn.execute(
            text("""
            SELECT b.id,b.document_version_id,b.processing_run_id
                ,b.text,c.id,d.id,b.page_number,b.ordinal
            FROM structure_blocks b
            JOIN processing_runs r ON r.workspace_id=b.workspace_id AND r.id=b.processing_run_id
                AND r.document_version_id=b.document_version_id AND r.state='SEARCHABLE'
            JOIN chunk_sets s ON s.workspace_id=r.workspace_id AND s.processing_run_id=r.id
                AND s.document_version_id=r.document_version_id AND s.is_active
                AND s.chunker_version=r.chunker_version
                AND s.chunking_config_version=r.chunking_config_version
                AND s.lexical_config_version=r.lexical_config_version
            JOIN chunks c ON c.workspace_id=b.workspace_id AND c.chunk_set_id=s.id
                AND c.document_version_id=b.document_version_id AND c.processing_run_id=r.id
                AND c.structure_block_id=b.id AND c.text=b.text AND c.ordinal=b.ordinal
            JOIN document_versions v ON v.workspace_id=b.workspace_id AND v.id=b.document_version_id
            JOIN documents d ON d.workspace_id=v.workspace_id AND d.id=v.document_id
                AND d.current_version_id=v.id AND d.lifecycle_state='ACTIVE'
            JOIN original_artifacts a ON a.workspace_id=v.workspace_id
                AND a.document_version_id=v.id
                AND a.checksum_sha256=v.content_sha256
                AND a.media_type IN ('application/pdf','text/plain')
            WHERE b.workspace_id=:scope AND b.id=ANY(:ids)
                AND r.chunker_version='m1-source-block-v1'
        """),
            dict(scope=ctx.workspace_id, ids=ids),
        ).all()
    if len(rows) != len(ids):
        raise ValueError("missing sources")
    by_id = {row[0]: row for row in rows}
    selected = []
    for hit in hits:
        pieces = []
        for i, b in enumerate(hit.blocks):
            _, version, run, body, chunk, doc, page, ordinal = by_id[b]
            if (doc, version, run, page) != (
                hit.document,
                hit.version,
                hit.run,
                hit.page,
            ) or ordinal != by_id[hit.blocks[0]][7] + i:
                raise ValueError("block mismatch")
            pieces.append(body)
            selected.append(
                CanonicalCandidateSource(
                    retrieval_candidate_id=uuid4(),
                    chunk_id=chunk,
                    document_id=doc,
                    document_version_id=version,
                    structure_block_id=b,
                    text=body,
                    page_number=page,
                    source_locator_kind=SourceLocatorKind.PDF_PAGE
                    if page
                    else SourceLocatorKind.TEXT_PASSAGE,
                )
            )
        packed = "".join(
            sep + body for sep, body in zip(["", *hit.separators], pieces, strict=True)
        )
        if sha256(packed.encode()).hexdigest() != hit.digest:
            raise ValueError("text drift")
    return selected


def retrieval(
    ctx: WorkspaceContext,
    owner: UUID,
    case: Case,
    selected: list[CanonicalCandidateSource],
    *,
    version: str,
) -> ResearchRetrievalResult:
    now = datetime.now(UTC)
    request = ResearchRequest(
        id=owner,
        workspace_id=ctx.workspace_id,
        incognito=True,
        question=case.question,
        temporal_mode=ResearchRetrievalInput(question=case.question).temporal_mode,
        created_at=now,
    )
    profile = M1_PROCESSING_PROFILE
    run = RetrievalRun(
        id=uuid4(),
        workspace_id=ctx.workspace_id,
        research_request_id=owner,
        query_text=case.question,
        normalized_query=" ".join(case.question.split()),
        filters=RetrievalFilters(),
        mode=RetrievalMode.DUAL_LANE,
        lexical_config_version=profile.lexical_config_version,
        embedding_config_version=profile.embedding_config_version,
        dense_index_config_version=profile.dense_index_config_version,
        selector_config_version=version,
        lexical_candidate_limit=20,
        dense_candidate_limit=MAX_CONTEXT_CHUNKS,
        context_chunk_limit=MAX_CONTEXT_CHUNKS,
        context_character_limit=24000,
        started_at=now,
        completed_at=now,
    )
    # Temporary replay ranks describe the original blocks of the selected chunks.
    items = tuple(selected[:MAX_CONTEXT_CHUNKS])
    candidates = tuple(
        RetrievalCandidate(
            id=s.retrieval_candidate_id,
            workspace_id=ctx.workspace_id,
            retrieval_run_id=run.id,
            chunk_id=s.chunk_id,
            origin=RetrievalOrigin.DENSE,
            rank=i,
            selection_rank=i,
            raw_score=0.0,
            created_at=now,
        )
        for i, s in enumerate(items, 1)
    )
    return ResearchRetrievalResult(
        request=request, retrieval_run=run, candidates=candidates, sources=items
    )


class Replay:
    def __init__(self, app: ApiContainer, trial: Trial) -> None:
        self.app = app
        self.trial = trial
        self.ctx = app.identity_context_provider.resolve()
        self.owner = uuid5(NAMESPACE_URL, f"{trial.version}/{self.ctx.workspace_id}")
        self.budget = Budget(self.owner)
        self.stage = "profile"
        self.live = False
        self.current: ResearchRetrievalResult

    @contextmanager
    def temporary(self) -> Iterator[Session]:
        # Each read gets fresh canonical rows. A provider call never holds this session.
        with self.app.session_factory() as db:
            try:
                if not self.live:
                    SqlAlchemyResearchRepository(db).add_request(
                        self.ctx, self.current.request.for_storage()
                    )
                    db.flush()
                SqlAlchemyRetrievalRepository(db).add_result(
                    self.ctx, self.current.retrieval_run, self.current.candidates
                )
                db.flush()
                yield db
            finally:
                db.rollback()

    def reader(self, db: Session, *, validation: bool) -> PostgresCanonicalEvidenceSourceReader:
        return PostgresCanonicalEvidenceSourceReader(
            db,
            include_transcript_context=True,
            include_pdf_table_units=True,
            include_document_attribution=validation,
        )

    @contextmanager
    def catalog(self) -> Iterator[SqlAlchemyCitableSourceRepositories]:
        with self.temporary() as db:
            yield SqlAlchemyCitableSourceRepositories(self.reader(db, validation=False))

    @contextmanager
    def validation(self) -> Iterator[SqlAlchemyAnswerValidationRepositories]:
        with self.temporary() as db:
            yield SqlAlchemyAnswerValidationRepositories(
                SqlAlchemyResearchRepository(db),
                SqlAlchemyEvidenceRepository(db),
                self.reader(db, validation=True),
                db,
            )

    def service(self) -> GenerateValidatedAnswerService:
        app = self.app
        services = app.answer_research_request_service.model_services
        if (
            not services
            or app.settings.environment != "development"
            or app.settings.runtime_location != "container"
            or app.settings.research_profile != "m1-5-citable-units"
            or app.settings.local_model_failure_output
        ):
            raise ValueError("profile")
        service = copy(services[MODEL, MODEL])
        builder = service._generation_input_builder
        executor = service._provider_operation_executor
        gen = app.luna_answer_generator_provider
        support = app.luna_statement_support_provider
        if (
            not isinstance(builder, CitableGenerationInputBuilder)
            or not executor
            or not service._batch_contextual_support
            or not isinstance(gen, OpenAICitableUnitAnswerGenerator)
            or not support
            or service._answer_generator is not gen
            or service._support_evaluator is not support
            or gen.model != MODEL
            or support.model != MODEL
            or gen.client.max_retries
            or support.client.max_retries
            or executor.admit_attempt
            or executor.observe_completion
        ):
            raise ValueError("unavailable")
        service._generation_input_builder = replace(builder, unit_of_work_factory=self.catalog)
        service._unit_of_work_factory = self.validation
        service._provider_operation_executor = replace(
            executor, admit_attempt=self.budget.admit, observe_completion=self.budget.finish
        )
        return service

    def ledger(self, start: bool) -> None:
        self.stage = "budget"
        now = datetime.now(UTC)
        a, b = utc_month_window(now)
        with self.app.session_factory.begin() as db:
            costs = SqlAlchemyProviderOperationRepository(db).summarize_cost(
                self.ctx, started_at_from=a, started_at_before=b
            )
            if costs.accounted_cost_micro_usd + LIMIT > (
                self.app.settings.provider_monthly_budget_micro_usd or 0
            ):
                raise ValueError("monthly budget")
            self.stage = "duplicate"
            if db.scalar(
                select(ResearchRequestRow.id).where(
                    ResearchRequestRow.workspace_id == self.ctx.workspace_id,
                    ResearchRequestRow.id == self.owner,
                )
            ):
                raise ValueError("already attempted")
            if start:
                step = self.trial.version
                label = f"{step} Luna product validation (technical accounting only)"
                SqlAlchemyResearchRepository(db).add_request(
                    self.ctx,
                    ResearchRequest(
                        workspace_id=self.ctx.workspace_id,
                        id=self.owner,
                        created_at=now,
                        question=label,
                        temporal_mode=ResearchRetrievalInput(question=label).temporal_mode,
                    ),
                )
        self.live = start

    def select_sources(self, case: Case) -> list[CanonicalCandidateSource]:
        return sources(self.app, self.ctx, case)

    def prepare(
        self, svc: GenerateValidatedAnswerService, case: Case
    ) -> tuple[CitableAnswerGenerationInput, str, int]:
        self.stage = "snapshot"
        selected = self.select_sources(case)
        self.current = retrieval(self.ctx, self.owner, case, selected, version=self.trial.version)
        self.stage = "catalog"
        data = svc.prepare_generation_input(self.ctx, self.current)
        gen = svc._answer_generator
        if not isinstance(data, CitableAnswerGenerationInput) or not isinstance(
            gen, OpenAICitableUnitAnswerGenerator
        ):
            raise ValueError("catalog")
        payload = gen._serialize_input(data)
        return data, payload, len(selected)

    def member_ranges(self, data: CitableAnswerGenerationInput) -> dict[str, object]:
        """Legacy replays have one block per source and no packed offsets."""
        return {}

    def evaluate(
        self, svc: GenerateValidatedAnswerService, case: Case, expected: str
    ) -> dict[str, object]:
        data, payload, total = self.prepare(svc, case)
        if sha256(payload.encode()).hexdigest() != expected:
            raise ValueError("changed context")
        self.stage = "answer"
        before = self.budget.cost
        self.budget.next = ProviderOperationKind.ANSWER_GENERATION
        start = perf_counter()
        requested = svc._requested_answer(self.ctx, self.owner)
        generated = svc._generate_or_report_insufficient(self.ctx, data)
        self.stage = "support"
        prior = svc._pre_validate(self.ctx, self.current, data, generated)
        self.stage = "validation"
        final, decision = svc._persist_validated_answer(
            self.ctx, self.current, requested, data, generated, prior
        )
        if self.budget.pending:
            raise ValueError("unaccounted usage")
        reason = prior.support_evaluator.batch_judgments
        return dict(
            key=case.key,
            layout=case.layout,
            blocks=total,
            used=len(data.sources),
            elapsed_ms=round((perf_counter() - start) * 1000),
            cost_micro_usd=self.budget.cost - before,
            context=json.loads(payload),
            locators=[
                dict(
                    candidate=str(s.retrieval_candidate_id),
                    block=str(s.structure_block_id),
                    page=s.page_number,
                    version=str(s.document_version_id),
                )
                for s in data.sources
            ],
            members=self.member_ranges(data),
            proposal=generated.model_dump(mode="json"),
            support={
                str(k): dict(supported=v.decision.supported, reason=v.diagnostic_reason)
                for k, v in reason.items()
            },
            failures=[f.model_dump(mode="json") for f in prior.decision.findings if not f.passed],
            final_failures=[f.model_dump(mode="json") for f in decision.findings if not f.passed],
            state=final.answer.state,
            coverage=final.answer.coverage_status,
            fulfillment=(
                prior.support_evaluator.fulfillment.model_dump()
                if prior.support_evaluator.fulfillment is not None
                else None
            ),
            accepted=[s.text for s in final.statements],
        )

    def run(self, live: bool) -> None:
        self.trial.verify(self.ctx)
        svc = self.service()
        self.ledger(False)
        checks = []
        counts = []
        for case in self.trial.cases:
            data, payload, n = self.prepare(svc, case)
            checks.append(sha256(payload.encode()).hexdigest())
            counts.append((n, len(data.sources)))
        emit(
            dict(
                status="ready",
                version=self.trial.version,
                minimum_score=self.trial.minimum_score,
                selected_chunks=sum(len(case.hits) for case in self.trial.cases),
                contexts=len(checks),
                limit=LIMIT,
                selected_blocks=sum(a for a, _ in counts),
                used_blocks=sum(b for _, b in counts),
                reduced=sum(a != b for a, b in counts),
                empty=sum(b == 0 for _, b in counts),
                reductions=[
                    dict(
                        key=case.key,
                        layout=case.layout,
                        selected=a,
                        admitted=min(a, MAX_CONTEXT_CHUNKS),
                        used=b,
                    )
                    for case, (a, b) in zip(self.trial.cases, counts, strict=True)
                    if a != b
                ],
                generation=svc._generation_profile.model_dump(mode="json"),
                validation=svc._validation_profile.model_dump(mode="json"),
            )
        )
        if live:
            self.ledger(True)
            for case, digest in zip(self.trial.cases, checks, strict=True):
                result = self.evaluate(svc, case, digest)
                self.stage = "recording"
                emit(dict(status="case", result=result))
        emit(
            dict(
                status="complete",
                live=live,
                calls=self.budget.calls,
                booked_micro_usd=self.budget.cost,
            )
        )


def emit(row: dict[str, object]) -> None:
    print(json.dumps(row, ensure_ascii=True), flush=True)


def main() -> None:
    if (
        os.environ.get("CI")
        or sys.stdin.isatty()
        or sys.stdout.isatty()
        or sys.argv[1:] not in (["check"], ["live"])
    ):
        raise SystemExit(2)
    trial = Trial.model_validate_json(sys.stdin.buffer.read(2_000_000))
    with closing(build_api_container(load_api_settings(env_file=None))) as app:
        probe = Replay(app, trial)
        try:
            probe.run(sys.argv[1] == "live")
        except Exception as error:
            emit(
                dict(
                    status="failed",
                    stage=probe.stage,
                    category=type(error).__name__,
                    calls=probe.budget.calls,
                )
            )
            raise SystemExit(1) from None


if __name__ == "__main__":
    main()
