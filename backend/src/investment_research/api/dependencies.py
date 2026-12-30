"""FastAPI dependencies that expose server-owned application context."""

from typing import Annotated

from fastapi import Depends, Request

from investment_research.bootstrap import ApiContainer, SecApiServices
from investment_research.modules.companies.application import CompanyService
from investment_research.modules.companies.ports import UnusedCompanyStore
from investment_research.modules.documents.application import (
    CaptureDocumentService,
    OpenOriginalService,
)
from investment_research.modules.documents.company_assignment import DocumentCompanyService
from investment_research.modules.documents.deletion import (
    GetDocumentDeletionService,
    SubmitDocumentDeletionService,
)
from investment_research.modules.documents.listing import ListDocumentsService
from investment_research.modules.documents.ports import DocumentCategoryWriter, DocumentNameWriter
from investment_research.modules.documents.source_attribution import DocumentSourceAttributionWriter
from investment_research.modules.evidence.application import ResolveEvidenceSpanService
from investment_research.modules.evidence.page_view import RequestPageViewService
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.application import GetProcessingRunService
from investment_research.modules.research.application import AnswerResearchRequestService
from investment_research.modules.research.company_priority import CompanyMentionReader
from investment_research.modules.research.conversation_history import (
    ReadConversationHistoryService,
)
from investment_research.modules.research.conversation_service import ManageConversationsService
from investment_research.modules.research.follow_up_service import ResolveConversationService
from investment_research.modules.search.archive import SearchArchiveService


def get_container(request: Request) -> ApiContainer:
    """Return the container installed by the application factory."""

    container = getattr(request.app.state, "container", None)
    if not isinstance(container, ApiContainer):
        raise RuntimeError("application container is not configured")
    return container


ContainerDependency = Annotated[ApiContainer, Depends(get_container)]


def get_sec_services(container: ContainerDependency) -> SecApiServices:
    if container.sec is None:
        raise RuntimeError("SEC services are not configured")
    return container.sec


SecServicesDependency = Annotated[SecApiServices, Depends(get_sec_services)]


def get_company_service(container: ContainerDependency) -> CompanyService:
    """Return the provider-free company creation and discovery service."""

    return container.company_service


CompanyServiceDependency = Annotated[CompanyService, Depends(get_company_service)]


def get_document_company_service(container: ContainerDependency) -> DocumentCompanyService:
    return container.document_company_service


DocumentCompanyServiceDependency = Annotated[
    DocumentCompanyService, Depends(get_document_company_service)
]


def get_capture_document_service(
    container: ContainerDependency,
) -> CaptureDocumentService:
    """Return the application-owned service for immutable document capture."""

    return container.capture_document_service


CaptureDocumentServiceDependency = Annotated[
    CaptureDocumentService,
    Depends(get_capture_document_service),
]


def get_open_original_service(
    container: ContainerDependency,
) -> OpenOriginalService:
    """Return the application-owned service for verified original access."""

    return container.open_original_service


OpenOriginalServiceDependency = Annotated[
    OpenOriginalService,
    Depends(get_open_original_service),
]


def get_list_documents_service(container: ContainerDependency) -> ListDocumentsService:
    """Return the application-owned service for bounded current-document metadata."""

    return container.list_documents_service


ListDocumentsServiceDependency = Annotated[
    ListDocumentsService,
    Depends(get_list_documents_service),
]


def get_document_category_writer(container: ContainerDependency) -> DocumentCategoryWriter:
    return container.document_category_writer


def get_unused_company_store(container: ContainerDependency) -> UnusedCompanyStore:
    return container.unused_company_store


UnusedCompanyStoreDependency = Annotated[UnusedCompanyStore, Depends(get_unused_company_store)]


def get_document_name_writer(container: ContainerDependency) -> DocumentNameWriter:
    return container.document_name_writer


DocumentNameWriterDependency = Annotated[DocumentNameWriter, Depends(get_document_name_writer)]
DocumentCategoryWriterDependency = Annotated[
    DocumentCategoryWriter, Depends(get_document_category_writer)
]


