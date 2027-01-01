"""Process-specific composition roots for application services and adapters."""

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from functools import partial

from celery import Celery  # type: ignore[import-untyped]
from sqlalchemy import Engine

from investment_research import __version__
from investment_research.answer_composition import (
    M0_0_EVIDENCE_VALIDATION_PROFILE as M0_0_EVIDENCE_VALIDATION_PROFILE,
)
from investment_research.answer_composition import (
    M0_0_GENERATION_PROFILE as M0_0_GENERATION_PROFILE,
)
from investment_research.answer_composition import (
    RuntimeAnswerGenerator as RuntimeAnswerGenerator,
)
from investment_research.answer_composition import (
    build_answer_services,
    local_model_failure_sink,
)
from investment_research.composition_options import ApiCompositionOptions
from investment_research.infrastructure.acceptance import (
    create_m1_acceptance_embedding_provider,
)
from investment_research.infrastructure.database.company_unit_of_work import (
    create_company_read_unit_of_work_factory,
    create_company_write_unit_of_work_factory,
)
from investment_research.infrastructure.database.document_catalog import (
    PostgresDocumentCatalogReader,
)
from investment_research.infrastructure.database.document_category import (
    PostgresDocumentCategoryWriter,
)
from investment_research.infrastructure.database.document_companies import (
    create_document_company_service,
)
from investment_research.infrastructure.database.document_deletion import (
    create_document_deletion_unit_of_work_factory,
)
from investment_research.infrastructure.database.document_name import PostgresDocumentNameWriter
from investment_research.infrastructure.database.document_source_attribution import (
    PostgresDocumentSourceAttributionWriter,
)
from investment_research.infrastructure.database.embedding_cache import (
    PostgresDocumentEmbeddingCache,
)
from investment_research.infrastructure.database.image_text import PostgresImageTextStore
from investment_research.infrastructure.database.metadata import get_model_metadata
from investment_research.infrastructure.database.outbox_unit_of_work import (
    create_outbox_delivery_unit_of_work_factory,
)
from investment_research.infrastructure.database.processing_retry import PostgresProcessingRecovery
from investment_research.infrastructure.database.research_timing import PostgresResearchTimings
from investment_research.infrastructure.database.sec_admission import create_sec_admission_factory
from investment_research.infrastructure.database.sec_capture import SecArchiveCapture
from investment_research.infrastructure.database.sec_chunks import process_claimed_html
from investment_research.infrastructure.database.sec_company_groups import SecGroupReader
from investment_research.infrastructure.database.sec_execution import PostgresFilingExecution
from investment_research.infrastructure.database.sec_extraction import SecHtmlExtractionService
from investment_research.infrastructure.database.sec_sources import SecSourceReservations
from investment_research.infrastructure.database.sec_status import PostgresSecImportMonitor
from investment_research.infrastructure.database.session import (
    SessionFactory,
    create_database_engine,
    create_session_factory,
)
from investment_research.infrastructure.database.unit_of_work import (
    create_capture_unit_of_work_factory,
    create_conversation_unit_of_work_factory,
    create_document_read_unit_of_work_factory,
    create_evidence_read_unit_of_work_factory,
    create_processing_read_unit_of_work_factory,
    create_processing_unit_of_work_factory,
    create_provider_operation_unit_of_work_factory,
    create_research_retrieval_unit_of_work_factory,
)
from investment_research.infrastructure.database.unused_companies import PostgresUnusedCompanies
from investment_research.infrastructure.database.vector_cleanup import PostgresUnusedVectorStore
from investment_research.infrastructure.evidence.cited_images import StoredCitedImageReader
from investment_research.infrastructure.evidence.openai import (
    OPENAI_STATEMENT_SUPPORT_MAX_OUTPUT_TOKENS,
    OPENAI_STATEMENT_SUPPORT_TIMEOUT_SECONDS,
    OpenAIStatementSupportEvaluator,
    create_openai_statement_support_evaluator,
)
from investment_research.infrastructure.generation.openai import (
    OPENAI_ANSWER_INPUT_MICRO_USD_PER_MILLION_TOKENS,
    OPENAI_ANSWER_MAX_OUTPUT_TOKENS,
    OPENAI_ANSWER_MODEL,
    OPENAI_ANSWER_OUTPUT_MICRO_USD_PER_MILLION_TOKENS,
    OPENAI_ANSWER_TIMEOUT_SECONDS,
    create_openai_answer_generator,
)
from investment_research.infrastructure.generation.openai_citable_units import (
    create_openai_citable_unit_answer_generator,
)
from investment_research.infrastructure.generation.openai_follow_up import OpenAIFollowUpRewriter
from investment_research.infrastructure.generation.openai_luna_reranker import OpenAILunaReranker
from investment_research.infrastructure.generation.openai_query_planner import OpenAIQueryPlanner
from investment_research.infrastructure.generation.sec_notice import (
    AccountedNoticeReview,
    create_notice_client,
)
from investment_research.infrastructure.health import (
    CompositeReadinessProbe,
    PostgreSQLReadinessProbe,
    ReadinessProbe,
)
from investment_research.infrastructure.object_storage.local import LocalObjectStorage
from investment_research.infrastructure.object_storage.s3 import (
    S3ObjectStorage,
    S3ObjectStorageReadinessProbe,
    create_s3_client,
)
from investment_research.infrastructure.openai_models import (
    RESEARCH_MODEL_PRICES,
)
from investment_research.infrastructure.operations.opentelemetry import (
    OpenTelemetryOperationTracer,
    create_operation_tracer,
)
from investment_research.infrastructure.page_view_store import (
    RedisPageViewStore,
    open_page_view_redis,
)
from investment_research.infrastructure.parsing.client import HttpDocumentParser
from investment_research.infrastructure.parsing.ocr_client import (
    OCR_REQUEST_TIMEOUT_SECONDS,
    HttpImageReader,
)
from investment_research.infrastructure.queue.celery import (
    CeleryBrokerReadinessProbe,
    CeleryDocumentPurgeDispatcher,
    CeleryImageTextDispatcher,
    CeleryPageViewDispatcher,
    create_celery_app,
)
from investment_research.infrastructure.queue.outbox import BoundedCeleryOutboxPublisher
from investment_research.infrastructure.search.company_priority import PostgresCompanyPriorityReader
from investment_research.infrastructure.search.deterministic_index import (
    DeterministicSqliteDenseIndex,
)
from investment_research.infrastructure.search.image_text import PostgresImageTextSearch
from investment_research.infrastructure.search.openai import (
    OPENAI_EMBEDDING_INPUT_MICRO_USD_PER_MILLION_TOKENS,
    OpenAIEmbeddingProvider,
    create_openai_embedding_provider,
)
from investment_research.infrastructure.search.pinecone import (
    PineconeDenseIndexWriter,
    PineconeDenseRetriever,
    create_pinecone_dense_index_writer,
    create_pinecone_dense_retriever,
)
from investment_research.infrastructure.search.postgresql import PostgresArchiveSearchReader
from investment_research.infrastructure.search.sec_lexical import MixedArchiveSearchReader
from investment_research.infrastructure.sec import SecHttpClient, open_sec_redis
from investment_research.infrastructure.sec_continuations import RedisSecContinuations
from investment_research.infrastructure.sec_download import SecOriginalDownloader
from investment_research.infrastructure.sec_readiness import SecDeliverySignal
from investment_research.modules.companies.application import CompanyService
from investment_research.modules.companies.ports import UnusedCompanyStore
from investment_research.modules.delivery.application import DrainOutboxService
from investment_research.modules.delivery.dispatch import DispatchCapturedProcessingService
from investment_research.modules.delivery.repair import (
    ExecuteOutboxRepairService,
    RepairOutboxService,
)
from investment_research.modules.documents.application import (
    CaptureDocumentService,
    OpenOriginalService,
)
from investment_research.modules.documents.company_assignment import DocumentCompanyService
from investment_research.modules.documents.deletion import (
    ExecuteDocumentPurgeJobService,
    GetDocumentDeletionService,
    PurgeDocumentService,
    RequestDocumentDeletionService,
    SubmitDocumentDeletionService,
)
from investment_research.modules.documents.deletion_ports import OriginalPurger
from investment_research.modules.documents.listing import ListDocumentsService
from investment_research.modules.documents.ports import (
    DocumentCategoryWriter,
    DocumentNameWriter,
    ObjectStorage,
)
from investment_research.modules.documents.source_attribution import DocumentSourceAttributionWriter
from investment_research.modules.evidence.application import ResolveEvidenceSpanService
from investment_research.modules.evidence.page_view import (
    RenderPageViewService,
    RequestPageViewService,
)
from investment_research.modules.identity.application import (
    FixedLocalIdentityContextProvider,
    IdentityContextProvider,
)
from investment_research.modules.operations.application import (
    ExecuteProviderOperationService,
    FinalizeProviderOperationService,
    ProviderBudgetPolicy,
    ProviderCostPolicy,
    ReadResearchUsageService,
    RerankingRequestQuotaPolicy,
    ReserveProviderOperationService,
)
from investment_research.modules.processing.application import (
    M0_0_PROCESSING_PROFILE,
    M1_PROCESSING_PROFILE,
    PDF_PROCESSING_PROFILE,
    RUNNABLE_PARSERS,
    ExecuteProcessingJobService,
    GetProcessingRunService,
    ProcessDocumentService,
    ProcessingProfile,
)
from investment_research.modules.processing.contracts import ParserLimits
from investment_research.modules.processing.domain import ProcessingRun
from investment_research.modules.processing.image_reading import DocumentImageReader
from investment_research.modules.processing.image_text_runs import ReadImageTextService
from investment_research.modules.processing.indexing import IndexProcessingRunService
from investment_research.modules.processing.ports import DocumentParser, ProcessingDispatcher
from investment_research.modules.processing.retry import ProcessingRecoveryService
from investment_research.modules.research.application import (
    AnswerResearchRequestService,
    GenerateValidatedAnswerService,
    M1QueryRetrievalDependencies,
    QueryEmbeddingAccountingProfile,
    RetrieveResearchService,
)
from investment_research.modules.research.company_priority import CompanyMentionReader
from investment_research.modules.research.contracts import (
    ResearchModel,
)
from investment_research.modules.research.conversation_history import (
    ReadConversationHistoryService,
)
from investment_research.modules.research.conversation_service import ManageConversationsService
from investment_research.modules.research.follow_up_rewriting import AccountedFollowUpRewriter
from investment_research.modules.research.luna_reranking import (
    POINTWISE_CONCURRENCY,
    AccountedLunaReranker,
)
from investment_research.modules.research.query_planning import AccountedQueryPlanner
from investment_research.modules.search.archive import (
    ArchiveSemanticRetrieval,
    SearchArchiveService,
)
from investment_research.modules.search.contracts import (
    COMPANY_SEARCH_LIMIT,
    M1_LANE_CANDIDATE_LIMIT,
    DenseRetrievalProfile,
    LexicalSearchProfile,
    M1SelectionProfile,
)
from investment_research.modules.search.fusion_contracts import RrfSelectionProfile
from investment_research.modules.search.image_text import SearchImageTextService
from investment_research.modules.search.indexing import (
    DocumentEmbeddingAccountingProfile,
    IndexActiveChunksService,
)
from investment_research.modules.search.ports import (
    DenseIndexWriter,
    EmbeddingProvider,
)
from investment_research.modules.search.query_embedding import AccountedQueryEmbedding
from investment_research.modules.search.vector_cleanup import RemoveUnusedVectorsService
from investment_research.modules.sec.application import SecCompanyService, SecFilingService
from investment_research.modules.sec.confirmation import ConfirmSecImportService
from investment_research.modules.sec.execution import ExecuteSecFilingService
from investment_research.modules.sec.import_status import SecImportStatusService
from investment_research.modules.sec.sources import SecDownloadLimits
from investment_research.settings import (
    ApiSettings,
    DatabaseSettings,
    ObjectStorageSettings,
    QueueSettings,
    SecClientSettings,
    WorkerSettings,
)


