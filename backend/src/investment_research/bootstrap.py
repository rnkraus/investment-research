"""Process-specific composition roots for application services and adapters."""

from contextlib import ExitStack
from dataclasses import dataclass, replace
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
from investment_research.infrastructure.database.document_source_attribution import (
    PostgresDocumentSourceAttributionWriter,
)
from investment_research.infrastructure.database.metadata import get_model_metadata
from investment_research.infrastructure.database.outbox_unit_of_work import (
    create_outbox_delivery_unit_of_work_factory,
)
from investment_research.infrastructure.database.session import (
    SessionFactory,
    create_database_engine,
    create_session_factory,
)
from investment_research.infrastructure.database.unit_of_work import (
    create_capture_unit_of_work_factory,
    create_document_read_unit_of_work_factory,
    create_evidence_read_unit_of_work_factory,
    create_processing_read_unit_of_work_factory,
    create_processing_unit_of_work_factory,
    create_provider_operation_unit_of_work_factory,
    create_research_retrieval_unit_of_work_factory,
)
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
from investment_research.infrastructure.generation.openai_luna_reranker import OpenAILunaReranker
from investment_research.infrastructure.generation.openai_query_planner import OpenAIQueryPlanner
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
from investment_research.infrastructure.parsing.client import HttpDocumentParser
from investment_research.infrastructure.queue.celery import (
    CeleryBrokerReadinessProbe,
    CeleryDocumentPurgeDispatcher,
    create_celery_app,
)
from investment_research.infrastructure.queue.outbox import BoundedCeleryOutboxPublisher
from investment_research.infrastructure.search.company_priority import PostgresCompanyPriorityReader
from investment_research.infrastructure.search.deterministic_index import (
    DeterministicSqliteDenseIndex,
)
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
from investment_research.modules.companies.application import CompanyService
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
from investment_research.modules.documents.ports import DocumentCategoryWriter, ObjectStorage
from investment_research.modules.documents.source_attribution import DocumentSourceAttributionWriter
from investment_research.modules.evidence.application import ResolveEvidenceSpanService
from investment_research.modules.identity.application import (
    FixedLocalIdentityContextProvider,
    IdentityContextProvider,
)
from investment_research.modules.operations.application import (
    ExecuteProviderOperationService,
    FinalizeProviderOperationService,
    ProviderBudgetPolicy,
    ProviderCostPolicy,
    RerankingRequestQuotaPolicy,
    ReserveProviderOperationService,
)
from investment_research.modules.processing.application import (
    M0_0_PROCESSING_PROFILE,
    M1_PROCESSING_PROFILE,
    ExecuteProcessingJobService,
    GetProcessingRunService,
    ProcessDocumentService,
    ProcessingProfile,
)
from investment_research.modules.processing.contracts import ParserLimits
from investment_research.modules.processing.indexing import IndexProcessingRunService
from investment_research.modules.processing.ports import DocumentParser, ProcessingDispatcher
from investment_research.modules.research.application import (
    AnswerResearchRequestService,
    GenerateValidatedAnswerService,
    M1QueryRetrievalDependencies,
    QueryEmbeddingAccountingProfile,
    RetrieveResearchService,
)
from investment_research.modules.research.contracts import (
    ResearchModel,
)
from investment_research.modules.research.luna_reranking import AccountedLunaReranker
from investment_research.modules.research.query_planning import AccountedQueryPlanner
from investment_research.modules.search.archive import (
    ArchiveSemanticRetrieval,
    SearchArchiveService,
)
from investment_research.modules.search.contracts import (
    M1_LANE_CANDIDATE_LIMIT,
    DenseRetrievalProfile,
    LexicalSearchProfile,
    M1SelectionProfile,
)
from investment_research.modules.search.fusion_contracts import RrfSelectionProfile
from investment_research.modules.search.indexing import (
    DocumentEmbeddingAccountingProfile,
    IndexActiveChunksService,
)
from investment_research.modules.search.ports import (
    DenseIndexWriter,
    EmbeddingProvider,
)
from investment_research.modules.search.query_embedding import AccountedQueryEmbedding
from investment_research.settings import (
    ApiSettings,
    DatabaseSettings,
    ObjectStorageSettings,
    QueueSettings,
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


def _build_database_resources(settings: DatabaseSettings) -> _DatabaseResources:
    """Create database resources shared by one process's application services."""

    get_model_metadata()
    engine = create_database_engine(settings)
    return _DatabaseResources(
        engine=engine,
        session_factory=create_session_factory(engine),
    )


def _build_object_storage(settings: ObjectStorageSettings) -> _ObjectStorageResources:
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
    storage = S3ObjectStorage(client=client, bucket=s3.bucket)
    return _ObjectStorageResources(
        adapter=storage,
        purger=storage,
        readiness_probe=S3ObjectStorageReadinessProbe(client=client, bucket=s3.bucket),
    )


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
    source_attribution_writer: DocumentSourceAttributionWriter
    list_documents_service: ListDocumentsService
    search_archive_service: SearchArchiveService
    company_service: CompanyService
    document_company_service: DocumentCompanyService
    submit_document_deletion_service: SubmitDocumentDeletionService
    get_document_deletion_service: GetDocumentDeletionService
    get_processing_run_service: GetProcessingRunService
    retrieve_research_service: RetrieveResearchService
    generate_validated_answer_service: GenerateValidatedAnswerService
    answer_research_request_service: AnswerResearchRequestService
    resolve_evidence_span_service: ResolveEvidenceSpanService

    def close(self) -> None:
        """Release process-wide resources owned by the API container."""

        with ExitStack() as stack:
            stack.callback(self.database_engine.dispose)
            stack.callback(self.operation_tracer.close)
            stack.callback(self.queue_application.close)
            for resource in (
                self.query_embedding_provider,
                self.dense_retriever,
                self.answer_generator_provider,
                self.statement_support_provider,
                self.luna_answer_generator_provider,
                self.luna_statement_support_provider,
                self.legacy_luna_answer_generator_provider,
                self.legacy_luna_statement_support_provider,
                self.sol_answer_generator_provider,
                self.sol_statement_support_provider,
                self.acceptance_dense_index,
            ):
                if resource is not None:
                    stack.callback(resource.close)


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

    def close(self) -> None:
        """Release process-wide resources owned by the worker container."""

        try:
            if self.acceptance_dense_index is not None:
                self.acceptance_dense_index.close()
        finally:
            try:
                if self.dense_index_writer is not None:
                    self.dense_index_writer.close()
            finally:
                try:
                    if self.embedding_provider is not None:
                        self.embedding_provider.close()
                finally:
                    try:
                        self.operation_tracer.close()
                    finally:
                        self.database_engine.dispose()


def build_api_container(
    settings: ApiSettings, *, options: ApiCompositionOptions | None = None
) -> ApiContainer:
    """Wire API application services without constructing parser execution."""

    options = options or ApiCompositionOptions()

    processing_profile: ProcessingProfile = (
        M0_0_PROCESSING_PROFILE
        if settings.processing_profile == "m0-regression"
        else M1_PROCESSING_PROFILE
    )
    queue_application = create_celery_app(settings)
    database = _build_database_resources(settings)
    identity_context_provider = FixedLocalIdentityContextProvider()
    processing_dispatcher = DispatchCapturedProcessingService(
        delivery_service=DrainOutboxService(
            unit_of_work_factory=create_outbox_delivery_unit_of_work_factory(
                database.session_factory,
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
    object_storage = _build_object_storage(settings)
    operation_tracer = create_operation_tracer(
        service_name="investment-research-api",
        service_version=__version__,
        langsmith_api_key=settings.langsmith_api_key,
    )
    readiness_probes: list[ReadinessProbe] = [
        PostgreSQLReadinessProbe(database.engine),
        CeleryBrokerReadinessProbe(queue_application),
    ]
    if object_storage.readiness_probe is not None:
        readiness_probes.append(object_storage.readiness_probe)
    query_embedding_provider: OpenAIEmbeddingProvider | None = None
    dense_retriever: PineconeDenseRetriever | None = None
    answer_generator_provider: RuntimeAnswerGenerator | None = None
    statement_support_provider: OpenAIStatementSupportEvaluator | None = None
    luna_answer_generator_provider: RuntimeAnswerGenerator | None = None
    generators: dict[ResearchModel, RuntimeAnswerGenerator] = {}
    evaluators: dict[ResearchModel, OpenAIStatementSupportEvaluator] = {}
    acceptance_dense_index: DeterministicSqliteDenseIndex | None = None
    provider_operation_executor: ExecuteProviderOperationService | None = None
    m1_query_retrieval: M1QueryRetrievalDependencies | None = None
    lexical_candidate_limit = 10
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
    if settings.acceptance_dense_index_path is not None:
        monthly_budget = settings.provider_monthly_budget_micro_usd
        assert monthly_budget is not None
        provider_operation_unit_of_work_factory = create_provider_operation_unit_of_work_factory(
            database.session_factory
        )
        provider_operation_executor = ExecuteProviderOperationService(
            reservation_service=ReserveProviderOperationService(
                unit_of_work_factory=provider_operation_unit_of_work_factory,
                budget_policy=ProviderBudgetPolicy(
                    monthly_limit_micro_usd=monthly_budget,
                ),
            ),
            finalization_service=FinalizeProviderOperationService(
                unit_of_work_factory=provider_operation_unit_of_work_factory,
            ),
            tracer=operation_tracer,
        )
        try:
            acceptance_dense_index = DeterministicSqliteDenseIndex(
                settings.require_acceptance_dense_index_path()
            )
        except Exception:
            try:
                queue_application.close()
            finally:
                try:
                    operation_tracer.close()
                finally:
                    database.engine.dispose()
            raise
        acceptance_embedding_provider = create_m1_acceptance_embedding_provider()
        lexical_candidate_limit = M1_LANE_CANDIDATE_LIMIT
        m1_query_retrieval = M1QueryRetrievalDependencies(
            embedding_provider=acceptance_embedding_provider,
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
        )
    elif settings.query_providers is not None:
        provider_settings = settings.require_query_providers()
        generation_settings = settings.require_generation_provider()
        monthly_budget = settings.provider_monthly_budget_micro_usd
        assert monthly_budget is not None
        provider_operation_unit_of_work_factory = create_provider_operation_unit_of_work_factory(
            database.session_factory
        )
        provider_operation_executor = ExecuteProviderOperationService(
            reservation_service=ReserveProviderOperationService(
                unit_of_work_factory=provider_operation_unit_of_work_factory,
                budget_policy=ProviderBudgetPolicy(
                    monthly_limit_micro_usd=monthly_budget,
                ),
                reranking_quota_policy=(
                    RerankingRequestQuotaPolicy(monthly_request_limit=500)
                    if citable_units_enabled
                    else None
                ),
            ),
            finalization_service=FinalizeProviderOperationService(
                unit_of_work_factory=provider_operation_unit_of_work_factory,
            ),
            tracer=operation_tracer,
        )
        try:
            query_embedding_provider = create_openai_embedding_provider(
                api_key=provider_settings.embedding.api_key.get_secret_value(),
                embedding_config_version=provider_settings.embedding.config_version,
                model=provider_settings.embedding.model,
                dimensions=provider_settings.embedding.dimensions,
                operation_timeout_seconds=provider_settings.embedding.timeout_seconds,
            )
            dense_retriever = create_pinecone_dense_retriever(
                api_key=provider_settings.pinecone.api_key.get_secret_value(),
                index_host=provider_settings.pinecone.index_host,
                operation_timeout_seconds=(provider_settings.pinecone.operation_timeout_seconds),
            )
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
        except Exception:
            with ExitStack() as stack:
                stack.callback(database.engine.dispose)
                stack.callback(operation_tracer.close)
                stack.callback(queue_application.close)
                for resource in (
                    query_embedding_provider,
                    dense_retriever,
                    *generators.values(),
                    *evaluators.values(),
                ):
                    if resource is not None:
                        stack.callback(resource.close)
            raise
        answer_generator_provider = generators[ResearchModel.TERRA]
        statement_support_provider = evaluators[ResearchModel.TERRA]
        luna_answer_generator_provider = generators[ResearchModel.LUNA_6]
        lexical_candidate_limit = settings.rag.retrieval.lexical_candidate_limit
        m1_query_retrieval = M1QueryRetrievalDependencies(
            embedding_provider=query_embedding_provider,
            dense_retriever=dense_retriever,
            dense_profile=DenseRetrievalProfile(
                embedding_config_version=provider_settings.embedding.config_version,
                dense_index_config_version=provider_settings.pinecone.config_version,
                candidate_limit=settings.rag.retrieval.dense_candidate_limit,
            ),
            selection_profile=(
                RrfSelectionProfile(
                    context_chunk_limit=settings.rag.context.chunk_limit,
                    context_character_limit=settings.rag.context.character_limit,
                )
                if citable_units_enabled
                else M1SelectionProfile(
                    context_chunk_limit=settings.rag.context.chunk_limit,
                    context_character_limit=settings.rag.context.character_limit,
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
        )
    if m1_query_retrieval is not None:
        assert provider_operation_executor is not None
        provider_operation_executor = replace(
            provider_operation_executor,
            admit_attempt=options.admit_provider_attempt,
            observe_completion=options.observe_provider_completion,
        )
        m1_query_retrieval = replace(
            m1_query_retrieval,
            provider_operation_executor=provider_operation_executor,
            dense_retriever=(
                options.wrap_dense_retriever(m1_query_retrieval.dense_retriever)
                if options.wrap_dense_retriever is not None
                else m1_query_retrieval.dense_retriever
            ),
        )
    query_planner = None
    luna_reranker = None
    if settings.query_providers is not None and citable_units_enabled:
        assert answer_generator_provider is not None
        assert provider_operation_executor is not None
        query_planner = AccountedQueryPlanner(
            provider=OpenAIQueryPlanner(answer_generator_provider.client, OPENAI_ANSWER_MODEL),
            executor=provider_operation_executor,
            model=OPENAI_ANSWER_MODEL,
            cost_policy=ProviderCostPolicy(
                input_micro_usd_per_million_units=OPENAI_ANSWER_INPUT_MICRO_USD_PER_MILLION_TOKENS,
                output_micro_usd_per_million_units=OPENAI_ANSWER_OUTPUT_MICRO_USD_PER_MILLION_TOKENS,
            ),
        )
        assert luna_answer_generator_provider is not None
        luna_price = RESEARCH_MODEL_PRICES[ResearchModel.LUNA_6]
        luna_reranker = AccountedLunaReranker(
            provider=OpenAILunaReranker(
                luna_answer_generator_provider.client, ResearchModel.LUNA_6
            ),
            executor=provider_operation_executor,
            model=ResearchModel.LUNA_6,
            cost_policy=ProviderCostPolicy(
                input_micro_usd_per_million_units=luna_price.input_micro_usd_per_million_tokens,
                output_micro_usd_per_million_units=luna_price.output_micro_usd_per_million_tokens,
            ),
        )
    lexical_strategy = options.lexical_strategy or (
        "weighted_or"
        if m1_query_retrieval is not None
        and isinstance(m1_query_retrieval.selection_profile, RrfSelectionProfile)
        else "websearch"
    )
    company_reader = PostgresCompanyPriorityReader(database.session_factory)
    retrieve_research_service = RetrieveResearchService(
        unit_of_work_factory=create_research_retrieval_unit_of_work_factory(
            database.session_factory, lexical_strategy=lexical_strategy
        ),
        search_profile=LexicalSearchProfile(
            lexical_config_version=processing_profile.lexical_config_version,
            candidate_limit=lexical_candidate_limit,
        ),
        m1_query_retrieval=m1_query_retrieval,
        query_planner=query_planner,
        luna_reranker=luna_reranker,
        company_priority=company_reader if options.company_priority else None,
        expand_text_neighbors=citable_units_enabled and options.text_neighbors,
        expand_page_context=citable_units_enabled and options.page_expansion,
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
    )
    open_original_service = OpenOriginalService(
        object_storage=object_storage.adapter,
        unit_of_work_factory=create_document_read_unit_of_work_factory(database.session_factory),
    )
    return ApiContainer(
        settings=settings,
        identity_context_provider=identity_context_provider,
        database_engine=database.engine,
        session_factory=database.session_factory,
        readiness_probe=CompositeReadinessProbe(tuple(readiness_probes)),
        object_storage=object_storage.adapter,
        queue_application=queue_application,
        query_embedding_provider=query_embedding_provider,
        dense_retriever=dense_retriever,
        answer_generator_provider=answer_generator_provider,
        statement_support_provider=statement_support_provider,
        luna_answer_generator_provider=luna_answer_generator_provider,
        luna_statement_support_provider=evaluators.get(ResearchModel.LUNA_6),
        legacy_luna_answer_generator_provider=generators.get(ResearchModel.LUNA),
        legacy_luna_statement_support_provider=evaluators.get(ResearchModel.LUNA),
        sol_answer_generator_provider=generators.get(ResearchModel.SOL),
        sol_statement_support_provider=evaluators.get(ResearchModel.SOL),
        acceptance_dense_index=acceptance_dense_index,
        operation_tracer=operation_tracer,
        provider_operation_executor=provider_operation_executor,
        processing_dispatcher=processing_dispatcher,
        capture_document_service=CaptureDocumentService(
            object_storage=object_storage.adapter,
            unit_of_work_factory=create_capture_unit_of_work_factory(database.session_factory),
            max_upload_bytes=settings.max_upload_bytes,
            processing_dispatcher=processing_dispatcher,
            processing_profile=processing_profile,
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
        list_documents_service=ListDocumentsService(
            catalog=PostgresDocumentCatalogReader(database.session_factory),
        ),
        search_archive_service=SearchArchiveService(
            reader=PostgresArchiveSearchReader(database.session_factory),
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
        resolve_evidence_span_service=ResolveEvidenceSpanService(
            create_evidence_read_unit_of_work_factory(database.session_factory)
        ),
    )


def build_worker_container(
    settings: WorkerSettings,
    *,
    parser: DocumentParser | None = None,
) -> WorkerContainer:
    """Wire document processing without constructing API-only services."""

    processing_profile: ProcessingProfile = (
        M0_0_PROCESSING_PROFILE
        if settings.processing_profile == "m0-regression"
        else M1_PROCESSING_PROFILE
    )
    database = _build_database_resources(settings)
    operation_tracer = create_operation_tracer(
        service_name="investment-research-worker",
        service_version=__version__,
    )
    embedding_provider: OpenAIEmbeddingProvider | None = None
    dense_index_writer: PineconeDenseIndexWriter | None = None
    acceptance_dense_index: DeterministicSqliteDenseIndex | None = None
    provider_operation_executor: ExecuteProviderOperationService | None = None
    try:
        object_storage = _build_object_storage(settings)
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
        process_document_service = ProcessDocumentService(
            parser=active_parser,
            original_provider=open_original_service,
            unit_of_work_factory=create_processing_unit_of_work_factory(database.session_factory),
            parser_limits=ParserLimits(
                max_pages=settings.max_pdf_pages,
                max_extracted_characters=settings.max_extracted_characters,
            ),
            profile=processing_profile,
        )
        index_active_chunks_service: IndexActiveChunksService | None = None
        index_processing_run_service: IndexProcessingRunService | None = None
        if settings.processing_profile == "m1":
            monthly_budget = settings.require_m1_processing_configuration()
            provider_operation_unit_of_work_factory = (
                create_provider_operation_unit_of_work_factory(database.session_factory)
            )
            provider_operation_executor = ExecuteProviderOperationService(
                reservation_service=ReserveProviderOperationService(
                    unit_of_work_factory=provider_operation_unit_of_work_factory,
                    budget_policy=ProviderBudgetPolicy(
                        monthly_limit_micro_usd=monthly_budget,
                    ),
                ),
                finalization_service=FinalizeProviderOperationService(
                    unit_of_work_factory=provider_operation_unit_of_work_factory,
                ),
                tracer=operation_tracer,
            )
            active_embedding_provider: EmbeddingProvider
            active_dense_index_writer: DenseIndexWriter
            embedding_accounting: DocumentEmbeddingAccountingProfile
            if settings.acceptance_dense_index_path is not None:
                acceptance_dense_index = DeterministicSqliteDenseIndex(
                    settings.require_acceptance_dense_index_path()
                )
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
                dense_index_writer = create_pinecone_dense_index_writer(
                    api_key=provider_settings.pinecone.api_key.get_secret_value(),
                    index_host=provider_settings.pinecone.index_host,
                    operation_timeout_seconds=provider_settings.pinecone.operation_timeout_seconds,
                )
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
            )
            index_processing_run_service = IndexProcessingRunService(
                indexing_service=index_active_chunks_service,
                unit_of_work_factory=create_processing_unit_of_work_factory(
                    database.session_factory
                ),
                profile=processing_profile,
            )
        purge_document_service = PurgeDocumentService(
            unit_of_work_factory=create_document_deletion_unit_of_work_factory(
                database.session_factory
            ),
            originals=object_storage.purger,
            vectors=acceptance_dense_index
            if acceptance_dense_index is not None
            else dense_index_writer,
        )
        return WorkerContainer(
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
    except Exception:
        try:
            if acceptance_dense_index is not None:
                acceptance_dense_index.close()
        finally:
            try:
                if dense_index_writer is not None:
                    dense_index_writer.close()
            finally:
                try:
                    if embedding_provider is not None:
                        embedding_provider.close()
                finally:
                    try:
                        operation_tracer.close()
                    finally:
                        database.engine.dispose()
        raise