def get_source_attribution_writer(
    container: ContainerDependency,
) -> DocumentSourceAttributionWriter:
    return container.source_attribution_writer


SourceAttributionWriterDependency = Annotated[
    DocumentSourceAttributionWriter, Depends(get_source_attribution_writer)
]


def get_search_archive_service(container: ContainerDependency) -> SearchArchiveService:
    return container.search_archive_service


SearchArchiveServiceDependency = Annotated[
    SearchArchiveService, Depends(get_search_archive_service)
]


def get_submit_document_deletion_service(
    container: ContainerDependency,
) -> SubmitDocumentDeletionService:
    """Return canonical admission and post-commit purge publication."""

    return container.submit_document_deletion_service


SubmitDocumentDeletionServiceDependency = Annotated[
    SubmitDocumentDeletionService, Depends(get_submit_document_deletion_service)
]


def get_document_deletion_service(container: ContainerDependency) -> GetDocumentDeletionService:
    """Return scoped, content-free deletion status reads."""

    return container.get_document_deletion_service


GetDocumentDeletionServiceDependency = Annotated[
    GetDocumentDeletionService, Depends(get_document_deletion_service)
]


def get_resolve_evidence_span_service(
    container: ContainerDependency,
) -> ResolveEvidenceSpanService:
    """Return the application-owned service for authorized citation reads."""

    return container.resolve_evidence_span_service


ResolveEvidenceSpanServiceDependency = Annotated[
    ResolveEvidenceSpanService,
    Depends(get_resolve_evidence_span_service),
]


def get_request_page_view_service(container: ContainerDependency) -> RequestPageViewService:
    """Return authorized access to disposable page images."""

    return container.request_page_view_service


RequestPageViewServiceDependency = Annotated[
    RequestPageViewService, Depends(get_request_page_view_service)
]


def get_processing_run_service(
    container: ContainerDependency,
) -> GetProcessingRunService:
    """Return the application-owned service for scoped processing-status reads."""

    return container.get_processing_run_service


GetProcessingRunServiceDependency = Annotated[
    GetProcessingRunService,
    Depends(get_processing_run_service),
]


def get_answer_research_request_service(
    container: ContainerDependency,
) -> AnswerResearchRequestService:
    """Return the complete validated research-request use case."""

    return container.answer_research_request_service


AnswerResearchRequestServiceDependency = Annotated[
    AnswerResearchRequestService,
    Depends(get_answer_research_request_service),
]


def get_manage_conversations_service(container: ContainerDependency) -> ManageConversationsService:
    """Return the content-free conversation lifecycle use cases."""

    return container.manage_conversations_service


ManageConversationsServiceDependency = Annotated[
    ManageConversationsService, Depends(get_manage_conversations_service)
]


def get_company_mention_reader(container: ContainerDependency) -> CompanyMentionReader:
    """Return the workspace-scoped company name lookup used by follow-up resolution."""

    return container.company_mention_reader


def get_resolve_conversation_service(
    container: ContainerDependency,
    conversations: Annotated[ManageConversationsService, Depends(get_manage_conversations_service)],
    companies: Annotated[CompanyMentionReader, Depends(get_company_mention_reader)],
) -> ResolveConversationService:
    """Keep preview local and allow accounted rewriting on explicit submission."""

    return ResolveConversationService(
        conversations, companies, container.follow_up_rewriter, container.identity_context_provider
    )


ResolveConversationServiceDependency = Annotated[
    ResolveConversationService, Depends(get_resolve_conversation_service)
]


def get_read_conversation_history_service(
    container: ContainerDependency,
) -> ReadConversationHistoryService:
    """Return the provider-free stored-history reader."""

    return container.read_conversation_history_service


ReadConversationHistoryServiceDependency = Annotated[
    ReadConversationHistoryService, Depends(get_read_conversation_history_service)
]


def get_workspace_context(container: ContainerDependency) -> WorkspaceContext:
    """Resolve workspace scope from server-controlled state only."""

    return container.identity_context_provider.resolve()


WorkspaceContextDependency = Annotated[WorkspaceContext, Depends(get_workspace_context)]