@dataclass(frozen=True, slots=True)
class _DatabaseResources:
    """Process-owned database engine and bound session factory."""

    engine: Engine
    session_factory: SessionFactory


@dataclass(frozen=True, slots=True)
class _ObjectStorageResources:
    """One object-storage adapter and its optional provider readiness probe."""

    adapter: ObjectStorage
    purger: OriginalPurger
    readiness_probe: ReadinessProbe | None


@contextmanager
def _startup_resources() -> Iterator[ExitStack]:
    """Release partial builds on failure, transferring ownership only on success."""

    resources = ExitStack()
    try:
        yield resources
    except BaseException:
        resources.close()
        raise


def _build_database_resources(
    settings: DatabaseSettings, resources: ExitStack
) -> _DatabaseResources:
    """Create database resources shared by one process's application services."""

    get_model_metadata()
    engine = create_database_engine(settings)
    resources.callback(engine.dispose)
    return _DatabaseResources(
        engine=engine,
        session_factory=create_session_factory(engine),
    )


def _build_provider_operation_executor(
    *,
    session_factory: SessionFactory,
    tracer: OpenTelemetryOperationTracer,
    monthly_budget_micro_usd: int,
    reranking_quota: RerankingRequestQuotaPolicy | None = None,
    api_options: ApiCompositionOptions | None = None,
) -> ExecuteProviderOperationService:
    """Use one database binding for budget reservations and finalization."""

    factory = create_provider_operation_unit_of_work_factory(session_factory)
    return ExecuteProviderOperationService(
        reservation_service=ReserveProviderOperationService(
            unit_of_work_factory=factory,
            budget_policy=ProviderBudgetPolicy(monthly_limit_micro_usd=monthly_budget_micro_usd),
            reranking_quota_policy=reranking_quota,
        ),
        finalization_service=FinalizeProviderOperationService(unit_of_work_factory=factory),
        tracer=tracer,
        admit_attempt=api_options.admit_provider_attempt if api_options else None,
        observe_completion=api_options.observe_provider_completion if api_options else None,
    )


