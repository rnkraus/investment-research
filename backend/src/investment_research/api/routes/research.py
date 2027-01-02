"""HTTP endpoint for research answers, prompt exports, and sources-only results."""

import asyncio
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, status
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse

from investment_research.api.contracts import (
    RESEARCH_QUESTION_LIMIT,
    AnswerCitationEvent,
    AnswerCompletedEvent,
    AnswerInsufficientEvent,
    AnswerStatementEvent,
    ContextPassage,
    ErrorCode,
    ErrorDetail,
    ErrorResponse,
    QuestionSpellingInput,
    QuestionSpellingSuggestion,
    ResearchContextEvent,
    ResearchFailedEvent,
    ResearchModelOptions,
    ResearchProgressEvent,
    ResearchPromptExportEvent,
    ResearchRejectionDiagnostic,
    ResearchRequestInput,
    ResearchSourcesEvent,
    ResearchStreamEvent,
    ResearchTurnEvent,
    RetrievalUsage,
    RetrievalUsageStatus,
)
from investment_research.api.contracts import CoverageStatus as ApiCoverageStatus
from investment_research.api.contracts import (
    EvidenceRelationship as ApiEvidenceRelationship,
)
from investment_research.api.dependencies import (
    AnswerResearchRequestServiceDependency,
    CompanyServiceDependency,
    ContainerDependency,
    ManageConversationsServiceDependency,
    ResolveConversationServiceDependency,
    WorkspaceContextDependency,
)
from investment_research.api.errors import ApiError
from investment_research.api.research_diagnostics import (
    build_rejection_diagnostic,
    evidence_rejection_message,
)
from investment_research.api.routes.conversations import conversation_api_error, require_incognito
from investment_research.infrastructure.logging import current_request_id
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.evidence.application import ResolveEvidenceSpanService
from investment_research.modules.evidence.contracts import EvidenceValidationDecision
from investment_research.modules.evidence.domain import ValidationRule
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import ReadResearchUsageService
from investment_research.modules.operations.domain import ResearchUsageSummary
from investment_research.modules.research.application import ResearchProviderUnavailableError
from investment_research.modules.research.citable_unit_contracts import CitableUnitLimitError
from investment_research.modules.research.contracts import (
    SELECTABLE_RESEARCH_MODELS,
    AnswerGenerationInput,
    AnswerGenerationSource,
    QueryDecompositionMode,
    ResearchOutputMode,
    ResearchProgressStage,
    ResearchRetrievalInput,
    UnvalidatedGeneratedAnswer,
    ValidatedAnswerResult,
)
from investment_research.modules.research.conversation_service import (
    ConversationSubmission,
    ManageConversationsService,
)
from investment_research.modules.research.conversations import (
    ConversationBusyError,
    ConversationError,
    ConversationTurn,
    ConversationTurnAdmission,
    ConversationTurnState,
)
from investment_research.modules.research.domain import AnswerState
from investment_research.modules.research.errors import ResearchSourceIneligibleError
from investment_research.modules.research.spelling import suggest_question_spelling

router = APIRouter(prefix="/api/v1/research-requests", tags=["research"])
logger = logging.getLogger(__name__)


