"""Provider-free preview and optional accounted rewriting at chat admission."""

import hashlib
import json
from dataclasses import asdict, dataclass, field, replace
from enum import StrEnum
from uuid import UUID

from investment_research.modules.identity.application import IdentityContextProvider
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.research.company_priority import CompanyMentionReader
from investment_research.modules.research.contracts import ResearchRetrievalInput
from investment_research.modules.research.conversation_history import (
    ConversationTurnOutcome,
    ReadConversationHistoryService,
    referenced_document_ids,
)
from investment_research.modules.research.conversation_service import (
    ConversationSubmission,
    ManageConversationsService,
)
from investment_research.modules.research.conversations import (
    ConversationError,
    ConversationNotFoundError,
    ConversationStaleHistoryError,
    ConversationTurn,
)
from investment_research.modules.research.follow_up import (
    SCOPE_FIELD_ATTRIBUTES,
    ClarificationReason,
    FollowUpDecision,
    FollowUpInput,
    FollowUpResolution,
    KnownCompany,
    PriorTurn,
    ResearchScope,
    ScopeField,
    resolve_follow_up,
)
from investment_research.modules.research.follow_up_rewriting import (
    AccountedFollowUpRewriter,
    RewriteInput,
    rewrite_candidate,
    validate_rewrite,
)
from investment_research.modules.research.ports import ConversationUnitOfWork


class RewriteFailure(StrEnum):
    UNAVAILABLE = "unavailable"
    NO_PROPOSAL = "no_proposal"
    REJECTED = "rejected"


class ClarificationRequiredError(ConversationError):
    """The client must clarify the question or explicitly change its scope."""

    def __init__(
        self, reason: ClarificationReason, rewrite_failure: RewriteFailure | None = None
    ) -> None:
        super().__init__(reason.value)
        self.reason = reason
        self.rewrite_failure = rewrite_failure


@dataclass(frozen=True, slots=True)
class Preview:
    resolution: FollowUpResolution
    token: str
    previous_request_id: UUID | None
    request: FollowUpInput = field(repr=False)
    candidate: RewriteInput | None = field(repr=False)


def _prior(
    uow: ConversationUnitOfWork, context: WorkspaceContext, latest: ConversationTurn
) -> PriorTurn:
    request_id = latest.research_request_id
    if request_id is None:
        return PriorTurn(latest.id, latest.ordinal, ConversationTurnOutcome.REMOVED, None)
    records = uow.history.read_turns(context, (request_id,))
    record = records.get(request_id)
    if record is None:
        raise ConversationStaleHistoryError("the preceding request is unavailable")
    active = uow.history.active_document_ids(context, referenced_document_ids(record))
    view = ReadConversationHistoryService.turn_view(latest, records, active, None)
    return PriorTurn(
        latest.id,
        latest.ordinal,
        view.outcome,
        view.question,
        view.search_question,
        None if view.context is None else ResearchScope.from_restored(view.context),
    )


def _input(
    question: str,
    scope: ResearchScope,
    fields: tuple[str, ...],
    reset: bool,
    prior: PriorTurn | None,
    companies: tuple[KnownCompany, ...] = (),
) -> FollowUpInput:
    supplied: set[ScopeField] = set()
    cleared: set[ScopeField] = set()
    defaults = ResearchScope()
    for group, names in SCOPE_FIELD_ATTRIBUTES.items():
        if not set(names).intersection(fields):
            continue
        if all(getattr(scope, name) == getattr(defaults, name) for name in names):
            cleared.add(group)
        else:
            supplied.add(group)
    return FollowUpInput(
        question=question,
        scope=scope,
        supplied=frozenset(supplied),
        cleared=frozenset(cleared),
        reset_context=reset,
        prior_turns=() if prior is None else (prior,),
        companies=companies,
    )