def _build_object_storage(
    settings: ObjectStorageSettings, resources: ExitStack
) -> _ObjectStorageResources:
    """Select one adapter and provider probe at the process composition boundary."""

    if settings.object_storage_provider == "local":
        local_storage = LocalObjectStorage(settings.object_storage_root)
        return _ObjectStorageResources(
            adapter=local_storage,
            purger=local_storage,
            readiness_probe=None,
        )

    s3 = settings.require_s3_settings()
    client = create_s3_client(
        endpoint_url=s3.endpoint_url,
        region_name=s3.region_name,
        access_key_id=s3.access_key_id.get_secret_value(),
        secret_access_key=s3.secret_access_key.get_secret_value(),
    )
    resources.callback(client.close)
    storage = S3ObjectStorage(client=client, bucket=s3.bucket)
    return _ObjectStorageResources(
        adapter=storage,
        purger=storage,
        readiness_probe=S3ObjectStorageReadinessProbe(client=client, bucket=s3.bucket),
    )


@dataclass(frozen=True, slots=True)
class SecApiServices:
    """Optional internal SEC adapter. Original transfer belongs to the worker."""

    groups: SecGroupReader
    companies: SecCompanyService
    filings: SecFilingService
    confirmation: ConfirmSecImportService
    imports: SecImportStatusService
    delivery: SecDeliverySignal | None


@dataclass(frozen=True, slots=True)
class ApiContainer:
    """Dependencies owned by the FastAPI process."""

    settings: ApiSettings
    identity_context_provider: IdentityContextProvider
    database_engine: Engine
    session_factory: SessionFactory
    readiness_probe: ReadinessProbe
    object_storage: ObjectStorage
    queue_application: Celery
    query_embedding_provider: OpenAIEmbeddingProvider | None
    dense_retriever: PineconeDenseRetriever | None
    answer_generator_provider: RuntimeAnswerGenerator | None
    statement_support_provider: OpenAIStatementSupportEvaluator | None
    luna_answer_generator_provider: RuntimeAnswerGenerator | None
    luna_statement_support_provider: OpenAIStatementSupportEvaluator | None
    legacy_luna_answer_generator_provider: RuntimeAnswerGenerator | None
    legacy_luna_statement_support_provider: OpenAIStatementSupportEvaluator | None
    sol_answer_generator_provider: RuntimeAnswerGenerator | None
    sol_statement_support_provider: OpenAIStatementSupportEvaluator | None
    acceptance_dense_index: DeterministicSqliteDenseIndex | None
    operation_tracer: OpenTelemetryOperationTracer
    provider_operation_executor: ExecuteProviderOperationService | None
    processing_dispatcher: ProcessingDispatcher
    capture_document_service: CaptureDocumentService
    open_original_service: OpenOriginalService
    document_category_writer: DocumentCategoryWriter
    document_name_writer: DocumentNameWriter
    unused_company_store: UnusedCompanyStore
    source_attribution_writer: DocumentSourceAttributionWriter
    list_documents_service: ListDocumentsService
    search_archive_service: SearchArchiveService
    company_service: CompanyService
    document_company_service: DocumentCompanyService
    submit_document_deletion_service: SubmitDocumentDeletionService
    get_document_deletion_service: GetDocumentDeletionService
    processing_recovery: ProcessingRecoveryService
    get_processing_run_service: GetProcessingRunService
    retrieve_research_service: RetrieveResearchService
    generate_validated_answer_service: GenerateValidatedAnswerService
    answer_research_request_service: AnswerResearchRequestService
    research_usage_service: ReadResearchUsageService | None
    resolve_evidence_span_service: ResolveEvidenceSpanService
    request_page_view_service: RequestPageViewService
    manage_conversations_service: ManageConversationsService
    read_conversation_history_service: ReadConversationHistoryService
    company_mention_reader: CompanyMentionReader
    follow_up_rewriter: AccountedFollowUpRewriter | None

    _resources: ExitStack = field(repr=False, compare=False)

    sec: SecApiServices | None = None

    def close(self) -> None:
        """Release process-wide resources owned by the API container."""

        self._resources.close()


@dataclass(frozen=True, slots=True)
class WorkerContainer:
    """Process-owned dependencies used by a Celery worker child."""

    settings: WorkerSettings
    identity_context_provider: IdentityContextProvider
    database_engine: Engine
    session_factory: SessionFactory
    object_storage: ObjectStorage
    embedding_provider: OpenAIEmbeddingProvider | None
    dense_index_writer: PineconeDenseIndexWriter | None
    acceptance_dense_index: DeterministicSqliteDenseIndex | None
    operation_tracer: OpenTelemetryOperationTracer
    provider_operation_executor: ExecuteProviderOperationService | None
    open_original_service: OpenOriginalService
    process_document_service: ProcessDocumentService
    index_active_chunks_service: IndexActiveChunksService | None
    index_processing_run_service: IndexProcessingRunService | None
    execute_processing_job_service: ExecuteProcessingJobService
    purge_document_service: PurgeDocumentService
    execute_document_purge_job_service: ExecuteDocumentPurgeJobService
    execute_outbox_repair_service: ExecuteOutboxRepairService

    _resources: ExitStack = field(repr=False, compare=False)

    sec_executor: ExecuteSecFilingService | None = None
    sec_delivery: SecDeliverySignal | None = None
    render_page_view_service: RenderPageViewService | None = None
    read_image_text_service: ReadImageTextService | None = None
    remove_unused_vectors_service: RemoveUnusedVectorsService | None = None

    def close(self) -> None:
        """Release process-wide resources owned by the worker container."""

        self._resources.close()


def build_api_container(
    settings: ApiSettings,
    *,
    options: ApiCompositionOptions | None = None,
    sec: SecClientSettings | None = None,
) -> ApiContainer:
    """Wire API application services without constructing parser execution."""

    with _startup_resources() as resources:
        return _assemble_api_container(settings, options or ApiCompositionOptions(), resources, sec)


@dataclass(frozen=True, slots=True)
class _QueryProviders:
    """Query, generation, and support providers wired for one API process."""

    m1_query_retrieval: M1QueryRetrievalDependencies | None = None
    lexical_candidate_limit: int = 10
    query_embedding_provider: OpenAIEmbeddingProvider | None = None
    dense_retriever: PineconeDenseRetriever | None = None
    acceptance_dense_index: DeterministicSqliteDenseIndex | None = None
    generators: dict[ResearchModel, RuntimeAnswerGenerator] = field(default_factory=dict)
    evaluators: dict[ResearchModel, OpenAIStatementSupportEvaluator] = field(default_factory=dict)


def _require[ValueT](value: ValueT | None, name: str) -> ValueT:
    """Fail explicitly when validated settings did not produce a required dependency."""

    if value is None:
        raise RuntimeError(f"{name} is required by the configured API composition")
    return value


