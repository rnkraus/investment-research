"""Workspace-scoped conversation listing, stored history, rename, and permanent deletion.

Only temporary follow-up resolution may request an accounted provider rewrite.
"""

from dataclasses import dataclass, fields
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from investment_research.api.contracts import ErrorCode, ErrorResponse
from investment_research.api.conversation_contracts import (
    ConversationDetail,
    ConversationListQuery,
    ConversationPage,
    ConversationPreview,
    ConversationRenameInput,
    ConversationSummary,
    InvalidConversationCursorError,
    ResolveConversationInput,
    ResolveIncognitoInput,
    decode_conversation_cursor,
    encode_conversation_cursor,
    to_conversation_detail,
    to_conversation_summary,
)
from investment_research.api.dependencies import (
    ContainerDependency,
    ManageConversationsServiceDependency,
    ReadConversationHistoryServiceDependency,
    ResolveConversationServiceDependency,
    WorkspaceContextDependency,
)
from investment_research.api.errors import ApiError
from investment_research.modules.operations.domain import ResearchUsageSummary
from investment_research.modules.research.conversations import (
    ConversationBusyError,
    ConversationError,
    ConversationNotFoundError,
    ConversationStaleHistoryError,
    ConversationSubmissionConflictError,
    ConversationTurnLimitError,
)
from investment_research.modules.research.follow_up import FollowUpResolution
from investment_research.modules.research.follow_up_service import (
    ClarificationRequiredError,
    RewriteFailure,
)


def conversation_api_error(error: ConversationError) -> ApiError:
    """Translate a conversation rule violation into its stable public error."""

    if isinstance(error, ClarificationRequiredError):
        return ApiError(
            status_code=409,
            code=ErrorCode.CLARIFICATION_REQUIRED,
            message={
                RewriteFailure.UNAVAILABLE: "AI rewriting was unavailable or already attempted. "
                "Edit the question or reset the context.",
                RewriteFailure.NO_PROPOSAL: "Luna returned no usable search question. "
                "Add more detail or reset the context.",
                RewriteFailure.REJECTED: "The rewrite failed safety or format checks. "
                "Edit the question or reset the context.",
                None: f"{error.reason.value}: clarify the question or reset the context.",
            }[error.rewrite_failure],
        )
    if isinstance(error, ConversationNotFoundError):
        return ApiError(status_code=404, code=ErrorCode.NOT_FOUND, message="conversation not found")
    if isinstance(error, ConversationStaleHistoryError):
        return ApiError(
            status_code=409,
            code=ErrorCode.CONVERSATION_STALE,
            message="conversation history changed; reload it before continuing",
        )
    if isinstance(error, ConversationBusyError):
        return ApiError(
            status_code=409,
            code=ErrorCode.CONVERSATION_BUSY,
            message="a turn of this conversation is still running",
        )
    if isinstance(error, ConversationSubmissionConflictError):
        return ApiError(
            status_code=409,
            code=ErrorCode.SUBMISSION_KEY_REUSED,
            message="submission key was already used for a different request",
        )
    if isinstance(error, ConversationTurnLimitError):
        return ApiError(
            status_code=409,
            code=ErrorCode.CONVERSATION_TURN_LIMIT,
            message="conversation reached its turn limit; start a new chat",
        )
    return ApiError(
        status_code=500, code=ErrorCode.INTERNAL_ERROR, message="conversation request failed"
    )


def require_single_query_parameters(request: Request) -> None:
    """Reject repeated scalar query fields instead of choosing an ambiguous last value."""

    if (request.method != "GET" and request.query_params) or any(
        len(request.query_params.getlist(key)) != 1 for key in request.query_params
    ):
        raise ApiError(
            status_code=422, code=ErrorCode.INVALID_REQUEST, message="conversation query is invalid"
        )


router = APIRouter(
    prefix="/api/v1/conversations",
    tags=["conversations"],
    dependencies=[Depends(require_single_query_parameters)],
)
_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorResponse} for code in (404, 422, 500)
}


@router.get(
    "",
    response_model=ConversationPage,
    responses={code: {"model": ErrorResponse} for code in (422, 500)},
)
def list_conversations(
    query: Annotated[ConversationListQuery, Query()],
    service: ManageConversationsServiceDependency,
    context: WorkspaceContextDependency,
) -> ConversationPage:
    """List one page of the workspace's chats by latest activity, metadata only."""

    try:
        after = None if query.cursor is None else decode_conversation_cursor(query.cursor)
        page = service.page(context, page_size=query.page_size, after=after)
    except InvalidConversationCursorError:
        raise ApiError(
            status_code=422,
            code=ErrorCode.INVALID_REQUEST,
            message="conversation cursor is invalid",
        ) from None
    except SQLAlchemyError:
        raise ApiError(
            status_code=500,
            code=ErrorCode.INTERNAL_ERROR,
            message="conversations could not be read",
        ) from None
    return ConversationPage(
        items=tuple(to_conversation_summary(item) for item in page.items),
        next_cursor=None
        if page.next_after is None
        else encode_conversation_cursor(*page.next_after),
    )