@router.post(
    "/spelling-suggestion",
    response_model=QuestionSpellingSuggestion,
    responses={422: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
)
def suggest_spelling(
    request: QuestionSpellingInput,
    context: WorkspaceContextDependency,
    companies: CompanyServiceDependency,
) -> QuestionSpellingSuggestion:
    """Offer a local preview without creating a research request."""

    try:
        edits = suggest_question_spelling(request.question, context=context, companies=companies)
    except SQLAlchemyError:
        raise ApiError(
            status_code=503,
            code=ErrorCode.INTERNAL_ERROR,
            message="spelling suggestion is unavailable",
        ) from None

    corrected_length = len(request.question) + sum(
        len(edit.replacement) - (edit.end - edit.start) for edit in edits
    )
    return QuestionSpellingSuggestion(
        edits=edits if corrected_length <= RESEARCH_QUESTION_LIMIT else ()
    )


@router.get("/models", response_model=ResearchModelOptions)
def get_research_models(
    context: WorkspaceContextDependency,
    service: AnswerResearchRequestServiceDependency,
) -> ResearchModelOptions:
    """Advertise only model choices backed by the active provider runtime."""

    model_services = service.model_services
    available_models = SELECTABLE_RESEARCH_MODELS if model_services is not None else ()
    usage = service.retrieval_service.luna_usage(context)
    return ResearchModelOptions(
        luna_monthly_used=usage[0] if usage else None,
        luna_monthly_limit=usage[1] if usage else None,
        provider_enabled=model_services is not None,
        generation_models=available_models,
        support_models=available_models,
        query_decomposition_enabled=service.retrieval_service.query_decomposition_enabled,
        automatic_query_decomposition_enabled=service.retrieval_service.query_decomposition_enabled,
        luna_reranking_enabled=service.retrieval_service.luna_reranking_enabled,
    )


def build_research_stream_events(
    result: ValidatedAnswerResult,
    *,
    citation_ids: Mapping[UUID, UUID] | None = None,
    diagnostic: ResearchRejectionDiagnostic | None = None,
    provider_usage: ResearchUsageSummary | None = None,
) -> tuple[ResearchStreamEvent, ...]:
    """Map one validated terminal aggregate to safe public stream events."""

    request_id = result.answer.research_request_id
    if result.answer.state is AnswerState.INSUFFICIENT:
        if result.answer.rendered_text is None:
            raise RuntimeError("insufficient answer is missing its safe message")
        return (
            AnswerInsufficientEvent(
                research_request_id=request_id,
                message=result.answer.rendered_text,
                provider_usage=provider_usage,
            ),
        )

    if result.answer.state is AnswerState.REJECTED:
        return (
            ResearchFailedEvent(
                research_request_id=request_id,
                error=ErrorDetail(
                    code=ErrorCode.EVIDENCE_VALIDATION_FAILED,
                    message=evidence_rejection_message(result.validations),
                ),
                retriable=False,
                diagnostic=diagnostic,
            ),
        )

    if result.answer.state is not AnswerState.STREAMED:
        raise RuntimeError("validated answer result has no public terminal mapping")
    if result.answer.coverage_status is None:
        raise RuntimeError("streamed answer is missing coverage")

    events: list[ResearchStreamEvent] = []
    html_spans = {
        span.id
        for span in result.evidence_spans
        if span.source_locator_kind == SourceLocatorKind.HTML_BLOCK
    }
    relationships_by_statement = {
        statement.id: sorted(
            (
                relationship
                for relationship in result.statement_evidence
                if relationship.answer_statement_id == statement.id
            ),
            key=lambda relationship: relationship.display_order,
        )
        for statement in result.statements
    }
    for statement in sorted(result.statements, key=lambda item: item.ordinal):
        events.append(
            AnswerStatementEvent(
                research_request_id=request_id,
                statement_id=statement.id,
                order=statement.ordinal,
                text=statement.text,
            )
        )
        events.extend(
            AnswerCitationEvent(
                research_request_id=request_id,
                statement_id=statement.id,
                sec_source=(
                    ("incognito" if citation_ids is not None else result.answer.id)
                    if relationship.evidence_span_id in html_spans
                    else None
                ),
                evidence_span_id=(
                    citation_ids[relationship.evidence_span_id]
                    if citation_ids is not None
                    else relationship.evidence_span_id
                ),
                relationship=ApiEvidenceRelationship(relationship.relationship.value),
                display_order=relationship.display_order,
                retrieval_rank=result.citation_context_ranks.get(relationship.id),
            )
            for relationship in relationships_by_statement[statement.id]
        )

    events.append(
        AnswerCompletedEvent(
            research_request_id=request_id,
            coverage=ApiCoverageStatus(result.answer.coverage_status.value),
            diagnostic=diagnostic if result.answer.coverage_status.value == "PARTIAL" else None,
            provider_usage=provider_usage,
        )
    )
    return tuple(events)


def encode_server_sent_event(event: ResearchStreamEvent) -> bytes:
    """Serialize one typed event into a UTF-8 server-sent-event frame."""

    exclude = (
        {"diagnostic"}
        if isinstance(event, ResearchFailedEvent) and event.diagnostic is None
        else None
    )
    return f"event: {event.event}\ndata: {event.model_dump_json(exclude=exclude)}\n\n".encode()


class _ResearchEventChannel:
    """Queue events from the worker thread and remember the request they belong to."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self.queue: asyncio.Queue[ResearchStreamEvent | None] = asyncio.Queue()
        self.research_request_id: UUID | None = None

    def publish(self, event: ResearchStreamEvent) -> None:
        """Hand one event to the event loop from any thread."""

        if event.research_request_id is not None:
            self.research_request_id = event.research_request_id
        # The client may disconnect while a bounded provider call is still running.
        with suppress(RuntimeError):
            self._loop.call_soon_threadsafe(self.queue.put_nowait, event)

    def progress(self, request_id: UUID, stage: ResearchProgressStage) -> None:
        """Publish one real progress stage."""

        self.publish(ResearchProgressEvent(research_request_id=request_id, stage=stage))


@dataclass(frozen=True, slots=True)
class _ConversationTurnRun:
    """One admitted chat turn whose research runs and finishes in the worker thread."""

    service: ManageConversationsService
    context: WorkspaceContext
    admission: ConversationTurnAdmission

    def recorded_event(self, research_request_id: UUID) -> ResearchTurnEvent:
        """Announce identifiers once the request and turn are committed."""

        return ResearchTurnEvent(
            research_request_id=research_request_id,
            conversation_id=self.admission.conversation_id,
            turn_id=self.admission.turn_id,
            ordinal=self.admission.ordinal,
            state=ConversationTurnState.PENDING,
            replayed=False,
        )


def _replayed_turn_event(turn: ConversationTurn) -> ResearchTurnEvent:
    """Point a retried submission at its stored turn without running research again."""

    return ResearchTurnEvent(
        research_request_id=turn.research_request_id,
        conversation_id=turn.conversation_id,
        turn_id=turn.id,
        ordinal=turn.ordinal,
        state=turn.state,
        replayed=True,
    )


async def _run_research[T](
    operation: Callable[..., T],
    channel: _ResearchEventChannel,
    turn: _ConversationTurnRun | None,
    **kwargs: object,
) -> T | ConversationTurn:
    """Run one research operation; a chat turn also records its outcome in the same thread.

    The worker thread keeps running after a client disconnect, so finishing the turn there
    survives the cancelled stream.
    """

    if turn is None:
        return await run_in_threadpool(operation, **kwargs)

    def announce(research_request_id: UUID) -> None:
        channel.publish(turn.recorded_event(research_request_id))

    return await run_in_threadpool(
        turn.service.run_turn,
        turn.context,
        turn.admission,
        partial(operation, **kwargs, on_recorded=announce),
    )


def _failure_events(
    error: Exception, research_request_id: UUID | None, http_request_id: UUID | None
) -> tuple[ResearchStreamEvent, ...]:
    """Map a failure after the stream started to one safe terminal event."""

    request_id = research_request_id or uuid4()
    if isinstance(error, ConversationError):
        # Admission lost a race inside the request transaction; no turn was created.
        api_error = conversation_api_error(error)
        return (
            ResearchFailedEvent(
                research_request_id=request_id,
                error=ErrorDetail(
                    code=api_error.code,
                    message=api_error.safe_message,
                    request_id=http_request_id,
                ),
                retriable=isinstance(error, ConversationBusyError),
            ),
        )
    if isinstance(error, ResearchProviderUnavailableError):
        return (
            ResearchFailedEvent(
                research_request_id=error.research_request_id,
                error=ErrorDetail(
                    code=ErrorCode.PROVIDER_UNAVAILABLE,
                    message="research provider is unavailable",
                    request_id=http_request_id,
                ),
                retriable=error.retriable,
            ),
        )
    if isinstance(error, CitableUnitLimitError):
        details = error.details
        logger.warning(
            "research.context_limit.exceeded",
            extra={
                "exception_type": type(error).__name__,
                "request_id": http_request_id,
                "limit_kind": details.kind if details is not None else None,
                "observed_value": details.observed if details is not None else None,
                "limit_value": details.limit if details is not None else None,
            },
        )
        return (
            ResearchFailedEvent(
                research_request_id=request_id,
                error=ErrorDetail(
                    code=ErrorCode.RESEARCH_CONTEXT_LIMIT,
                    message=(
                        "Retrieved sources exceed the current research limits. "
                        "Try a more focused question or select a single document."
                    ),
                    request_id=http_request_id,
                ),
                retriable=False,
            ),
        )
    if isinstance(error, ResearchSourceIneligibleError):
        logger.warning(
            "research.source_ineligible",
            extra={"exception_type": type(error).__name__, "request_id": http_request_id},
        )
        return (
            ResearchFailedEvent(
                research_request_id=request_id,
                error=ErrorDetail(
                    code=ErrorCode.CONFLICT,
                    message="Archive sources changed during the request. Retry the request.",
                    request_id=http_request_id,
                ),
                retriable=True,
            ),
        )
    # An SSE response has already started; report a safe terminal event.
    logger.error(
        "research.stream.failed",
        extra={"exception_type": type(error).__name__, "request_id": http_request_id},
    )
    return (
        ResearchFailedEvent(
            research_request_id=request_id,
            error=ErrorDetail(
                code=ErrorCode.INTERNAL_ERROR,
                message="research request could not be completed",
                request_id=http_request_id,
            ),
            retriable=False,
        ),
    )


async def _stream_channel(
    channel: _ResearchEventChannel,
    produce: Callable[[], Awaitable[tuple[ResearchStreamEvent, ...]]],
    http_request_id: UUID | None,
) -> AsyncGenerator[bytes]:
    """Run one producer and stream its events with keep-alives and a safe terminal failure."""

    async def run() -> None:
        try:
            terminal_events = await produce()
        except Exception as error:
            terminal_events = _failure_events(error, channel.research_request_id, http_request_id)
        for event in terminal_events:
            await channel.queue.put(event)
        await channel.queue.put(None)

    async with asyncio.TaskGroup() as group:
        group.create_task(run())
        while True:
            try:
                event = await asyncio.wait_for(channel.queue.get(), timeout=10)
            except TimeoutError:
                yield b": keep-alive\n\n"
                continue
            if event is None:
                break
            yield encode_server_sent_event(event)


async def stream_research_events(
    service: AnswerResearchRequestServiceDependency,
    context: WorkspaceContextDependency,
    retrieval_input: ResearchRetrievalInput,
    http_request_id: UUID | None,
    *,
    rejection_details_enabled: bool = False,
    support_warnings_enabled: bool = False,
    citations: ResolveEvidenceSpanService | None = None,
    usage_service: ReadResearchUsageService | None = None,
    turn: _ConversationTurnRun | None = None,
) -> AsyncGenerator[bytes]:
    """Deliver real progress while bounded synchronous research runs in a worker thread."""

    channel = _ResearchEventChannel(asyncio.get_running_loop())
    selected_sources: tuple[AnswerGenerationSource, ...] = ()
    rejection_diagnostic: ResearchRejectionDiagnostic | None = None

    def publish_context(generation_input: AnswerGenerationInput) -> None:
        nonlocal selected_sources
        selected_sources = generation_input.sources
        # Send only to this request's browser; never log the selected source text.
        channel.publish(
            ResearchContextEvent(
                research_request_id=generation_input.research_request_id,
                sources=tuple(
                    ContextPassage(
                        **source.model_dump(),
                        scope=(
                            "focus"
                            if source.document_id in retrieval_input.focus_document_ids
                            else "supplementary"
                        )
                        if retrieval_input.focus_document_ids
                        else None,
                    )
                    for source in generation_input.sources
                ),
            )
        )

    def capture_rejection(
        proposal: UnvalidatedGeneratedAnswer,
        decision: EvidenceValidationDecision,
    ) -> None:
        nonlocal rejection_diagnostic
        if not rejection_details_enabled and any(
            not f.passed
            and f.rule not in {ValidationRule.STATEMENT_SUPPORT, ValidationRule.COVERAGE}
            for f in decision.findings
        ):
            return
        rejection_diagnostic = build_rejection_diagnostic(
            proposal,
            decision,
            selected_sources,
            answer_model=retrieval_input.generation_model,
            support_model=retrieval_input.support_model,
        )

    async def produce() -> tuple[ResearchStreamEvent, ...]:
        result = await _run_research(
            partial(service.answer, context, retrieval_input),
            channel,
            turn,
            progress=channel.progress,
            on_context=publish_context,
            on_rejection=capture_rejection
            if rejection_details_enabled or support_warnings_enabled
            else None,
        )
        if isinstance(result, ConversationTurn):
            return (_replayed_turn_event(result),)
        provider_usage = None
        if usage_service is not None and result.answer.state is not AnswerState.REJECTED:
            try:
                if retrieval_input.incognito:
                    # Temporary answers have no persisted completion timestamp.
                    provider_usage = await run_in_threadpool(
                        usage_service.summarize,
                        context,
                        result.answer.research_request_id,
                        temporary_end=result.answer.completed_at,
                    )
                else:
                    provider_usage = await run_in_threadpool(
                        _turn_usage, usage_service, context, result.answer.research_request_id, turn
                    )
            except SQLAlchemyError, ValidationError:
                logger.warning("research.usage_summary_unavailable")
        citation_ids = None
        if retrieval_input.incognito and result.answer.state is AnswerState.STREAMED:
            if citations is None or result.answer.workspace_id != context.workspace_id:
                raise RuntimeError("incognito citation resolution unavailable")
            citation_ids = {
                span.id: citations.issue_incognito_reference(context, span.id)
                for span in result.evidence_spans
                if span.workspace_id == context.workspace_id
            }
        return build_research_stream_events(
            result,
            citation_ids=citation_ids,
            diagnostic=rejection_diagnostic,
            provider_usage=provider_usage,
        )

    async for frame in _stream_channel(channel, produce, http_request_id):
        yield frame


def _turn_usage(
    service: ReadResearchUsageService,
    context: WorkspaceContext,
    request_id: UUID,
    turn: _ConversationTurnRun | None,
) -> ResearchUsageSummary | None:
    if turn is None:
        return service.summarize(context, request_id)
    return service.summarize(context, request_id, submission_key=turn.admission.submission_key)


async def _retrieval_usage(
    usage_service: ReadResearchUsageService | None,
    context: WorkspaceContext,
    research_request_id: UUID,
    turn: _ConversationTurnRun | None,
) -> RetrievalUsage:
    """Label retrieval costs as recorded, none recorded, or unknown; never guess zero."""

    if usage_service is None:
        return RetrievalUsage(status=RetrievalUsageStatus.UNAVAILABLE)
    try:
        summary = await run_in_threadpool(
            _turn_usage, usage_service, context, research_request_id, turn
        )
    except SQLAlchemyError, ValidationError:
        logger.warning("research.usage_summary_unavailable")
        return RetrievalUsage(status=RetrievalUsageStatus.UNAVAILABLE)
    if summary is None:
        return RetrievalUsage(status=RetrievalUsageStatus.NONE_RECORDED)
    return RetrievalUsage(status=RetrievalUsageStatus.RECORDED, summary=summary)


async def stream_research_output_events(
    service: AnswerResearchRequestServiceDependency,
    context: WorkspaceContextDependency,
    retrieval_input: ResearchRetrievalInput,
    http_request_id: UUID | None,
    *,
    mode: Literal[ResearchOutputMode.PROMPT_EXPORT, ResearchOutputMode.SOURCES_ONLY],
    usage_service: ReadResearchUsageService | None = None,
    turn: _ConversationTurnRun | None = None,
) -> AsyncGenerator[bytes]:
    """Stream progress and one terminal prompt-export or sources-only event, without answering."""

    channel = _ResearchEventChannel(asyncio.get_running_loop())
    outputs = service.output_service

    async def produce() -> tuple[ResearchStreamEvent, ...]:
        if mode is ResearchOutputMode.PROMPT_EXPORT:
            export = await _run_research(
                partial(outputs.export_prompt, context, retrieval_input),
                channel,
                turn,
                progress=channel.progress,
            )
            if isinstance(export, ConversationTurn):
                return (_replayed_turn_event(export),)
            request_id = export.context.research_request_id
            usage = await _retrieval_usage(usage_service, context, request_id, turn)
            return (
                ResearchPromptExportEvent(
                    research_request_id=request_id, export=export, retrieval_usage=usage
                ),
            )
        summary = await _run_research(
            partial(outputs.sources_only, context, retrieval_input),
            channel,
            turn,
            progress=channel.progress,
        )
        if isinstance(summary, ConversationTurn):
            return (_replayed_turn_event(summary),)
        usage = await _retrieval_usage(usage_service, context, summary.research_request_id, turn)
        return (
            ResearchSourcesEvent(
                research_request_id=summary.research_request_id,
                context=summary,
                retrieval_usage=usage,
            ),
        )

    async for frame in _stream_channel(channel, produce, http_request_id):
        yield frame


@router.post(
    "",
    response_class=StreamingResponse,
    responses={
        status.HTTP_200_OK: {
            "content": {
                "text/event-stream": {
                    "schema": {"$ref": "#/components/schemas/ResearchStreamEvent"},
                }
            },
            "description": (
                "Progress plus, by mode: selected context and validated answer events (answer), "
                "one research.prompt_export event (prompt_export), or one research.sources "
                "event (sources_only)"
            ),
        },
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_409_CONFLICT: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
        status.HTTP_500_INTERNAL_SERVER_ERROR: {"model": ErrorResponse},
    },
)
def answer_research_request(
    request: ResearchRequestInput,
    service: AnswerResearchRequestServiceDependency,
    context: WorkspaceContextDependency,
    container: ContainerDependency,
    conversations: ManageConversationsServiceDependency,
    resolver: ResolveConversationServiceDependency,
) -> StreamingResponse:
    """Stream one research request in the requested output mode.

    With ``conversation`` the request becomes a chat turn: admission is checked before the
    stream starts, and a retried submission key replays its stored turn without new research.
    """

    if request.incognito:
        require_incognito(container)
    if (
        request.effective_query_decomposition_mode is QueryDecompositionMode.ALWAYS
        and not service.retrieval_service.query_decomposition_enabled
    ):
        raise ApiError(
            status_code=422,
            code=ErrorCode.INVALID_REQUEST,
            message="query decomposition is unavailable",
        )
    if request.rerank_with_luna and not service.retrieval_service.luna_reranking_enabled:
        raise ApiError(
            status_code=422,
            code=ErrorCode.INVALID_REQUEST,
            message="Luna reranking is unavailable",
        )
    retrieval_input = ResearchRetrievalInput(
        question=request.question,
        incognito=request.incognito,
        chat_context=request.incognito_context,
        document_ids=request.context.document_ids,
        focus_document_ids=request.context.focus_document_ids or (),
        company_id=request.context.company_id,
        company_ids=request.context.company_ids,
        source_authors=request.context.source_authors,
        source_handles=request.context.source_handles,
        source_attribution=request.context.source_attribution,
        source_attribution_kind=request.context.source_attribution_kind,
        published_from=request.context.published_from,
        published_to=request.context.published_to,
        temporal_mode=request.context.temporal_mode,
        cutoff_at=request.context.cutoff_at,
        generation_model=request.generation_model,
        support_model=request.support_model,
        decompose_query=request.decompose_query,
        query_decomposition_mode=request.query_decomposition_mode,
        rerank_with_luna=request.rerank_with_luna,
        luna_strategy=request.luna_strategy,
        pointwise_min_score=request.pointwise_min_score,
        lexical_strategy=request.lexical_strategy,
    )
    turn: _ConversationTurnRun | None = None
    if request.conversation is not None:
        submission = ConversationSubmission(
            submission_key=request.conversation.submission_key,
            mode=request.mode,
            conversation_id=request.conversation.conversation_id,
            expected_ordinal=request.conversation.expected_ordinal,
            context_fields=tuple(sorted(request.context.model_fields_set)),
            reset_context=request.conversation.reset_context,
            ai_assisted=request.conversation.ai_assisted,
        )
        try:
            prepared = resolver.prepare(
                context,
                retrieval_input,
                submission,
                request.context.research_scope(),
                request.conversation.preview_token,
            )
        except ConversationError as error:
            raise conversation_api_error(error) from None
        except SQLAlchemyError:
            raise ApiError(
                status_code=500,
                code=ErrorCode.INTERNAL_ERROR,
                message="conversation could not be read",
            ) from None
        if isinstance(prepared, ConversationTurn):
            return _event_stream_response(_single_event(_replayed_turn_event(prepared)))
        retrieval_input = prepared
        assert prepared.conversation_turn is not None
        turn = _ConversationTurnRun(
            service=conversations, context=context, admission=prepared.conversation_turn
        )
    events = (
        stream_research_events(
            service,
            context,
            retrieval_input,
            current_request_id(),
            support_warnings_enabled=True,
            citations=container.resolve_evidence_span_service,
            rejection_details_enabled=not request.incognito
            and (
                container.settings.research_profile == "m1-5-citable-units"
                or container.settings.local_model_failure_output
            ),
            usage_service=container.research_usage_service,
            turn=turn,
        )
        if request.mode is ResearchOutputMode.ANSWER
        else stream_research_output_events(
            service,
            context,
            retrieval_input,
            current_request_id(),
            mode=request.mode,
            usage_service=container.research_usage_service,
            turn=turn,
        )
    )
    return _event_stream_response(events)


async def _single_event(event: ResearchStreamEvent) -> AsyncGenerator[bytes]:
    yield encode_server_sent_event(event)


def _event_stream_response(events: AsyncGenerator[bytes]) -> StreamingResponse:
    return StreamingResponse(
        events,
        media_type="text/event-stream",
        headers={
            "cache-control": "private, no-store, no-transform",
            "x-content-type-options": "nosniff",
        },
    )