def _build_acceptance_query_providers(
    settings: ApiSettings,
    resources: ExitStack,
    provider_operation_executor: ExecuteProviderOperationService,
) -> _QueryProviders:
    """Wire the credential-free deterministic M1 acceptance index."""

    acceptance_dense_index = DeterministicSqliteDenseIndex(
        settings.require_acceptance_dense_index_path()
    )
    resources.callback(acceptance_dense_index.close)
    return _QueryProviders(
        m1_query_retrieval=M1QueryRetrievalDependencies(
            embedding_provider=create_m1_acceptance_embedding_provider(),
            dense_retriever=acceptance_dense_index,
            dense_profile=DenseRetrievalProfile(
                embedding_config_version=M1_PROCESSING_PROFILE.embedding_config_version,
                dense_index_config_version=M1_PROCESSING_PROFILE.dense_index_config_version,
                candidate_limit=M1_LANE_CANDIDATE_LIMIT,
            ),
            selection_profile=M1SelectionProfile(),
            provider_operation_executor=provider_operation_executor,
            embedding_accounting=QueryEmbeddingAccountingProfile(
                provider="deterministic",
                model="deterministic-m1-acceptance-embedding-v1",
                cost_policy=ProviderCostPolicy(
                    input_micro_usd_per_million_units=0,
                    output_micro_usd_per_million_units=0,
                ),
            ),
        ),
        lexical_candidate_limit=M1_LANE_CANDIDATE_LIMIT,
        acceptance_dense_index=acceptance_dense_index,
    )


def _build_live_query_providers(
    settings: ApiSettings,
    resources: ExitStack,
    provider_operation_executor: ExecuteProviderOperationService,
    *,
    answer_factory: Callable[..., RuntimeAnswerGenerator],
    citable_units_enabled: bool,
) -> _QueryProviders:
    """Wire OpenAI and Pinecone query providers plus one generator/evaluator pair per model."""

    provider_settings = settings.require_query_providers()
    generation_settings = settings.require_generation_provider()
    query_embedding_provider = create_openai_embedding_provider(
        api_key=provider_settings.embedding.api_key.get_secret_value(),
        embedding_config_version=provider_settings.embedding.config_version,
        model=provider_settings.embedding.model,
        dimensions=provider_settings.embedding.dimensions,
        operation_timeout_seconds=provider_settings.embedding.timeout_seconds,
    )
    resources.callback(query_embedding_provider.close)
    dense_retriever = create_pinecone_dense_retriever(
        api_key=provider_settings.pinecone.api_key.get_secret_value(),
        index_host=provider_settings.pinecone.index_host,
        operation_timeout_seconds=(provider_settings.pinecone.operation_timeout_seconds),
    )
    resources.callback(dense_retriever.close)
    generators: dict[ResearchModel, RuntimeAnswerGenerator] = {}
    evaluators: dict[ResearchModel, OpenAIStatementSupportEvaluator] = {}
    for model in ResearchModel:
        generators[model] = answer_factory(
            api_key=generation_settings.api_key.get_secret_value(),
            model=model,
            operation_timeout_seconds=OPENAI_ANSWER_TIMEOUT_SECONDS,
            max_output_tokens=OPENAI_ANSWER_MAX_OUTPUT_TOKENS,
            input_overhead_limit=settings.rag.generation.input_overhead_limit,
            local_validation_output=(
                local_model_failure_sink("answer", model)
                if settings.local_model_failure_output
                else None
            ),
        )
        resources.callback(generators[model].close)
        evaluators[model] = create_openai_statement_support_evaluator(
            api_key=generation_settings.api_key.get_secret_value(),
            model=model,
            operation_timeout_seconds=OPENAI_STATEMENT_SUPPORT_TIMEOUT_SECONDS,
            max_output_tokens=OPENAI_STATEMENT_SUPPORT_MAX_OUTPUT_TOKENS,
            local_validation_output=(
                local_model_failure_sink("statement_support", model)
                if settings.local_model_failure_output
                else None
            ),
            include_attribution_context=citable_units_enabled,
            include_document_attribution_context=citable_units_enabled,
            include_decision_reason=citable_units_enabled,
        )
        resources.callback(evaluators[model].close)
    context_settings = settings.rag.context
    return _QueryProviders(
        m1_query_retrieval=M1QueryRetrievalDependencies(
            embedding_provider=query_embedding_provider,
            dense_retriever=dense_retriever,
            dense_profile=DenseRetrievalProfile(
                embedding_config_version=provider_settings.embedding.config_version,
                dense_index_config_version=provider_settings.pinecone.config_version,
                candidate_limit=settings.rag.retrieval.dense_candidate_limit,
            ),
            selection_profile=(
                RrfSelectionProfile(
                    context_chunk_limit=context_settings.chunk_limit,
                    context_character_limit=context_settings.character_limit,
                )
                if citable_units_enabled
                else M1SelectionProfile(
                    context_chunk_limit=context_settings.chunk_limit,
                    context_character_limit=context_settings.character_limit,
                )
            ),
            provider_operation_executor=provider_operation_executor,
            embedding_accounting=QueryEmbeddingAccountingProfile(
                provider="openai",
                model=provider_settings.embedding.model,
                cost_policy=ProviderCostPolicy(
                    input_micro_usd_per_million_units=(
                        OPENAI_EMBEDDING_INPUT_MICRO_USD_PER_MILLION_TOKENS
                    ),
                    output_micro_usd_per_million_units=0,
                ),
            ),
        ),
        lexical_candidate_limit=settings.rag.retrieval.lexical_candidate_limit,
        query_embedding_provider=query_embedding_provider,
        dense_retriever=dense_retriever,
        generators=generators,
        evaluators=evaluators,
    )


def _build_query_providers(
    settings: ApiSettings,
    options: ApiCompositionOptions,
    resources: ExitStack,
    provider_operation_executor: ExecuteProviderOperationService | None,
    *,
    answer_factory: Callable[..., RuntimeAnswerGenerator],
    citable_units_enabled: bool,
) -> _QueryProviders:
    """Select the acceptance, live, or lexical-only query provider configuration."""

    if settings.acceptance_dense_index_path is not None:
        providers = _build_acceptance_query_providers(
            settings,
            resources,
            _require(provider_operation_executor, "provider operation executor"),
        )
    elif settings.query_providers is not None:
        providers = _build_live_query_providers(
            settings,
            resources,
            _require(provider_operation_executor, "provider operation executor"),
            answer_factory=answer_factory,
            citable_units_enabled=citable_units_enabled,
        )
    else:
        return _QueryProviders()
    retrieval = providers.m1_query_retrieval
    if retrieval is not None and options.wrap_dense_retriever is not None:
        providers = replace(
            providers,
            m1_query_retrieval=replace(
                retrieval,
                dense_retriever=options.wrap_dense_retriever(retrieval.dense_retriever),
            ),
        )
    return providers