def require_incognito(container: ContainerDependency) -> None:
    """Fail before any paid operation when an unsafe diagnostic sink is enabled."""
    if container.settings.local_model_failure_output:
        raise ApiError(
            status_code=422,
            code=ErrorCode.INVALID_REQUEST,
            message="Incognito requires raw model diagnostics to be disabled.",
        )


@dataclass(frozen=True, slots=True)
class IncognitoResolution(FollowUpResolution):
    """Return temporary rewrite costs without persisting any conversation content."""

    rewrite_usage: ResearchUsageSummary | None = None


@router.post("/incognito/resolve", responses=_ERRORS, dependencies=[Depends(require_incognito)])
def resolve_incognito(
    payload: ResolveIncognitoInput,
    container: ContainerDependency,
    resolver: ResolveConversationServiceDependency,
    context: WorkspaceContextDependency,
    response: Response,
) -> IncognitoResolution:
    """Resolve untrusted temporary context without reading or writing conversation history."""
    response.headers["Cache-Control"] = "private, no-store"
    try:
        resolution = resolver.resolve_incognito(
            context,
            payload.question,
            payload.previous_search,
            payload.context.research_scope(),
            payload.submission_key,
            payload.ai_assisted,
            payload.history,
        )
        usage = None
        if payload.ai_assisted and container.research_usage_service is not None:
            try:
                usage = container.research_usage_service.rewrite_usage(
                    context, payload.submission_key
                )
            except SQLAlchemyError, ValidationError:
                usage = ResearchUsageSummary(
                    generation_model=None,
                    input_tokens=None,
                    output_tokens=None,
                    estimated_cost_micro_usd=None,
                    conservative_cost_micro_usd=0,
                    unknown_usage_attempts=1,
                )
        return IncognitoResolution(
            **{field.name: getattr(resolution, field.name) for field in fields(FollowUpResolution)},
            rewrite_usage=usage,
        )
    except ConversationError as error:
        raise conversation_api_error(error) from None
    except SQLAlchemyError:
        raise ApiError(
            status_code=500,
            code=ErrorCode.INTERNAL_ERROR,
            message="temporary follow-up could not be resolved",
        ) from None


@router.post(
    "/{conversation_id}/resolve",
    response_model=ConversationPreview,
    responses={**_ERRORS, 409: {"model": ErrorResponse}},
)
def resolve_conversation(
    conversation_id: UUID,
    payload: ResolveConversationInput,
    resolver: ResolveConversationServiceDependency,
    context: WorkspaceContextDependency,
) -> ConversationPreview:
    """Preview a follow-up without writing a turn, retrieving sources or invoking a provider."""
    try:
        preview = resolver.preview(
            context,
            conversation_id,
            payload.expected_ordinal,
            payload.question,
            payload.context.research_scope(),
            tuple(sorted(payload.context.model_fields_set)),
            payload.reset_context,
        )
    except ConversationError as error:
        raise conversation_api_error(error) from None
    except SQLAlchemyError:
        raise ApiError(
            status_code=500,
            code=ErrorCode.INTERNAL_ERROR,
            message="conversation could not be read",
        ) from None
    return ConversationPreview(
        expected_ordinal=payload.expected_ordinal,
        preview_token=preview.token,
        resolution=preview.resolution,
        rewrite_eligible=preview.candidate is not None,
    )


@router.get("/{conversation_id}", response_model=ConversationDetail, responses=_ERRORS)
def get_conversation(
    conversation_id: UUID,
    service: ReadConversationHistoryServiceDependency,
    context: WorkspaceContextDependency,
) -> ConversationDetail:
    """Return the stored history; nothing is regenerated or re-retrieved."""

    try:
        history = service.read(context, conversation_id)
    except ConversationError as error:
        raise conversation_api_error(error) from None
    except SQLAlchemyError:
        raise ApiError(
            status_code=500,
            code=ErrorCode.INTERNAL_ERROR,
            message="conversation could not be read",
        ) from None
    return to_conversation_detail(history)


@router.patch("/{conversation_id}", response_model=ConversationSummary, responses=_ERRORS)
def rename_conversation(
    conversation_id: UUID,
    payload: ConversationRenameInput,
    service: ManageConversationsServiceDependency,
    context: WorkspaceContextDependency,
) -> ConversationSummary:
    """Store a user-chosen title."""

    try:
        conversation = service.rename(context, conversation_id, payload.title)
    except ConversationError as error:
        raise conversation_api_error(error) from None
    except SQLAlchemyError:
        raise ApiError(
            status_code=500,
            code=ErrorCode.INTERNAL_ERROR,
            message="conversation could not be renamed",
        ) from None
    return to_conversation_summary(conversation)


@router.delete(
    "/{conversation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    responses={code: {"model": ErrorResponse} for code in (404, 409, 422, 500)},
)
def delete_conversation(
    conversation_id: UUID,
    service: ManageConversationsServiceDependency,
    context: WorkspaceContextDependency,
) -> Response:
    """Permanently delete the chat and only the research it owns; a running turn blocks it."""

    try:
        service.delete(context, conversation_id)
    except ConversationError as error:
        raise conversation_api_error(error) from None
    except SQLAlchemyError:
        raise ApiError(
            status_code=500,
            code=ErrorCode.INTERNAL_ERROR,
            message="conversation could not be deleted",
        ) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)