@dataclass(frozen=True, slots=True)
class ResolveConversationService:
    conversations: ManageConversationsService
    # Workspace companies let the rules recognize names; without a reader none are copied.
    companies: CompanyMentionReader | None = None
    rewriter: AccountedFollowUpRewriter | None = None
    identity: IdentityContextProvider | None = None

    def _mentioned(
        self, context: WorkspaceContext, question: str, prior: PriorTurn | None
    ) -> tuple[KnownCompany, ...]:
        if self.companies is None:
            return ()
        texts = [question]
        if prior is not None:
            texts.extend(text for text in (prior.search_question, prior.question) if text)
        return self.companies.mentioned_companies(context, tuple(dict.fromkeys(texts)))

    def resolve_incognito(
        self,
        context: WorkspaceContext,
        question: str,
        previous_search: str,
        scope: ResearchScope,
        submission_key: UUID,
        ai_assisted: bool,
    ) -> FollowUpResolution:
        """Use browser-provided text as a hint only. Never read or inherit a saved turn."""
        prior = PriorTurn(
            submission_key,
            0,
            ConversationTurnOutcome.OUTPUT_NOT_RETAINED,
            previous_search,
            previous_search,
            ResearchScope(),
        )
        request = _input(
            question,
            scope,
            tuple(asdict(scope)),
            False,
            prior,
            self._mentioned(context, question, prior),
        )
        result = resolve_follow_up(request)
        if ai_assisted and self.rewriter is not None and self.identity is not None:
            candidate = rewrite_candidate(request, result)
            if candidate is not None:
                proposal = self.rewriter.propose(context, submission_key, candidate)
                if self.identity.resolve() != context:
                    raise ConversationNotFoundError("workspace changed")
                if proposal is not None:
                    result = validate_rewrite(request, result, candidate, proposal)
        return replace(result, scope_origins=dict(result.scope_origins))

    def preview(
        self,
        context: WorkspaceContext,
        conversation_id: UUID | None,
        expected_ordinal: int,
        question: str,
        scope: ResearchScope,
        fields: tuple[str, ...],
        reset: bool,
    ) -> Preview:
        """Read only the latest turn. The digest is a precondition, never authorization."""
        prior = None
        previous_id = None
        with self.conversations.unit_of_work_factory() as uow:
            if conversation_id is not None:
                latest = self.conversations.checked_latest(
                    uow, context, conversation_id, expected_ordinal
                )
                if latest is not None and not reset:
                    prior = _prior(uow, context, latest)
                    previous_id = latest.research_request_id
        # A separate short read: names are hints, and the preview token binds what they yield.
        companies = self._mentioned(context, question, prior)
        request = _input(question, scope, fields, reset, prior, companies)
        resolution = resolve_follow_up(request)
        ids = (
            set()
            if resolution.scope is None
            else set(resolution.scope.document_ids + resolution.scope.focus_document_ids)
        )
        if ids:
            with self.conversations.unit_of_work_factory() as uow:
                available = uow.history.active_document_ids(context, ids) == ids
            if not available:
                resolution = replace(
                    resolution,
                    decision=FollowUpDecision.CLARIFICATION_REQUIRED,
                    search_question=None,
                    scope=None,
                    clarification=ClarificationReason.SCOPE_UNAVAILABLE,
                )
        # Copy the resolver's read-only mapping for JSON serialization.
        resolution = replace(resolution, scope_origins=dict(resolution.scope_origins))
        payload = [
            context.workspace_id,
            conversation_id,
            expected_ordinal,
            reset,
            previous_id,
            asdict(resolution),
        ]
        token = hashlib.sha256(
            json.dumps(payload, sort_keys=True, default=str).encode()
        ).hexdigest()
        candidate = None
        if self.rewriter is not None and self.identity is not None:
            candidate = rewrite_candidate(request, resolution)
        return Preview(resolution, token, previous_id, request, candidate)

    def prepare(
        self,
        context: WorkspaceContext,
        original: ResearchRetrievalInput,
        submission: ConversationSubmission,
        scope: ResearchScope,
        preview_token: str | None,
    ) -> ResearchRetrievalInput | ConversationTurn:
        """Replay the original intent first. Only new submissions resolve against current data."""
        admission = self.conversations.prepare_turn(context, original, submission)
        if isinstance(admission, ConversationTurn):
            return admission

        def read_current() -> Preview:
            return self.preview(
                context,
                submission.conversation_id,
                submission.expected_ordinal,
                original.question,
                scope,
                submission.context_fields,
                submission.reset_context,
            )

        preview = read_current()
        if preview_token is not None and preview_token != preview.token:
            raise ConversationStaleHistoryError("follow-up preview changed")
        result = preview.resolution
        failure = None
        if submission.ai_assisted and preview.candidate is not None:
            assert self.rewriter is not None and self.identity is not None
            proposal = self.rewriter.propose(context, submission.submission_key, preview.candidate)
            if proposal is None:
                failure = RewriteFailure.UNAVAILABLE
            elif not proposal.proposed_question:
                failure = RewriteFailure.NO_PROPOSAL
            else:
                if self.identity.resolve() != context:
                    raise ConversationNotFoundError("conversation not found")
                fresh = read_current()
                if (
                    fresh.token != preview.token
                    or fresh.request.prior_turns != preview.request.prior_turns
                ):
                    raise ConversationStaleHistoryError("follow-up context changed")
                result = validate_rewrite(
                    fresh.request, fresh.resolution, preview.candidate, proposal
                )
                if result.clarification is not None:
                    failure = RewriteFailure.REJECTED
        if result.clarification is not None:
            raise ClarificationRequiredError(result.clarification, failure)
        assert result.scope is not None and result.search_question is not None
        admission = admission.model_copy(
            update={
                "previous_request_id": preview.previous_request_id,
                "resolved_question": result.search_question
                if result.decision is FollowUpDecision.RESOLVED
                else None,
            }
        )
        return ResearchRetrievalInput.model_validate(
            {
                **original.model_dump(),
                **asdict(result.scope),
                "conversation_turn": admission,
            }
        )