def _build_research_planning(
    providers: _QueryProviders,
    provider_operation_executor: ExecuteProviderOperationService,
    resources: ExitStack,
) -> tuple[AccountedQueryPlanner, AccountedLunaReranker, AccountedFollowUpRewriter]:
    """Wire accounted planning, reranking and chat rewriting for citable-unit research."""

    answer_generator = _require(
        providers.generators.get(ResearchModel.TERRA), "default answer generator"
    )
    query_planner = AccountedQueryPlanner(
        provider=OpenAIQueryPlanner(answer_generator.client, OPENAI_ANSWER_MODEL),
        executor=provider_operation_executor,
        model=OPENAI_ANSWER_MODEL,
        cost_policy=ProviderCostPolicy(
            input_micro_usd_per_million_units=OPENAI_ANSWER_INPUT_MICRO_USD_PER_MILLION_TOKENS,
            output_micro_usd_per_million_units=OPENAI_ANSWER_OUTPUT_MICRO_USD_PER_MILLION_TOKENS,
        ),
    )
    luna_generator = _require(
        providers.generators.get(ResearchModel.LUNA_6), "Luna answer generator"
    )
    luna_price = RESEARCH_MODEL_PRICES[ResearchModel.LUNA_6]
    luna_cost_policy = ProviderCostPolicy(
        input_micro_usd_per_million_units=luna_price.input_micro_usd_per_million_tokens,
        output_micro_usd_per_million_units=luna_price.output_micro_usd_per_million_tokens,
    )
    luna_adapter = OpenAILunaReranker(luna_generator.client, ResearchModel.LUNA_6)
    # Evaluation hooks can own mutable, ordered cost and attempt records.
    pool = None
    if (
        provider_operation_executor.admit_attempt is None
        and provider_operation_executor.observe_completion is None
    ):
        pool = resources.enter_context(
            ThreadPoolExecutor(max_workers=POINTWISE_CONCURRENCY, thread_name_prefix="luna-grade")
        )
    luna_reranker = AccountedLunaReranker(
        provider=luna_adapter,
        grade_provider=luna_adapter.grade,
        labeled_grade_provider=luna_adapter.grade_labeled,
        pointwise_pool=pool,
        executor=provider_operation_executor,
        model=ResearchModel.LUNA_6,
        cost_policy=luna_cost_policy,
    )
    rewriter = AccountedFollowUpRewriter(
        provider=OpenAIFollowUpRewriter(luna_generator.client),
        executor=provider_operation_executor,
        cost_policy=luna_cost_policy,
    )
    return query_planner, luna_reranker, rewriter


def _capture_dispatcher(
    sessions: SessionFactory,
    settings: QueueSettings,
    processing_profile: ProcessingProfile,
    identity_context_provider: IdentityContextProvider,
) -> DispatchCapturedProcessingService:
    return DispatchCapturedProcessingService(
        delivery_service=DrainOutboxService(
            unit_of_work_factory=create_outbox_delivery_unit_of_work_factory(
                sessions,
                maximum_processing_attempts=processing_profile.maximum_attempts,
            ),
            publisher=BoundedCeleryOutboxPublisher(
                QueueSettings(
                    runtime_location=settings.runtime_location,
                    redis_url=settings.redis_url,
                )
            ),
        ),
        identity_context_provider=identity_context_provider,
    )


def _assemble_api_container(
    settings: ApiSettings,
    options: ApiCompositionOptions,
    resources: ExitStack,
    sec: SecClientSettings | None,
) -> ApiContainer:

    processing_profile: ProcessingProfile = (
        M0_0_PROCESSING_PROFILE
        if settings.processing_profile == "m0-regression"
        else M1_PROCESSING_PROFILE
    )
    pdf_profile = (
        PDF_PROCESSING_PROFILE
        if processing_profile is M1_PROCESSING_PROFILE
        else processing_profile
    )
    database = _build_database_resources(settings, resources)
    queue_application = create_celery_app(settings)
    resources.callback(queue_application.close)
    identity_context_provider = FixedLocalIdentityContextProvider()
    processing_dispatcher = _capture_dispatcher(
        database.session_factory, settings, processing_profile, identity_context_provider
    )
    object_storage = _build_object_storage(settings, resources)
    operation_tracer = create_operation_tracer(
        service_name="investment-research-api",
        service_version=__version__,
        langsmith_api_key=settings.langsmith_api_key,
    )
    resources.callback(operation_tracer.close)
    readiness_probes: list[ReadinessProbe] = [
        PostgreSQLReadinessProbe(database.engine),
        CeleryBrokerReadinessProbe(queue_application),
    ]
    if object_storage.readiness_probe is not None:
        readiness_probes.append(object_storage.readiness_probe)
    provider_operation_executor: ExecuteProviderOperationService | None = None
    citable_units_enabled = settings.research_profile == "m1-5-citable-units"
    statement_evidence_limit = settings.rag.generation.statement_evidence_limit
    answer_factory = (
        partial(
            create_openai_citable_unit_answer_generator,
            statement_evidence_limit=statement_evidence_limit,
        )
        if citable_units_enabled
        else create_openai_answer_generator
    )
    if settings.acceptance_dense_index_path is not None or settings.query_providers is not None:
        provider_operation_executor = _build_provider_operation_executor(
            session_factory=database.session_factory,
            tracer=operation_tracer,
            monthly_budget_micro_usd=_require(
                settings.provider_monthly_budget_micro_usd, "provider monthly budget"
            ),
            reranking_quota=(
                RerankingRequestQuotaPolicy(
                    monthly_request_limit=settings.rag.retrieval.luna_monthly_request_limit
                )
                if settings.query_providers is not None and citable_units_enabled
                else None
            ),
            api_options=options,
        )
    providers = _build_query_providers(
        settings,
        options,
        resources,
        provider_operation_executor,
        answer_factory=answer_factory,
        citable_units_enabled=citable_units_enabled,
    )
    m1_query_retrieval = providers.m1_query_retrieval
    generators = providers.generators
    evaluators = providers.evaluators
    page_expansion = citable_units_enabled and options.page_expansion
    table_headings = page_expansion and options.table_headings
    image_evidence = page_expansion and options.image_evidence
    cited_images = StoredCitedImageReader(database.session_factory, object_storage.adapter)
    query_planner = None
    luna_reranker = None
    follow_up_rewriter = None
    if settings.query_providers is not None and citable_units_enabled:
        query_planner, luna_reranker, follow_up_rewriter = _build_research_planning(
            providers,
            _require(provider_operation_executor, "provider operation executor"),
            resources,
        )
    lexical_strategy = options.lexical_strategy or (
        "weighted_or"
        if m1_query_retrieval is not None
        and isinstance(m1_query_retrieval.selection_profile, RrfSelectionProfile)
        else "websearch"
    )
    company_reader = PostgresCompanyPriorityReader(database.session_factory)
    company_search = options.company_search
    if company_search is None:
        company_search = COMPANY_SEARCH_LIMIT if settings.company_search else 0
    html = settings.sec is not None and settings.sec.permits_html(settings)
    retrieve_research_service = RetrieveResearchService(
        unit_of_work_factory=create_research_retrieval_unit_of_work_factory(
            database.session_factory,
            lexical_strategy=lexical_strategy,
            include_sec_html=settings.sec is not None
            and settings.sec.permits_html_research(settings),
        ),
        search_profile=LexicalSearchProfile(
            lexical_config_version=processing_profile.lexical_config_version,
            candidate_limit=providers.lexical_candidate_limit,
        ),
        m1_query_retrieval=m1_query_retrieval,
        query_planner=query_planner,
        luna_reranker=luna_reranker,
        company_priority=company_reader if options.company_priority else None,
        expand_text_neighbors=citable_units_enabled and options.text_neighbors,
        expand_page_context=page_expansion,
        report_scope=options.report_scope,
        company_search=company_search,
        company_search_reader=company_reader,
        passage_labels=options.passage_labels,
        table_headings=table_headings,
        cited_images=cited_images if image_evidence else None,
        tracer=operation_tracer,
    )
    answers = build_answer_services(
        settings=settings,
        session_factory=database.session_factory,
        company_reader=company_reader,
        operation_tracer=operation_tracer,
        provider_operation_executor=provider_operation_executor,
        generators=generators,
        evaluators=evaluators,
        citable_units_enabled=citable_units_enabled,
        table_pairs=table_headings,
        image_evidence=image_evidence,
    )
    open_original_service = OpenOriginalService(
        object_storage=object_storage.adapter,
        unit_of_work_factory=create_document_read_unit_of_work_factory(database.session_factory),
    )
    sec_services = None
    if sec is not None:
        if settings.processing_profile != "m1":
            raise ValueError("SEC endpoints require the M1 profile")
        redis = resources.enter_context(open_sec_redis(settings))
        reader = SecHttpClient(sec, redis=redis)
        sec_services = SecApiServices(
            groups=SecGroupReader(database.session_factory),
            companies=SecCompanyService(reader),
            filings=SecFilingService(reader, continuations=RedisSecContinuations(redis)),
            confirmation=ConfirmSecImportService(
                create_sec_admission_factory(database.session_factory)
            ),
            imports=SecImportStatusService(PostgresSecImportMonitor(database.session_factory)),
            delivery=(
                None
                if settings.sec is not None and settings.sec.mode == "browse"
                else SecDeliverySignal(
                    redis,
                    sec,
                    settings.max_upload_bytes,
                    html=html,
                )
            ),
        )
    resolve_evidence_span_service = ResolveEvidenceSpanService(
        create_evidence_read_unit_of_work_factory(database.session_factory)
    )
    # Stored citations from images stay readable, also after image evidence is switched off.
    request_page_view_service = RequestPageViewService(
        resolve_evidence_span_service, images=cited_images
    )
    if settings.pdf_page_view:
        request_page_view_service = replace(
            request_page_view_service,
            store=RedisPageViewStore(resources.enter_context(open_page_view_redis(settings))),
            dispatcher=CeleryPageViewDispatcher(queue_application),
        )
    return ApiContainer(
        sec=sec_services,
        _resources=resources,
        settings=settings,
        identity_context_provider=identity_context_provider,
        database_engine=database.engine,
        session_factory=database.session_factory,
        readiness_probe=CompositeReadinessProbe(tuple(readiness_probes)),
        object_storage=object_storage.adapter,
        queue_application=queue_application,
        query_embedding_provider=providers.query_embedding_provider,
        dense_retriever=providers.dense_retriever,
        answer_generator_provider=generators.get(ResearchModel.TERRA),
        statement_support_provider=evaluators.get(ResearchModel.TERRA),
        luna_answer_generator_provider=generators.get(ResearchModel.LUNA_6),
        luna_statement_support_provider=evaluators.get(ResearchModel.LUNA_6),
        legacy_luna_answer_generator_provider=generators.get(ResearchModel.LUNA),
        legacy_luna_statement_support_provider=evaluators.get(ResearchModel.LUNA),
        sol_answer_generator_provider=generators.get(ResearchModel.SOL),
        sol_statement_support_provider=evaluators.get(ResearchModel.SOL),
        acceptance_dense_index=providers.acceptance_dense_index,
        operation_tracer=operation_tracer,
        provider_operation_executor=provider_operation_executor,
        processing_dispatcher=processing_dispatcher,
        capture_document_service=CaptureDocumentService(
            object_storage=object_storage.adapter,
            unit_of_work_factory=create_capture_unit_of_work_factory(database.session_factory),
            max_upload_bytes=settings.max_upload_bytes,
            processing_dispatcher=processing_dispatcher,
            processing_profile=processing_profile,
            pdf_profile=pdf_profile,
        ),
        open_original_service=open_original_service,
        document_company_service=create_document_company_service(database.session_factory),
        company_service=CompanyService(
            write_unit_of_work_factory=create_company_write_unit_of_work_factory(
                database.session_factory
            ),
            read_unit_of_work_factory=create_company_read_unit_of_work_factory(
                database.session_factory
            ),
        ),
        source_attribution_writer=PostgresDocumentSourceAttributionWriter(database.session_factory),
        document_category_writer=PostgresDocumentCategoryWriter(database.session_factory),
        document_name_writer=PostgresDocumentNameWriter(database.session_factory),
        unused_company_store=PostgresUnusedCompanies(database.session_factory),
        list_documents_service=ListDocumentsService(
            catalog=PostgresDocumentCatalogReader(
                database.session_factory,
                include_sec_html=html,
                profile=processing_profile,
                pdf_profile=pdf_profile,
                review_notices=bool(settings.sec and settings.sec.review_notices),
            ),
        ),
        search_archive_service=SearchArchiveService(
            reader=(MixedArchiveSearchReader if html else PostgresArchiveSearchReader)(
                database.session_factory
            ),
            lexical_config_version=processing_profile.lexical_config_version,
            semantic=(
                ArchiveSemanticRetrieval(
                    embedding=AccountedQueryEmbedding(
                        provider=m1_query_retrieval.embedding_provider,
                        executor=m1_query_retrieval.provider_operation_executor,
                        accounting=m1_query_retrieval.embedding_accounting,
                    ),
                    retriever=m1_query_retrieval.dense_retriever,
                    profile=m1_query_retrieval.dense_profile,
                )
                if m1_query_retrieval is not None
                else None
            ),
            image_text=(
                SearchImageTextService(PostgresImageTextSearch(database.session_factory))
                if settings.pdf_image_text
                else None
            ),
        ),
        submit_document_deletion_service=SubmitDocumentDeletionService(
            request_service=RequestDocumentDeletionService(
                create_document_deletion_unit_of_work_factory(database.session_factory)
            ),
            dispatcher=CeleryDocumentPurgeDispatcher(queue_application),
        ),
        get_document_deletion_service=GetDocumentDeletionService(
            create_document_deletion_unit_of_work_factory(database.session_factory)
        ),
        processing_recovery=PostgresProcessingRecovery(
            database.session_factory,
            enabled=settings.processing_profile == "m1",
            include_sec_html=html,
            review_sec_notices=bool(settings.sec and settings.sec.review_notices),
            pdf_profile=pdf_profile if settings.processing_profile == "m1" else None,
        ),
        get_processing_run_service=GetProcessingRunService(
            unit_of_work_factory=create_processing_read_unit_of_work_factory(
                database.session_factory
            ),
        ),
        retrieve_research_service=retrieve_research_service,
        generate_validated_answer_service=answers.default,
        answer_research_request_service=AnswerResearchRequestService(
            retrieval_service=retrieve_research_service,
            generation_service=answers.default,
            model_services=answers.by_model,
            tracer=operation_tracer,
        ),
        research_usage_service=(
            ReadResearchUsageService(
                create_provider_operation_unit_of_work_factory(database.session_factory),
                windows=PostgresResearchTimings(database.session_factory),
            )
            if answers.by_model is not None
            else None
        ),
        resolve_evidence_span_service=resolve_evidence_span_service,
        request_page_view_service=request_page_view_service,
        manage_conversations_service=ManageConversationsService(
            create_conversation_unit_of_work_factory(database.session_factory)
        ),
        read_conversation_history_service=ReadConversationHistoryService(
            create_conversation_unit_of_work_factory(database.session_factory),
            # The ledger is canonical even without providers; empty means nothing was recorded.
            usage_reader=ReadResearchUsageService(
                create_provider_operation_unit_of_work_factory(database.session_factory),
                windows=PostgresResearchTimings(database.session_factory),
            ),
        ),
        company_mention_reader=company_reader,
        follow_up_rewriter=follow_up_rewriter,
    )


@dataclass(frozen=True, slots=True)
class SecWorkerOptions:
    """Explicit composition only until the deletion and activation gates pass."""

    client: SecClientSettings = field(repr=False)
    upload_limit: int


def _recorded_parser(service: HttpDocumentParser, run: ProcessingRun) -> HttpDocumentParser | None:
    """Address the same isolated service with the parser this run recorded."""

    if (run.parser_version, run.parser_config_version) not in RUNNABLE_PARSERS:
        return None
    return replace(
        service,
        parser_version=run.parser_version,
        parser_config_version=run.parser_config_version,
    )


def build_worker_container(
    settings: WorkerSettings,
    *,
    parser: DocumentParser | None = None,
    sec: SecWorkerOptions | None = None,
    document_embedding_cache: bool = False,
) -> WorkerContainer:
    """Wire document processing without constructing API-only services."""

    processing_profile: ProcessingProfile = (
        M0_0_PROCESSING_PROFILE
        if settings.processing_profile == "m0-regression"
        else M1_PROCESSING_PROFILE
    )
    pdf_profile = (
        PDF_PROCESSING_PROFILE
        if processing_profile is M1_PROCESSING_PROFILE
        else processing_profile
    )
    with _startup_resources() as resources:
        database = _build_database_resources(settings, resources)
        operation_tracer = create_operation_tracer(
            service_name="investment-research-worker",
            service_version=__version__,
        )
        resources.callback(operation_tracer.close)
        embedding_provider: OpenAIEmbeddingProvider | None = None
        dense_index_writer: PineconeDenseIndexWriter | None = None
        acceptance_dense_index: DeterministicSqliteDenseIndex | None = None
        provider_operation_executor: ExecuteProviderOperationService | None = None
        object_storage = _build_object_storage(settings, resources)
        open_original_service = OpenOriginalService(
            object_storage=object_storage.adapter,
            unit_of_work_factory=create_document_read_unit_of_work_factory(
                database.session_factory
            ),
        )
        identity_context_provider = FixedLocalIdentityContextProvider()
        active_parser = parser or HttpDocumentParser(
            endpoint_url=settings.require_parser_endpoint_url(),
            parser_version=processing_profile.parser_version,
            parser_config_version=processing_profile.parser_config_version,
            timeout_seconds=settings.processing_timeout_seconds,
            max_request_bytes=settings.max_parser_request_bytes,
        )
        index_active_chunks_service: IndexActiveChunksService | None = None
        index_processing_run_service: IndexProcessingRunService | None = None
        if settings.processing_profile == "m1":
            provider_operation_executor = _build_provider_operation_executor(
                session_factory=database.session_factory,
                tracer=operation_tracer,
                monthly_budget_micro_usd=settings.require_m1_processing_configuration(),
            )
            active_embedding_provider: EmbeddingProvider
            active_dense_index_writer: DenseIndexWriter
            embedding_accounting: DocumentEmbeddingAccountingProfile
            if settings.acceptance_dense_index_path is not None:
                acceptance_dense_index = DeterministicSqliteDenseIndex(
                    settings.require_acceptance_dense_index_path()
                )
                resources.callback(acceptance_dense_index.close)
                active_embedding_provider = create_m1_acceptance_embedding_provider()
                active_dense_index_writer = acceptance_dense_index
                embedding_accounting = DocumentEmbeddingAccountingProfile(
                    provider="deterministic",
                    model="deterministic-m1-acceptance-embedding-v1",
                    cost_policy=ProviderCostPolicy(
                        input_micro_usd_per_million_units=0,
                        output_micro_usd_per_million_units=0,
                    ),
                )
            else:
                provider_settings = settings.require_indexing_providers()
                embedding_provider = create_openai_embedding_provider(
                    api_key=provider_settings.embedding.api_key.get_secret_value(),
                    embedding_config_version=provider_settings.embedding.config_version,
                    model=provider_settings.embedding.model,
                    dimensions=provider_settings.embedding.dimensions,
                    operation_timeout_seconds=provider_settings.embedding.timeout_seconds,
                )
                resources.callback(embedding_provider.close)
                dense_index_writer = create_pinecone_dense_index_writer(
                    api_key=provider_settings.pinecone.api_key.get_secret_value(),
                    index_host=provider_settings.pinecone.index_host,
                    operation_timeout_seconds=provider_settings.pinecone.operation_timeout_seconds,
                )
                resources.callback(dense_index_writer.close)
                active_embedding_provider = embedding_provider
                active_dense_index_writer = dense_index_writer
                embedding_accounting = DocumentEmbeddingAccountingProfile(
                    provider="openai",
                    model=provider_settings.embedding.model,
                    cost_policy=ProviderCostPolicy(
                        input_micro_usd_per_million_units=(
                            OPENAI_EMBEDDING_INPUT_MICRO_USD_PER_MILLION_TOKENS
                        ),
                        output_micro_usd_per_million_units=0,
                    ),
                )
            index_active_chunks_service = IndexActiveChunksService(
                embedding_provider=active_embedding_provider,
                dense_index_writer=active_dense_index_writer,
                provider_operation_executor=provider_operation_executor,
                embedding_accounting=embedding_accounting,
                embedding_cache=(
                    PostgresDocumentEmbeddingCache(database.session_factory)
                    if document_embedding_cache and embedding_provider is not None
                    else None
                ),
            )
            index_processing_run_service = IndexProcessingRunService(
                indexing_service=index_active_chunks_service,
                unit_of_work_factory=create_processing_unit_of_work_factory(
                    database.session_factory
                ),
                profile=processing_profile,
            )
        notice_review = None
        if settings.sec_notice_key is not None:
            if provider_operation_executor is None:
                raise ValueError("SEC notice review requires a budget")
            client = create_notice_client(settings.sec_notice_key.get_secret_value())
            resources.callback(client.close)
            notice_review = AccountedNoticeReview(client, provider_operation_executor)
        html_parser = None
        extraction = None
        if settings.sec is not None and settings.sec.permits_html(settings):
            if sec is None or not isinstance(active_parser, HttpDocumentParser):
                raise ValueError("SEC HTML requires the isolated parser and filing executor")
            html_parser = active_parser
            extraction = SecHtmlExtractionService(
                database.session_factory,
                object_storage.adapter,
                html_parser,
                max_bytes=min(sec.upload_limit, settings.max_parser_request_bytes),
                max_characters=settings.max_extracted_characters,
                review=notice_review,
            )
        process_document_service = ProcessDocumentService(
            html_processor=partial(process_claimed_html, extraction) if extraction else None,
            parser=active_parser,
            parser_for_run=(
                partial(_recorded_parser, active_parser)
                if isinstance(active_parser, HttpDocumentParser)
                else None
            ),
            original_provider=open_original_service,
            unit_of_work_factory=create_processing_unit_of_work_factory(database.session_factory),
            parser_limits=ParserLimits(
                max_pages=settings.max_pdf_pages,
                max_extracted_characters=settings.max_extracted_characters,
            ),
            profile=processing_profile,
        )
        vector_purger = (
            acceptance_dense_index if acceptance_dense_index is not None else dense_index_writer
        )
        purge_document_service = PurgeDocumentService(
            unit_of_work_factory=create_document_deletion_unit_of_work_factory(
                database.session_factory
            ),
            originals=object_storage.purger,
            vectors=vector_purger,
        )
        sec_executor = None
        sec_delivery = None
        if sec is not None:
            if settings.processing_profile != "m1" or sec.upload_limit <= 0:
                raise ValueError("SEC imports require M1 and a positive upload limit")
            redis = resources.enter_context(open_sec_redis(settings))
            sec_delivery = SecDeliverySignal(
                redis, sec.client, sec.upload_limit, html=html_parser is not None
            )
            downloader = SecOriginalDownloader(sec.client, redis=redis)
            sessions = database.session_factory
            archive = CaptureDocumentService(
                object_storage=object_storage.adapter,
                unit_of_work_factory=create_capture_unit_of_work_factory(sessions),
                max_upload_bytes=sec.upload_limit,
                processing_dispatcher=_capture_dispatcher(
                    sessions, settings, processing_profile, identity_context_provider
                ),
                processing_profile=processing_profile,
                pdf_profile=pdf_profile,
                review_sec_notices=bool(settings.sec and settings.sec.review_notices),
            )
            sec_executor = ExecuteSecFilingService(
                PostgresFilingExecution(sessions),
                SecFilingService(SecHttpClient(sec.client, redis=redis)),
                SecSourceReservations(
                    sessions, SecDownloadLimits(sec.upload_limit, settings.max_parser_request_bytes)
                ),
                SecArchiveCapture(
                    sessions,
                    downloader,
                    archive,
                    stager=downloader if html_parser is not None else None,
                    admitter=html_parser,
                    character_limit=settings.max_extracted_characters,
                ),
                allow_html=html_parser is not None,
            )
        render_page_view_service = None
        if settings.pdf_page_view:
            if not isinstance(active_parser, HttpDocumentParser):
                raise ValueError("PDF page views require the isolated parser")
            render_page_view_service = RenderPageViewService(
                identity_context_provider=identity_context_provider,
                unit_of_work_factory=create_evidence_read_unit_of_work_factory(
                    database.session_factory
                ),
                originals=open_original_service,
                renderer=active_parser,
                store=RedisPageViewStore(resources.enter_context(open_page_view_redis(settings))),
                max_pages=settings.max_pdf_pages,
            )
        read_image_text_service = None
        if settings.pdf_image_text:
            if not isinstance(active_parser, HttpDocumentParser) or not settings.ocr_endpoint_url:
                raise ValueError("PDF image text requires the isolated parser and OCR service")
            image_text_queue = create_celery_app(settings)
            resources.callback(image_text_queue.close)
            read_image_text_service = ReadImageTextService(
                identity_context_provider=identity_context_provider,
                store=PostgresImageTextStore(
                    database.session_factory,
                    object_storage.adapter if settings.pdf_image_evidence else None,
                ),
                originals=open_original_service,
                reader=DocumentImageReader(
                    source=active_parser,
                    reader=HttpImageReader(
                        settings.ocr_endpoint_url, timeout_seconds=OCR_REQUEST_TIMEOUT_SECONDS
                    ),
                    max_pdf_pages=settings.max_pdf_pages,
                ),
                dispatcher=CeleryImageTextDispatcher(image_text_queue),
            )
        return WorkerContainer(
            render_page_view_service=render_page_view_service,
            read_image_text_service=read_image_text_service,
            remove_unused_vectors_service=(
                RemoveUnusedVectorsService(
                    identity_context_provider=identity_context_provider,
                    store=PostgresUnusedVectorStore(database.session_factory),
                    vectors=vector_purger,
                )
                if vector_purger is not None
                else None
            ),
            sec_executor=sec_executor,
            sec_delivery=sec_delivery,
            _resources=resources,
            settings=settings,
            identity_context_provider=identity_context_provider,
            database_engine=database.engine,
            session_factory=database.session_factory,
            object_storage=object_storage.adapter,
            embedding_provider=embedding_provider,
            dense_index_writer=dense_index_writer,
            acceptance_dense_index=acceptance_dense_index,
            operation_tracer=operation_tracer,
            provider_operation_executor=provider_operation_executor,
            open_original_service=open_original_service,
            process_document_service=process_document_service,
            index_active_chunks_service=index_active_chunks_service,
            index_processing_run_service=index_processing_run_service,
            execute_processing_job_service=ExecuteProcessingJobService(
                processing_service=process_document_service,
                indexing_service=index_processing_run_service,
                identity_context_provider=identity_context_provider,
            ),
            purge_document_service=purge_document_service,
            execute_document_purge_job_service=ExecuteDocumentPurgeJobService(
                purge_service=purge_document_service,
                identity_context_provider=identity_context_provider,
            ),
            execute_outbox_repair_service=ExecuteOutboxRepairService(
                repair_service=RepairOutboxService(
                    unit_of_work_factory=create_outbox_delivery_unit_of_work_factory(
                        database.session_factory,
                        maximum_processing_attempts=processing_profile.maximum_attempts,
                        enable_purge_repair=True,
                        enable_sec_delivery=sec_executor is not None,
                    ),
                    publisher=BoundedCeleryOutboxPublisher(
                        QueueSettings(
                            runtime_location=settings.runtime_location,
                            redis_url=settings.redis_url,
                        )
                    ),
                    maximum_attempts=processing_profile.maximum_attempts,
                ),
                identity_context_provider=identity_context_provider,
            ),
        )
