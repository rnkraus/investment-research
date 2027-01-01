"""Unit tests for application resource wiring and lifecycle ownership."""

import json
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, create_autospec
from uuid import UUID, uuid4

import pytest
from celery import Celery  # type: ignore[import-untyped]
from fastapi.testclient import TestClient
from pinecone.grpc import GrpcIndex
from pydantic import SecretStr
from sqlalchemy import Engine

from investment_research import answer_composition
from investment_research import bootstrap as bootstrap_module
from investment_research.bootstrap import (
    ApiContainer,
    WorkerContainer,
    build_api_container,
    build_worker_container,
)
from investment_research.composition_options import ApiCompositionOptions
from investment_research.infrastructure.database.document_catalog import (
    PostgresDocumentCatalogReader,
)
from investment_research.infrastructure.database.image_text import PostgresImageTextStore
from investment_research.infrastructure.database.outbox_unit_of_work import (
    create_outbox_delivery_unit_of_work_factory,
)
from investment_research.infrastructure.database.processing_retry import PostgresProcessingRecovery
from investment_research.infrastructure.database.unit_of_work import (
    create_answer_validation_unit_of_work_factory,
    create_citable_source_unit_of_work_factory,
    create_research_retrieval_unit_of_work_factory,
)
from investment_research.infrastructure.evidence.cited_images import StoredCitedImageReader
from investment_research.infrastructure.evidence.openai import (
    OPENAI_STATEMENT_SUPPORT_MAX_OUTPUT_TOKENS,
    OPENAI_STATEMENT_SUPPORT_MODEL,
    OPENAI_STATEMENT_SUPPORT_TIMEOUT_SECONDS,
    OpenAIStatementSupportEvaluator,
)
from investment_research.infrastructure.generation.openai import (
    OPENAI_ANSWER_ACCOUNTING_INPUT_OVERHEAD_UNITS,
    OPENAI_ANSWER_INPUT_MICRO_USD_PER_MILLION_TOKENS,
    OPENAI_ANSWER_MAX_OUTPUT_TOKENS,
    OPENAI_ANSWER_MODEL,
    OPENAI_ANSWER_TIMEOUT_SECONDS,
    OpenAIAnswerGenerator,
)
from investment_research.infrastructure.generation.openai_citable_units import (
    OpenAICitableUnitAnswerGenerator,
    citable_answer_profile,
)
from investment_research.infrastructure.health import (
    CompositeReadinessProbe,
    PostgreSQLReadinessProbe,
)
from investment_research.infrastructure.object_storage.local import LocalObjectStorage
from investment_research.infrastructure.object_storage.s3 import (
    S3ObjectStorage,
    S3ObjectStorageReadinessProbe,
)
from investment_research.infrastructure.openai_models import (
    RESEARCH_MODEL_PRICES,
    answer_config_version,
    support_config_version,
)
from investment_research.infrastructure.operations.opentelemetry import (
    OpenTelemetryOperationTracer,
)
from investment_research.infrastructure.parsing.client import HttpDocumentParser
from investment_research.infrastructure.queue.celery import (
    CeleryBrokerReadinessProbe,
)
from investment_research.infrastructure.queue.outbox import BoundedCeleryOutboxPublisher
from investment_research.infrastructure.search import pinecone as pinecone_module
from investment_research.infrastructure.search.deterministic_index import (
    DeterministicSqliteDenseIndex,
)
from investment_research.infrastructure.search.openai import OpenAIEmbeddingProvider
from investment_research.infrastructure.search.pinecone import (
    PineconeDenseIndexWriter,
    PineconeDenseRetriever,
)
from investment_research.main import create_app
from investment_research.modules.delivery.dispatch import DispatchCapturedProcessingService
from investment_research.modules.documents.application import (
    CaptureDocumentService,
    OpenOriginalService,
)
from investment_research.modules.documents.deletion import (
    ExecuteDocumentPurgeJobService,
    PurgeDocumentService,
)
from investment_research.modules.evidence.application import ResolveEvidenceSpanService
from investment_research.modules.evidence.contracts import (
    EvidenceValidationDecision,
    ValidationFinding,
)
from investment_research.modules.evidence.domain import ValidationRule
from investment_research.modules.evidence.support_context import (
    build_document_contextual_support_input,
)
from investment_research.modules.processing.application import (
    M0_0_PROCESSING_PROFILE,
    M1_PROCESSING_PROFILE,
    PDF_SEARCH_CONTEXT_PROFILE,
    ExecuteProcessingJobService,
    GetProcessingRunService,
    ProcessDocumentService,
    create_captured_processing_run,
)
from investment_research.modules.processing.html_periods import HTML_CONTEXT_VERSION
from investment_research.modules.processing.indexing import IndexProcessingRunService
from investment_research.modules.processing.pdf_table_pairs import TABLE_PAIR_VERSION
from investment_research.modules.research.application import (
    AnswerResearchRequestService,
    GenerateValidatedAnswerService,
    RetrieveResearchService,
)
from investment_research.modules.research.citable_generation import CitableGenerationInputBuilder
from investment_research.modules.research.contracts import (
    ResearchModel,
    UnvalidatedEvidenceReference,
    UnvalidatedGeneratedAnswer,
    UnvalidatedGeneratedStatement,
)
from investment_research.modules.research.domain import CoverageStatus
from investment_research.modules.search.contracts import M1_LANE_CANDIDATE_LIMIT, M1SelectionProfile
from investment_research.modules.search.fusion_contracts import RrfSelectionProfile
from investment_research.modules.search.indexing import IndexActiveChunksService
from investment_research.settings import ApiSettings, QueueSettings, WorkerSettings

LOCAL_DATABASE_URL = "postgresql+psycopg://test-user:test-password@127.0.0.1:5432/test-database"
LOCAL_REDIS_URL = "redis://:synthetic-secret@127.0.0.1:6379/0"


def indexing_provider_values() -> dict[str, object]:
    """Build complete synthetic M1 provider settings without making provider calls."""

    return {
        "embedding": {"api_key": "synthetic-openai-key"},
        "pinecone": {
            "api_key": "synthetic-pinecone-key",
            "index_host": "synthetic-index.example.svc.pinecone.io",
        },
    }


class UnusedS3Client:
    """Satisfy the narrow client protocol without allowing accidental network-like calls."""

    def __init__(self) -> None:
        self.close = Mock()

    def head_bucket(self, **kwargs: object) -> Mapping[str, object]:
        raise AssertionError("container construction must not probe S3")

    def put_object(self, **kwargs: object) -> Mapping[str, object]:
        raise AssertionError("container construction must not write to S3")

    def get_object(self, **kwargs: object) -> Mapping[str, object]:
        raise AssertionError("container construction must not read from S3")

    def delete_object(self, **kwargs: object) -> Mapping[str, object]:
        raise AssertionError("container construction must not delete from S3")


def assert_provider_budget(
    container: ApiContainer | WorkerContainer, *, reranking_limit: int | None = None
) -> None:
    executor = container.provider_operation_executor
    assert executor is not None
    assert executor.tracer is container.operation_tracer
    reservation = executor.reservation_service
    assert reservation.unit_of_work_factory is executor.finalization_service.unit_of_work_factory
    assert reservation.budget_policy.monthly_limit_micro_usd == (
        container.settings.provider_monthly_budget_micro_usd
    )
    quota = reservation.reranking_quota_policy
    assert (quota.monthly_request_limit if quota is not None else None) == reranking_limit
    if isinstance(container, WorkerContainer):
        assert executor.admit_attempt is None
        assert executor.observe_completion is None


def make_api_settings(object_storage_root: Path) -> ApiSettings:
    """Build deterministic API settings without opening a database connection."""

    return ApiSettings.model_validate(
        {
            "environment": "test",
            "database_url": LOCAL_DATABASE_URL,
            "redis_url": LOCAL_REDIS_URL,
            "object_storage_root": object_storage_root,
        }
    )


def make_worker_settings(object_storage_root: Path) -> WorkerSettings:
    """Build deterministic worker settings without opening a database connection."""

    return WorkerSettings.model_validate(
        {
            "environment": "test",
            "database_url": LOCAL_DATABASE_URL,
            "object_storage_root": object_storage_root,
            "parser_endpoint_url": "http://127.0.0.1:8100",
            "provider_monthly_budget_micro_usd": 5_000_000,
            "indexing_providers": indexing_provider_values(),
        }
    )


def make_m1_api_settings(object_storage_root: Path, *, citable_units: bool = False) -> ApiSettings:
    """Build API settings with complete synthetic query-provider credentials."""

    return ApiSettings.model_validate(
        {
            "environment": "test",
            "database_url": LOCAL_DATABASE_URL,
            "redis_url": LOCAL_REDIS_URL,
            "object_storage_root": object_storage_root,
            "provider_monthly_budget_micro_usd": 5_000_000,
            "query_providers": indexing_provider_values(),
            "generation_provider": {"api_key": "synthetic-generation-key"},
            "research_profile": "m1-5-citable-units" if citable_units else "m1",
        }
    )


def make_m1_acceptance_api_settings(
    object_storage_root: Path,
    dense_index_path: Path,
) -> ApiSettings:
    """Build credential-free API settings for deterministic M1 acceptance."""

    return ApiSettings.model_validate(
        {
            "environment": "test",
            "database_url": LOCAL_DATABASE_URL,
            "redis_url": LOCAL_REDIS_URL,
            "object_storage_root": object_storage_root,
            "provider_monthly_budget_micro_usd": 5_000_000,
            "acceptance_dense_index_path": dense_index_path,
        }
    )


def make_m1_acceptance_worker_settings(
    object_storage_root: Path,
    dense_index_path: Path,
) -> WorkerSettings:
    """Build credential-free worker settings for deterministic M1 acceptance."""

    return WorkerSettings.model_validate(
        {
            "environment": "test",
            "database_url": LOCAL_DATABASE_URL,
            "object_storage_root": object_storage_root,
            "parser_endpoint_url": "http://127.0.0.1:8100",
            "provider_monthly_budget_micro_usd": 5_000_000,
            "acceptance_dense_index_path": dense_index_path,
        }
    )


@dataclass(frozen=True, slots=True)
class ApiProviderFakes:
    """Lifecycle-visible doubles for the complete M1 API provider group."""

    embedding_provider: Mock
    dense_retriever: Mock
    answer_generator: Mock
    support_evaluator: Mock
    luna_answer_generator: Mock
    luna_support_evaluator: Mock
    legacy_luna_answer_generator: Mock
    legacy_luna_support_evaluator: Mock
    sol_answer_generator: Mock
    sol_support_evaluator: Mock
    terra_6_1_answer_generator: Mock
    terra_6_1_support_evaluator: Mock
    embedding_factory: Mock
    dense_factory: Mock
    answer_factory: Mock
    support_factory: Mock


def install_api_provider_fakes(
    monkeypatch: pytest.MonkeyPatch,
    *,
    citable_units: bool = False,
) -> ApiProviderFakes:
    """Replace provider factories with lifecycle-visible, network-free test doubles."""

    embedding_provider = create_autospec(OpenAIEmbeddingProvider, instance=True)
    dense_retriever = create_autospec(PineconeDenseRetriever, instance=True)
    generator_type = OpenAICitableUnitAnswerGenerator if citable_units else OpenAIAnswerGenerator
    answer_generator = create_autospec(generator_type, instance=True)
    answer_generator.client = Mock()
    support_evaluator = create_autospec(OpenAIStatementSupportEvaluator, instance=True)
    luna_answer_generator = create_autospec(generator_type, instance=True)
    luna_support_evaluator = create_autospec(OpenAIStatementSupportEvaluator, instance=True)
    legacy_luna_answer_generator = create_autospec(generator_type, instance=True)
    legacy_luna_support_evaluator = create_autospec(OpenAIStatementSupportEvaluator, instance=True)
    sol_answer_generator = create_autospec(generator_type, instance=True)
    sol_support_evaluator = create_autospec(OpenAIStatementSupportEvaluator, instance=True)
    terra_6_1_answer_generator = create_autospec(generator_type, instance=True)
    terra_6_1_support_evaluator = create_autospec(OpenAIStatementSupportEvaluator, instance=True)
    embedding_factory = Mock(return_value=embedding_provider)
    dense_factory = Mock(return_value=dense_retriever)
    answer_factory = Mock(
        side_effect=(
            answer_generator,
            legacy_luna_answer_generator,
            sol_answer_generator,
            luna_answer_generator,
            terra_6_1_answer_generator,
        )
    )
    support_factory = Mock(
        side_effect=(
            support_evaluator,
            legacy_luna_support_evaluator,
            sol_support_evaluator,
            luna_support_evaluator,
            terra_6_1_support_evaluator,
        )
    )
    monkeypatch.setattr(
        bootstrap_module,
        "create_openai_embedding_provider",
        embedding_factory,
    )
    monkeypatch.setattr(
        bootstrap_module,
        "create_pinecone_dense_retriever",
        dense_factory,
    )
    selected_factory = (
        "create_openai_citable_unit_answer_generator"
        if citable_units
        else "create_openai_answer_generator"
    )
    unused_factory = (
        "create_openai_answer_generator"
        if citable_units
        else "create_openai_citable_unit_answer_generator"
    )
    monkeypatch.setattr(bootstrap_module, selected_factory, answer_factory)
    monkeypatch.setattr(
        bootstrap_module,
        unused_factory,
        Mock(side_effect=AssertionError("the unselected answer factory must not be used")),
    )
    monkeypatch.setattr(
        bootstrap_module,
        "create_openai_statement_support_evaluator",
        support_factory,
    )
    return ApiProviderFakes(
        embedding_provider=embedding_provider,
        dense_retriever=dense_retriever,
        answer_generator=answer_generator,
        support_evaluator=support_evaluator,
        luna_answer_generator=luna_answer_generator,
        luna_support_evaluator=luna_support_evaluator,
        legacy_luna_answer_generator=legacy_luna_answer_generator,
        legacy_luna_support_evaluator=legacy_luna_support_evaluator,
        sol_answer_generator=sol_answer_generator,
        sol_support_evaluator=sol_support_evaluator,
        terra_6_1_answer_generator=terra_6_1_answer_generator,
        terra_6_1_support_evaluator=terra_6_1_support_evaluator,
        embedding_factory=embedding_factory,
        dense_factory=dense_factory,
        answer_factory=answer_factory,
        support_factory=support_factory,
    )


def s3_provider_values() -> dict[str, object]:
    """Build complete synthetic S3 values shared by API and worker tests."""

    return {
        "environment": "test",
        "database_url": LOCAL_DATABASE_URL,
        "redis_url": LOCAL_REDIS_URL,
        "object_storage_provider": "s3",
        "s3": {
            "endpoint_url": "http://127.0.0.1:8333",
            "region_name": "us-east-1",
            "bucket": "investment-research-originals",
            "access_key_id": "synthetic-application-key",
            "secret_access_key": "synthetic-application-secret",
        },
    }


def test_build_api_container_wires_only_api_resources(tmp_path: Path) -> None:
    storage_root = tmp_path / "objects"
    settings = make_api_settings(storage_root)
    container = build_api_container(settings)

    try:
        session = container.session_factory()
        try:
            assert container.settings is settings
            assert container.database_engine.dialect.name == "postgresql"
            assert session.bind is container.database_engine
            assert isinstance(container.object_storage, LocalObjectStorage)
            assert isinstance(
                container.processing_dispatcher,
                DispatchCapturedProcessingService,
            )
            dispatcher = container.processing_dispatcher
            assert dispatcher.identity_context_provider is container.identity_context_provider
            assert container.capture_document_service._processing_dispatcher is dispatcher
            publisher = dispatcher.delivery_service.publisher
            assert isinstance(publisher, BoundedCeleryOutboxPublisher)
            assert publisher.settings == QueueSettings(
                runtime_location=settings.runtime_location,
                redis_url=settings.redis_url,
            )
            assert container.queue_application.conf.broker_url == LOCAL_REDIS_URL
            assert container.queue_application.conf.result_backend is None
            assert isinstance(container.readiness_probe, CompositeReadinessProbe)
            assert tuple(type(probe) for probe in container.readiness_probe.probes) == (
                PostgreSQLReadinessProbe,
                CeleryBrokerReadinessProbe,
            )
            assert isinstance(container.capture_document_service, CaptureDocumentService)
            assert (
                container.capture_document_service._processing_profile.lexical_config_version
                == M1_PROCESSING_PROFILE.lexical_config_version
            )
            assert isinstance(container.open_original_service, OpenOriginalService)
            assert isinstance(container.get_processing_run_service, GetProcessingRunService)
            assert isinstance(container.retrieve_research_service, RetrieveResearchService)
            assert container.query_embedding_provider is None
            assert container.dense_retriever is None
            assert container.answer_generator_provider is None
            assert container.statement_support_provider is None
            assert container.provider_operation_executor is None
            assert container.generate_validated_answer_service._provider_operation_executor is None
            assert container.generate_validated_answer_service._generation_accounting is None
            assert container.retrieve_research_service._m1_query_retrieval is None
            assert (
                container.retrieve_research_service._search_profile.lexical_config_version
                == M1_PROCESSING_PROFILE.lexical_config_version
            )
            assert isinstance(
                container.generate_validated_answer_service,
                GenerateValidatedAnswerService,
            )
            assert isinstance(
                container.answer_research_request_service,
                AnswerResearchRequestService,
            )
            assert isinstance(
                container.resolve_evidence_span_service,
                ResolveEvidenceSpanService,
            )
            assert not hasattr(container, "process_document_service")
            assert not storage_root.exists()
        finally:
            session.close()
    finally:
        container.close()


@pytest.mark.parametrize("profile", ["m0-regression", "m1"])
def test_build_api_container_qualifies_delivery_with_the_selected_processing_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    delivery_factory = Mock(wraps=create_outbox_delivery_unit_of_work_factory)
    monkeypatch.setattr(
        bootstrap_module, "create_outbox_delivery_unit_of_work_factory", delivery_factory
    )
    settings = ApiSettings.model_validate(
        {
            "environment": "test",
            "processing_profile": profile,
            "database_url": LOCAL_DATABASE_URL,
            "redis_url": LOCAL_REDIS_URL,
            "object_storage_root": tmp_path / "objects",
        }
    )
    container = build_api_container(settings)

    try:
        expected_profile = (
            M0_0_PROCESSING_PROFILE if profile == "m0-regression" else M1_PROCESSING_PROFILE
        )
        assert container.capture_document_service._processing_profile is expected_profile
        # The regression profile reads PDFs with pypdf and offers no update.
        pdf_profile = None if profile == "m0-regression" else PDF_SEARCH_CONTEXT_PROFILE
        assert container.capture_document_service._pdf_profile is (pdf_profile or expected_profile)
        assert isinstance(container.processing_recovery, PostgresProcessingRecovery)
        assert container.processing_recovery.pdf_profile is pdf_profile
        assert (
            container.retrieve_research_service._search_profile.lexical_config_version
            == expected_profile.lexical_config_version
        )
        delivery_factory.assert_called_once_with(
            container.session_factory,
            maximum_processing_attempts=expected_profile.maximum_attempts,
        )
    finally:
        container.close()


def test_build_api_container_wires_m1_query_resources(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fakes = install_api_provider_fakes(monkeypatch)
    retrieval_factory = Mock(wraps=create_research_retrieval_unit_of_work_factory)
    monkeypatch.setattr(
        bootstrap_module, "create_research_retrieval_unit_of_work_factory", retrieval_factory
    )
    settings = make_m1_api_settings(tmp_path / "objects")
    provider_settings = settings.require_query_providers()
    container = build_api_container(settings)

    try:
        retrieval_factory.assert_called_once_with(
            container.session_factory, lexical_strategy="websearch", include_sec_html=False
        )
        dependencies = container.retrieve_research_service._m1_query_retrieval
        assert container.query_embedding_provider is fakes.embedding_provider
        assert container.dense_retriever is fakes.dense_retriever
        assert container.answer_generator_provider is fakes.answer_generator
        assert container.statement_support_provider is fakes.support_evaluator
        assert container.luna_answer_generator_provider is fakes.luna_answer_generator
        assert container.luna_statement_support_provider is fakes.luna_support_evaluator
        assert container.sol_answer_generator_provider is fakes.sol_answer_generator
        assert container.sol_statement_support_provider is fakes.sol_support_evaluator
        assert container.answer_research_request_service.tracer is container.operation_tracer
        assert container.provider_operation_executor is not None
        assert (
            container.generate_validated_answer_service._provider_operation_executor
            is container.provider_operation_executor
        )
        generation_accounting = container.generate_validated_answer_service._generation_accounting
        assert generation_accounting is not None
        assert generation_accounting.provider == "openai"
        assert generation_accounting.model == ResearchModel.SOL
        assert (
            generation_accounting.input_overhead_units
            == OPENAI_ANSWER_ACCOUNTING_INPUT_OVERHEAD_UNITS
        )
        assert generation_accounting.maximum_output_units == OPENAI_ANSWER_MAX_OUTPUT_TOKENS
        assert (
            generation_accounting.cost_policy.input_micro_usd_per_million_units
            == OPENAI_ANSWER_INPUT_MICRO_USD_PER_MILLION_TOKENS
        )
        assert (
            generation_accounting.cost_policy.output_micro_usd_per_million_units
            == RESEARCH_MODEL_PRICES[ResearchModel.SOL].output_micro_usd_per_million_tokens
        )
        assert (
            container.generate_validated_answer_service._answer_generator
            is fakes.sol_answer_generator
        )
        assert (
            container.generate_validated_answer_service._support_evaluator
            is fakes.sol_support_evaluator
        )
        assert dependencies is not None
        assert isinstance(dependencies.selection_profile, M1SelectionProfile)
        assert container.generate_validated_answer_service._generation_input_builder is None
        assert container.generate_validated_answer_service._support_context_builder is None
        assert dependencies.embedding_provider is container.query_embedding_provider
        assert dependencies.dense_retriever is container.dense_retriever
        assert dependencies.provider_operation_executor is container.provider_operation_executor
        assert_provider_budget(container)
        assert (
            container.retrieve_research_service._search_profile.candidate_limit
            == M1_LANE_CANDIDATE_LIMIT
        )
        assert dependencies.dense_profile.candidate_limit == M1_LANE_CANDIDATE_LIMIT
        assert (
            dependencies.dense_profile.embedding_config_version
            == M1_PROCESSING_PROFILE.embedding_config_version
        )
        assert (
            dependencies.dense_profile.dense_index_config_version
            == M1_PROCESSING_PROFILE.dense_index_config_version
        )
        fakes.embedding_factory.assert_called_once_with(
            api_key="synthetic-openai-key",
            embedding_config_version=provider_settings.embedding.config_version,
            model=provider_settings.embedding.model,
            dimensions=provider_settings.embedding.dimensions,
            operation_timeout_seconds=provider_settings.embedding.timeout_seconds,
        )
        fakes.dense_factory.assert_called_once_with(
            api_key="synthetic-pinecone-key",
            index_host=provider_settings.pinecone.index_host,
            operation_timeout_seconds=provider_settings.pinecone.operation_timeout_seconds,
        )
        assert fakes.answer_factory.call_count == len(ResearchModel)
        fakes.answer_factory.assert_any_call(
            api_key="synthetic-generation-key",
            model=OPENAI_ANSWER_MODEL,
            operation_timeout_seconds=OPENAI_ANSWER_TIMEOUT_SECONDS,
            max_output_tokens=OPENAI_ANSWER_MAX_OUTPUT_TOKENS,
            input_overhead_limit=OPENAI_ANSWER_ACCOUNTING_INPUT_OVERHEAD_UNITS,
            local_validation_output=None,
        )
        fakes.answer_factory.assert_any_call(
            api_key="synthetic-generation-key",
            model=ResearchModel.LUNA,
            operation_timeout_seconds=OPENAI_ANSWER_TIMEOUT_SECONDS,
            max_output_tokens=OPENAI_ANSWER_MAX_OUTPUT_TOKENS,
            input_overhead_limit=OPENAI_ANSWER_ACCOUNTING_INPUT_OVERHEAD_UNITS,
            local_validation_output=None,
        )
        assert fakes.support_factory.call_count == len(ResearchModel)
        fakes.support_factory.assert_any_call(
            api_key="synthetic-generation-key",
            model=OPENAI_STATEMENT_SUPPORT_MODEL,
            operation_timeout_seconds=OPENAI_STATEMENT_SUPPORT_TIMEOUT_SECONDS,
            max_output_tokens=OPENAI_STATEMENT_SUPPORT_MAX_OUTPUT_TOKENS,
            local_validation_output=None,
            include_attribution_context=False,
            include_document_attribution_context=False,
            include_decision_reason=False,
        )
        fakes.support_factory.assert_any_call(
            api_key="synthetic-generation-key",
            model=ResearchModel.LUNA,
            operation_timeout_seconds=OPENAI_STATEMENT_SUPPORT_TIMEOUT_SECONDS,
            max_output_tokens=OPENAI_STATEMENT_SUPPORT_MAX_OUTPUT_TOKENS,
            local_validation_output=None,
            include_attribution_context=False,
            include_document_attribution_context=False,
            include_decision_reason=False,
        )
        services = container.answer_research_request_service.model_services
        assert services is not None
        assert len(services) == len(ResearchModel) ** 2
        assert (
            container.generate_validated_answer_service
            is services[ResearchModel.SOL, ResearchModel.SOL]
        )
        for (answer_model, support_model), service in services.items():
            assert (
                service._answer_generator
                is {
                    ResearchModel.TERRA: fakes.answer_generator,
                    ResearchModel.LUNA: fakes.legacy_luna_answer_generator,
                    ResearchModel.LUNA_6: fakes.luna_answer_generator,
                    ResearchModel.SOL: fakes.sol_answer_generator,
                    ResearchModel.TERRA_6_1: fakes.terra_6_1_answer_generator,
                }[answer_model]
            )
            assert (
                service._support_evaluator
                is {
                    ResearchModel.TERRA: fakes.support_evaluator,
                    ResearchModel.LUNA: fakes.legacy_luna_support_evaluator,
                    ResearchModel.LUNA_6: fakes.luna_support_evaluator,
                    ResearchModel.SOL: fakes.sol_support_evaluator,
                    ResearchModel.TERRA_6_1: fakes.terra_6_1_support_evaluator,
                }[support_model]
            )
            assert service._generation_profile.generation_config_version == answer_config_version(
                answer_model
            )
            assert service._statement_support_accounting is not None
            assert (
                service._statement_support_accounting.configuration_version
                == support_config_version(support_model)
            )
            assert service._validation_profile.validation_config_version == (
                "m1-evidence-validation-v2"
                if support_model is ResearchModel.TERRA
                else f"m1-evidence-validation-v2-{support_model.name.lower()}-support"
            )
            assert service._generation_accounting is not None
            assert service._generation_accounting.model == answer_model
            assert (
                service._generation_accounting.cost_policy.input_micro_usd_per_million_units
                == RESEARCH_MODEL_PRICES[answer_model].input_micro_usd_per_million_tokens
            )
            assert service._statement_support_accounting.model == support_model
            assert (
                service._statement_support_accounting.cost_policy.output_micro_usd_per_million_units
                == RESEARCH_MODEL_PRICES[support_model].output_micro_usd_per_million_tokens
            )
    finally:
        container.close()
    fakes.support_evaluator.close.assert_called_once_with()
    fakes.answer_generator.close.assert_called_once_with()
    fakes.luna_support_evaluator.close.assert_called_once_with()
    fakes.luna_answer_generator.close.assert_called_once_with()
    fakes.legacy_luna_support_evaluator.close.assert_called_once_with()
    fakes.legacy_luna_answer_generator.close.assert_called_once_with()
    fakes.sol_support_evaluator.close.assert_called_once_with()
    fakes.sol_answer_generator.close.assert_called_once_with()
    fakes.dense_retriever.close.assert_called_once_with()
    fakes.embedding_provider.close.assert_called_once_with()


@pytest.mark.parametrize("citable_units", [False, True])
def test_build_api_container_applies_local_rag_tuning(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    citable_units: bool,
) -> None:
    fakes = install_api_provider_fakes(monkeypatch, citable_units=citable_units)
    values = make_m1_api_settings(tmp_path / "objects", citable_units=citable_units).model_dump()
    values["provider_monthly_budget_micro_usd"] = 1_234_567
    values["rag"] = {
        "retrieval": {"lexical_candidate_limit": 12, "dense_candidate_limit": 16},
        "context": {"chunk_limit": 16, "character_limit": 12_000},
        "generation": {"input_overhead_limit": 18_000, "statement_evidence_limit": 10},
    }
    container = build_api_container(ApiSettings.model_validate(values))
    try:
        service = container.retrieve_research_service
        assert service._search_profile.candidate_limit == 12
        dependencies = service._m1_query_retrieval
        assert dependencies is not None
        assert dependencies.dense_profile.candidate_limit == 16
        assert dependencies.selection_profile.context_chunk_limit == 16
        assert dependencies.selection_profile.context_character_limit == 12_000
        assert fakes.answer_factory.call_count == len(ResearchModel)
        for call in fakes.answer_factory.call_args_list:
            assert call.kwargs["input_overhead_limit"] == 18_000
            if citable_units:
                assert call.kwargs["statement_evidence_limit"] == 10
            else:
                assert "statement_evidence_limit" not in call.kwargs
        services = container.answer_research_request_service.model_services
        assert services is not None and len(services) == len(ResearchModel) ** 2
        assert (
            container.generate_validated_answer_service
            is services[ResearchModel.SOL, ResearchModel.SOL]
        )
        assert (
            container.answer_research_request_service.generation_service
            is container.generate_validated_answer_service
        )
        for answer_service in services.values():
            if citable_units:
                assert answer_service._generation_profile.generation_config_version.endswith(
                    f"-evidence-10-{TABLE_PAIR_VERSION}"
                )
            accounting = answer_service._generation_accounting
            assert accounting is not None
            assert accounting.input_overhead_units == 18_000
            support_accounting = answer_service._statement_support_accounting
            assert support_accounting is not None
            assert support_accounting.input_overhead_units == 16_000
        assert_provider_budget(container, reranking_limit=5000 if citable_units else None)
    finally:
        container.close()


@pytest.mark.parametrize("sec_mode", [None, "local_html", "local_html_chat"])
def test_build_api_container_wires_citable_units_for_all_model_pairs(
    sec_mode: str | None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fakes = install_api_provider_fakes(monkeypatch, citable_units=True)
    factory = Mock(wraps=create_answer_validation_unit_of_work_factory)
    monkeypatch.setattr(
        answer_composition, "create_answer_validation_unit_of_work_factory", factory
    )
    retrieval_factory = Mock(wraps=create_research_retrieval_unit_of_work_factory)
    monkeypatch.setattr(
        bootstrap_module, "create_research_retrieval_unit_of_work_factory", retrieval_factory
    )
    settings = make_m1_api_settings(tmp_path / "objects", citable_units=True)
    if sec_mode:
        from investment_research.settings import SecClientSettings, SecRuntimeSettings
        from tests.unit.test_sec_http import CONTACT

        monkeypatch.setattr(bootstrap_module, "open_sec_redis", lambda _: nullcontext(Mock()))
        runtime = SecRuntimeSettings(
            mode="local_html_chat" if sec_mode == "local_html_chat" else "local_html",
            client=SecClientSettings(contact_email=CONTACT),
        )
        settings = ApiSettings.model_validate(
            {
                **settings.model_dump(),
                "environment": "development",
                "runtime_location": "container",
                "api_host": "0.0.0.0",
                "redis_url": LOCAL_REDIS_URL.replace("127.0.0.1", "redis"),
                "database_url": LOCAL_DATABASE_URL.replace("127.0.0.1", "postgres"),
                "sec": runtime,
            }
        )
    container = build_api_container(settings, sec=settings.sec.client if settings.sec else None)

    try:
        if sec_mode:
            assert container.sec is not None and container.sec.delivery is not None
            assert container.sec.delivery.html_max_bytes == 4 * 1024 * 1024
        retrieval_factory.assert_called_once_with(
            container.session_factory,
            lexical_strategy="weighted_or",
            include_sec_html=sec_mode == "local_html_chat",
        )
        dependencies = container.retrieve_research_service._m1_query_retrieval
        assert dependencies is not None
        assert dependencies.selection_profile == RrfSelectionProfile()
        assert dependencies.provider_operation_executor is container.provider_operation_executor
        assert_provider_budget(container, reranking_limit=5000)
        factory.assert_called_once_with(
            container.session_factory,
            include_document_attribution=True,
            include_table_pairs=True,
            include_sec_html=sec_mode == "local_html_chat",
        )
        services = container.answer_research_request_service.model_services
        assert services is not None and len(services) == len(ResearchModel) ** 2
        for (answer_model, support_model), service in services.items():
            assert isinstance(service._generation_input_builder, CitableGenerationInputBuilder)
            assert service._support_context_builder is build_document_contextual_support_input
            assert service._batch_contextual_support
            assert service._generation_profile == citable_answer_profile(
                answer_model, table_pairs=True, html_tables=sec_mode == "local_html_chat"
            )
            assert service._validation_profile.validation_config_version == (
                f"m1-5-document-attribution-batch-validation-v14-{support_model.value}"
                f"-{TABLE_PAIR_VERSION}"
                + (f"-{HTML_CONTEXT_VERSION}" if sec_mode == "local_html_chat" else "")
            )
            assert (
                service._answer_generator
                is {
                    ResearchModel.TERRA: fakes.answer_generator,
                    ResearchModel.LUNA: fakes.legacy_luna_answer_generator,
                    ResearchModel.LUNA_6: fakes.luna_answer_generator,
                    ResearchModel.SOL: fakes.sol_answer_generator,
                    ResearchModel.TERRA_6_1: fakes.terra_6_1_answer_generator,
                }[answer_model]
            )
            assert (
                service._support_evaluator
                is {
                    ResearchModel.TERRA: fakes.support_evaluator,
                    ResearchModel.LUNA: fakes.legacy_luna_support_evaluator,
                    ResearchModel.LUNA_6: fakes.luna_support_evaluator,
                    ResearchModel.SOL: fakes.sol_support_evaluator,
                    ResearchModel.TERRA_6_1: fakes.terra_6_1_support_evaluator,
                }[support_model]
            )
            assert service._provider_operation_executor is container.provider_operation_executor
            accounting = service._generation_accounting
            assert accounting is not None
            assert accounting.model == answer_model
            assert accounting.cost_policy.input_micro_usd_per_million_units == (
                RESEARCH_MODEL_PRICES[answer_model].input_micro_usd_per_million_tokens
            )
            support_accounting = service._statement_support_accounting
            assert support_accounting is not None
            assert support_accounting.model == support_model
            assert support_accounting.configuration_version == (
                f"{support_config_version(support_model)}-document-attribution-batch-reason-v13"
                f"-{TABLE_PAIR_VERSION}"
                + (f"-{HTML_CONTEXT_VERSION}" if sec_mode == "local_html_chat" else "")
            )
        for call in fakes.support_factory.call_args_list:
            assert call.kwargs["include_attribution_context"] is True
            assert call.kwargs["include_document_attribution_context"] is True
            assert call.kwargs["include_decision_reason"] is True
            assert call.kwargs["local_validation_output"] is None
    finally:
        container.close()
    for provider in (
        fakes.answer_generator,
        fakes.luna_answer_generator,
        fakes.legacy_luna_answer_generator,
        fakes.support_evaluator,
        fakes.luna_support_evaluator,
        fakes.legacy_luna_support_evaluator,
        fakes.sol_answer_generator,
        fakes.sol_support_evaluator,
        fakes.embedding_provider,
        fakes.dense_retriever,
    ):
        provider.close.assert_called_once_with()


@pytest.mark.parametrize(
    ("options", "enabled"),
    [
        (ApiCompositionOptions(), True),
        (ApiCompositionOptions(table_headings=False), False),
        (ApiCompositionOptions(page_expansion=False), False),
    ],
)
def test_table_headings_switch_selection_marks_and_versions_together(
    options: ApiCompositionOptions,
    enabled: bool,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    install_api_provider_fakes(monkeypatch, citable_units=True)
    answers = Mock(wraps=create_answer_validation_unit_of_work_factory)
    sources = Mock(wraps=create_citable_source_unit_of_work_factory)
    monkeypatch.setattr(
        answer_composition, "create_answer_validation_unit_of_work_factory", answers
    )
    monkeypatch.setattr(answer_composition, "create_citable_source_unit_of_work_factory", sources)
    container = build_api_container(
        make_m1_api_settings(tmp_path / "objects", citable_units=True), options=options
    )
    try:
        selector = container.retrieve_research_service._context_selector
        assert selector.table_headings is enabled
        assert answers.call_args.kwargs["include_table_pairs"] is enabled
        assert sources.call_args.kwargs["include_table_pairs"] is enabled
        services = container.answer_research_request_service.model_services
        assert services is not None
        for service in services.values():
            assert service._statement_support_accounting is not None
            versions = (
                service._generation_profile.generation_config_version,
                service._generation_profile.prompt_version,
                service._validation_profile.validation_config_version,
                service._statement_support_accounting.configuration_version,
            )
            assert {version.endswith("-table-pairs-v8") for version in versions} == {enabled}
    finally:
        container.close()


@pytest.mark.parametrize("way_back", [False, True])
def test_new_and_old_pdfs_use_one_profile_and_the_way_back_keeps_the_update(
    way_back: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    install_api_provider_fakes(monkeypatch, citable_units=True)
    expected = PDF_SEARCH_CONTEXT_PROFILE
    if way_back:
        expected = M1_PROCESSING_PROFILE
        monkeypatch.setattr(bootstrap_module, "PDF_PROCESSING_PROFILE", expected)
    container = build_api_container(make_m1_api_settings(tmp_path / "objects", citable_units=True))
    try:
        capture = container.capture_document_service
        catalog = container.list_documents_service._catalog
        recovery = container.processing_recovery
        assert isinstance(catalog, PostgresDocumentCatalogReader)
        assert isinstance(recovery, PostgresProcessingRecovery)
        # Pasted text and SEC HTML keep their profile.
        assert capture._processing_profile is catalog._profile is M1_PROCESSING_PROFILE
        assert capture._pdf_profile is catalog._pdf_profile is recovery.pdf_profile is expected
        assert container.retrieve_research_service._passage_labels
    finally:
        container.close()


@pytest.mark.parametrize("table_headings", [False, True])
def test_image_evidence_switches_selection_and_versions_together(
    table_headings: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    install_api_provider_fakes(monkeypatch, citable_units=True)
    container = build_api_container(
        make_m1_api_settings(tmp_path / "objects", citable_units=True),
        options=ApiCompositionOptions(image_evidence=True, table_headings=table_headings),
    )
    try:
        views = container.request_page_view_service
        # The selection checks the same stored images that a citation shows later.
        selector = container.retrieve_research_service._context_selector
        assert isinstance(selector.cited_images, StoredCitedImageReader)
        assert views.images is selector.cited_images
        services = container.answer_research_request_service.model_services
        assert services is not None
        suffix = ("-table-pairs-v8" if table_headings else "") + "-image-evidence-v1"
        for service in services.values():
            assert service._statement_support_accounting is not None
            for version in (
                service._generation_profile.generation_config_version,
                service._generation_profile.prompt_version,
                service._validation_profile.validation_config_version,
                service._statement_support_accounting.configuration_version,
            ):
                assert version.endswith(suffix) and len(version) <= 128
                assert table_headings or "table-pairs" not in version
        # Stored citations stay readable without the renderer for marked pages.
        assert views.store is None
    finally:
        container.close()


def test_table_headings_stay_off_without_citable_units(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    install_api_provider_fakes(monkeypatch, citable_units=False)
    container = build_api_container(
        make_m1_api_settings(tmp_path / "objects", citable_units=False),
        options=ApiCompositionOptions(table_headings=True, image_evidence=True),
    )
    try:
        assert not container.retrieve_research_service._context_selector.table_headings
        assert container.retrieve_research_service._context_selector.cited_images is None
    finally:
        container.close()
    for option in ({"table_pairs": True}, {"image_evidence": True}):
        with pytest.raises(ValueError, match="citable source units"):
            answer_composition.build_answer_services(
                settings=Mock(),
                session_factory=Mock(),
                company_reader=Mock(),
                operation_tracer=Mock(),
                provider_operation_executor=Mock(),
                generators={},
                evaluators={},
                citable_units_enabled=False,
                **option,
            )


@pytest.mark.parametrize("citable_units", [False, True])
def test_build_api_container_wires_opt_in_local_model_failure_output(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    citable_units: bool,
) -> None:
    fakes = install_api_provider_fakes(monkeypatch, citable_units=citable_units)
    values = make_m1_api_settings(tmp_path / "objects", citable_units=citable_units).model_dump()
    values.update(
        environment="development",
        runtime_location="container",
        database_url="postgresql+psycopg://synthetic:synthetic@postgres:5432/research",
        redis_url="redis://:synthetic@redis:6379/0",
        local_model_failure_output=True,
    )
    container = build_api_container(ApiSettings.model_validate(values))

    try:
        for factory in (fakes.answer_factory, fakes.support_factory):
            for call in factory.call_args_list:
                callback = call.kwargs["local_validation_output"]
                assert callable(callback)
                callback('{"synthetic":"model output"}')
        payloads = [
            json.loads(line)
            for line in capsys.readouterr().err.splitlines()
            if line.startswith('{"event": "local.model_failure_output"')
        ]
        assert {(item["role"], item["model"]) for item in payloads} == {
            (role, model) for role in ("answer", "statement_support") for model in ResearchModel
        }
        assert all(item["output_text"] == '{"synthetic":"model output"}' for item in payloads)
        assert all(item["truncated"] is False for item in payloads)
        assert container.generate_validated_answer_service._rejection_diagnostic is not None
        assert container.answer_research_request_service.model_services is not None
        assert all(
            service._rejection_diagnostic is not None
            for service in container.answer_research_request_service.model_services.values()
        )
    finally:
        container.close()


def test_local_evidence_rejection_output_contains_failed_proposal_only(
    capsys: pytest.CaptureFixture[str],
) -> None:
    proposal = UnvalidatedGeneratedAnswer(
        coverage_status=CoverageStatus.COMPLETE,
        rendered_text="A proposed answer.",
        statements=(
            UnvalidatedGeneratedStatement(
                text="A proposed claim.",
                evidence=(
                    UnvalidatedEvidenceReference(
                        retrieval_candidate_id=UUID("10000000-0000-4000-8000-000000000001"),
                        start_character=0,
                        end_character=13,
                        exact_text="Source phrase",
                    ),
                ),
            ),
        ),
    )
    decision = EvidenceValidationDecision(
        accepted=False,
        coverage_status=None,
        statements=(),
        findings=(
            ValidationFinding(
                rule=ValidationRule.STATEMENT_SUPPORT,
                statement_ordinal=0,
                passed=False,
                reason="Canonical evidence does not support the complete statement.",
            ),
        ),
    )

    answer_composition._local_evidence_rejection_sink(ResearchModel.LUNA, ResearchModel.TERRA)(
        proposal, decision
    )

    log_record = json.loads(capsys.readouterr().err)
    diagnostic = json.loads(log_record["output_text"])
    assert log_record["role"] == "evidence_validation"
    assert log_record["model"] == f"{ResearchModel.LUNA}/{ResearchModel.TERRA}"
    assert diagnostic["rendered_text"] == "A proposed answer."
    assert diagnostic["rejected_statements"] == [
        {
            "ordinal": 0,
            "text": "A proposed claim.",
            "evidence": [
                {
                    "retrieval_candidate_id": "10000000-0000-4000-8000-000000000001",
                    "exact_text": "Source phrase",
                }
            ],
        }
    ]
    assert diagnostic["failed_findings"] == [
        {
            "rule": "STATEMENT_SUPPORT",
            "statement_ordinal": 0,
            "reason": "Canonical evidence does not support the complete statement.",
        }
    ]


def test_build_api_container_wires_credential_free_m1_acceptance(
    tmp_path: Path,
) -> None:
    dense_index_path = tmp_path / "dense-index.sqlite3"
    container = build_api_container(
        make_m1_acceptance_api_settings(tmp_path / "objects", dense_index_path)
    )

    try:
        dependencies = container.retrieve_research_service._m1_query_retrieval
        generation_accounting = container.generate_validated_answer_service._generation_accounting
        support_accounting = (
            container.generate_validated_answer_service._statement_support_accounting
        )

        assert isinstance(container.acceptance_dense_index, DeterministicSqliteDenseIndex)
        assert container.acceptance_dense_index.database_path == dense_index_path
        assert_provider_budget(container)
        assert container.query_embedding_provider is None
        assert container.dense_retriever is None
        assert container.answer_generator_provider is None
        assert container.statement_support_provider is None
        assert container.provider_operation_executor is not None
        assert dependencies is not None
        assert dependencies.dense_retriever is container.acceptance_dense_index
        assert dependencies.embedding_accounting.provider == "deterministic"
        assert dependencies.embedding_accounting.cost_policy.input_micro_usd_per_million_units == 0
        assert dependencies.embedding_accounting.cost_policy.output_micro_usd_per_million_units == 0
        assert generation_accounting is not None
        assert generation_accounting.provider == "deterministic"
        assert generation_accounting.cost_policy.input_micro_usd_per_million_units == 0
        assert generation_accounting.cost_policy.output_micro_usd_per_million_units == 0
        assert support_accounting is not None
        assert support_accounting.provider == "deterministic"
        assert support_accounting.cost_policy.input_micro_usd_per_million_units == 0
        assert support_accounting.cost_policy.output_micro_usd_per_million_units == 0
    finally:
        container.close()


@pytest.fixture
def worker_grpc_index(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Keep the real writer and factory without opening a native TLS channel."""
    constructor = create_autospec(GrpcIndex)
    monkeypatch.setattr(pinecone_module, "GrpcIndex", constructor)
    index: Mock = constructor.return_value
    return index


def test_build_worker_container_wires_only_processing_resources(
    tmp_path: Path, worker_grpc_index: Mock
) -> None:
    storage_root = tmp_path / "objects"
    settings = make_worker_settings(storage_root)
    container = build_worker_container(settings)

    try:
        session = container.session_factory()
        try:
            assert container.settings is settings
            assert container.database_engine.dialect.name == "postgresql"
            assert session.bind is container.database_engine
            assert isinstance(container.object_storage, LocalObjectStorage)
            assert isinstance(container.embedding_provider, OpenAIEmbeddingProvider)
            assert isinstance(container.dense_index_writer, PineconeDenseIndexWriter)
            assert container.dense_index_writer.index is worker_grpc_index
            assert isinstance(container.operation_tracer, OpenTelemetryOperationTracer)
            assert container.provider_operation_executor is not None
            assert isinstance(container.open_original_service, OpenOriginalService)
            assert isinstance(container.process_document_service, ProcessDocumentService)
            assert isinstance(container.purge_document_service, PurgeDocumentService)
            assert isinstance(
                container.execute_document_purge_job_service, ExecuteDocumentPurgeJobService
            )
            assert container.purge_document_service.originals is container.object_storage
            assert container.purge_document_service.vectors is container.dense_index_writer
            assert (
                container.execute_document_purge_job_service.purge_service
                is container.purge_document_service
            )
            assert (
                container.execute_document_purge_job_service.identity_context_provider
                is container.identity_context_provider
            )
            assert isinstance(
                container.index_active_chunks_service,
                IndexActiveChunksService,
            )
            assert isinstance(
                container.index_processing_run_service,
                IndexProcessingRunService,
            )
            assert isinstance(
                container.execute_processing_job_service,
                ExecuteProcessingJobService,
            )
            assert (
                container.index_active_chunks_service.embedding_provider
                is container.embedding_provider
            )
            assert (
                container.index_active_chunks_service.dense_index_writer
                is container.dense_index_writer
            )
            assert (
                container.index_active_chunks_service.provider_operation_executor
                is container.provider_operation_executor
            )
            assert_provider_budget(container)
            assert (
                container.index_processing_run_service._indexing_service
                is container.index_active_chunks_service
            )
            assert (
                container.execute_processing_job_service.indexing_service
                is container.index_processing_run_service
            )
            assert not hasattr(container, "capture_document_service")
            assert not hasattr(container, "answer_research_request_service")
            assert not storage_root.exists()
        finally:
            session.close()
    finally:
        container.close()


def test_worker_asks_the_isolated_service_for_the_recorded_parser(
    tmp_path: Path, worker_grpc_index: Mock
) -> None:
    container = build_worker_container(make_worker_settings(tmp_path / "objects"))
    try:
        choose = container.process_document_service._parser_for_run
        assert choose is not None
        for profile in (M0_0_PROCESSING_PROFILE, M1_PROCESSING_PROFILE, PDF_SEARCH_CONTEXT_PROFILE):
            run = create_captured_processing_run(
                context=container.identity_context_provider.resolve(),
                document_version_id=uuid4(),
                processing_run_id=uuid4(),
                created_at=datetime.now(UTC),
                profile=profile,
            )
            parser = choose(run)
            assert isinstance(parser, HttpDocumentParser)
            assert (parser.parser_version, parser.parser_config_version) == (
                profile.parser_version,
                profile.parser_config_version,
            )
            assert parser.endpoint_url == "http://127.0.0.1:8100"
        for unknown in ({"parser_version": "pypdf-0"}, {"parser_config_version": "unknown"}):
            assert choose(run.model_copy(update=unknown)) is None
    finally:
        container.close()


def test_build_worker_container_wires_credential_free_m1_acceptance(
    tmp_path: Path,
) -> None:
    dense_index_path = tmp_path / "dense-index.sqlite3"
    container = build_worker_container(
        make_m1_acceptance_worker_settings(tmp_path / "objects", dense_index_path)
    )

    try:
        assert isinstance(container.acceptance_dense_index, DeterministicSqliteDenseIndex)
        assert container.acceptance_dense_index.database_path == dense_index_path
        assert_provider_budget(container)
        assert container.embedding_provider is None
        assert container.dense_index_writer is None
        assert container.provider_operation_executor is not None
        assert container.purge_document_service.vectors is container.acceptance_dense_index
        assert container.index_active_chunks_service is not None
        assert (
            container.index_active_chunks_service.dense_index_writer
            is container.acceptance_dense_index
        )
        assert (
            container.index_active_chunks_service.embedding_accounting.provider == "deterministic"
        )
        assert (
            container.index_active_chunks_service.embedding_accounting.cost_policy.input_micro_usd_per_million_units
            == 0
        )
        assert (
            container.index_active_chunks_service.embedding_accounting.cost_policy.output_micro_usd_per_million_units
            == 0
        )
    finally:
        container.close()


def test_build_worker_container_rejects_unconfigured_m1(tmp_path: Path) -> None:
    settings = WorkerSettings.model_validate(
        {
            "environment": "test",
            "database_url": LOCAL_DATABASE_URL,
            "object_storage_root": tmp_path / "objects",
            "parser_endpoint_url": "http://127.0.0.1:8100",
        }
    )

    with pytest.raises(
        ValueError, match="requires indexing providers or the test acceptance index"
    ):
        build_worker_container(settings)


def test_build_worker_container_supports_credential_free_m0_regression(
    tmp_path: Path,
) -> None:
    settings = WorkerSettings.model_validate(
        {
            "environment": "test",
            "database_url": LOCAL_DATABASE_URL,
            "object_storage_root": tmp_path / "objects",
            "parser_endpoint_url": "http://127.0.0.1:8100",
            "processing_profile": "m0-regression",
        }
    )
    container = build_worker_container(settings)

    try:
        assert container.embedding_provider is None
        assert container.dense_index_writer is None
        assert container.provider_operation_executor is None
        assert container.index_active_chunks_service is None
        assert container.index_processing_run_service is None
        assert container.execute_processing_job_service.indexing_service is None
        assert container.purge_document_service.vectors is None
        assert container.process_document_service._profile is M0_0_PROCESSING_PROFILE
    finally:
        container.close()


@pytest.mark.parametrize("regression", [False, True])
def test_worker_repair_enables_purge_with_existing_identity_and_processing_ceiling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, regression: bool
) -> None:
    settings = make_m1_acceptance_worker_settings(tmp_path / "objects", tmp_path / "dense.sqlite3")
    if regression:
        settings = WorkerSettings.model_validate(
            {
                "environment": "test",
                "database_url": LOCAL_DATABASE_URL,
                "object_storage_root": tmp_path / "objects",
                "parser_endpoint_url": "http://127.0.0.1:8100",
                "processing_profile": "m0-regression",
            }
        )
    factory = Mock(wraps=create_outbox_delivery_unit_of_work_factory)
    monkeypatch.setattr(bootstrap_module, "create_outbox_delivery_unit_of_work_factory", factory)
    container = build_worker_container(settings)
    try:
        service = container.execute_outbox_repair_service
        profile = container.process_document_service._profile
        assert service.identity_context_provider is container.identity_context_provider
        assert service.repair_service.maximum_attempts == profile.maximum_attempts
        factory.assert_called_once_with(
            container.session_factory,
            maximum_processing_attempts=profile.maximum_attempts,
            enable_purge_repair=True,
            enable_sec_delivery=False,
        )
        assert container.sec_executor is None
        # Without a dense index there is nothing to clean.
        cleanup = container.remove_unused_vectors_service
        assert (cleanup is None) is regression
        assert cleanup is None or cleanup.vectors is container.acceptance_dense_index
        publisher = service.repair_service.publisher
        assert isinstance(publisher, BoundedCeleryOutboxPublisher)
        assert publisher.settings.redis_url == settings.redis_url
        assert not hasattr(publisher.settings, "indexing_providers")
    finally:
        container.close()


def test_s3_provider_wires_same_adapter_into_api_and_worker(
    monkeypatch: pytest.MonkeyPatch,
    worker_grpc_index: Mock,
) -> None:
    api_client = UnusedS3Client()
    worker_client = UnusedS3Client()
    clients = iter((api_client, worker_client))
    client_calls: list[dict[str, object]] = []

    def record_client_configuration(**kwargs: object) -> UnusedS3Client:
        client_calls.append(kwargs)
        return next(clients)

    monkeypatch.setattr(bootstrap_module, "create_s3_client", record_client_configuration)
    api_container = build_api_container(ApiSettings.model_validate(s3_provider_values()))
    worker_container = build_worker_container(
        WorkerSettings.model_validate(
            {
                **s3_provider_values(),
                "parser_endpoint_url": "http://127.0.0.1:8100",
                "provider_monthly_budget_micro_usd": 5_000_000,
                "indexing_providers": indexing_provider_values(),
            }
        )
    )

    try:
        assert isinstance(api_container.object_storage, S3ObjectStorage)
        assert isinstance(worker_container.object_storage, S3ObjectStorage)
        assert isinstance(api_container.readiness_probe, CompositeReadinessProbe)
        assert tuple(type(probe) for probe in api_container.readiness_probe.probes) == (
            PostgreSQLReadinessProbe,
            CeleryBrokerReadinessProbe,
            S3ObjectStorageReadinessProbe,
        )
        assert client_calls == [
            {
                "endpoint_url": "http://127.0.0.1:8333",
                "region_name": "us-east-1",
                "access_key_id": "synthetic-application-key",
                "secret_access_key": "synthetic-application-secret",
            },
            {
                "endpoint_url": "http://127.0.0.1:8333",
                "region_name": "us-east-1",
                "access_key_id": "synthetic-application-key",
                "secret_access_key": "synthetic-application-secret",
            },
        ]
    finally:
        api_container.close()
        worker_container.close()
    api_client.close.assert_called_once_with()
    worker_client.close.assert_called_once_with()
    worker_grpc_index.close.assert_called_once_with()


def test_worker_container_closes_provider_and_database_resources(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    worker_grpc_index: Mock,
) -> None:
    events: list[str] = []
    original_embedding_close = OpenAIEmbeddingProvider.close
    original_tracer_close = OpenTelemetryOperationTracer.close
    original_database_dispose = Engine.dispose

    def close_embedding(provider: OpenAIEmbeddingProvider) -> None:
        events.append("embedding")
        original_embedding_close(provider)

    def dispose_database(engine: Engine) -> None:
        events.append("database")
        original_database_dispose(engine)

    def close_tracer(tracer: OpenTelemetryOperationTracer) -> None:
        events.append("tracer")
        original_tracer_close(tracer)

    worker_grpc_index.close.side_effect = lambda: events.append("dense-index")
    monkeypatch.setattr(OpenAIEmbeddingProvider, "close", close_embedding)
    monkeypatch.setattr(OpenTelemetryOperationTracer, "close", close_tracer)
    monkeypatch.setattr(Engine, "dispose", dispose_database)
    container = build_worker_container(make_worker_settings(tmp_path / "objects"))

    container.close()
    container.close()

    assert events == ["dense-index", "embedding", "tracer", "database"]


def test_api_container_closes_query_provider_and_database_resources(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[str] = []
    fakes = install_api_provider_fakes(monkeypatch)
    original_database_dispose = Engine.dispose

    def dispose_database(engine: Engine) -> None:
        events.append("database")
        original_database_dispose(engine)

    fakes.support_evaluator.close.side_effect = lambda: events.append("statement-support")
    fakes.answer_generator.close.side_effect = lambda: events.append("answer-generation")
    fakes.dense_retriever.close.side_effect = lambda: events.append("dense-query")
    fakes.embedding_provider.close.side_effect = lambda: events.append("query-embedding")
    monkeypatch.setattr(Engine, "dispose", dispose_database)
    container = build_api_container(make_m1_api_settings(tmp_path / "objects"))

    container.close()
    container.close()

    assert events == [
        "statement-support",
        "answer-generation",
        "dense-query",
        "query-embedding",
        "database",
    ]


@pytest.mark.parametrize("citable_units", [False, True])
def test_api_container_releases_owned_resources_when_query_setup_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    citable_units: bool,
) -> None:
    events: list[str] = []
    fakes = install_api_provider_fakes(monkeypatch, citable_units=citable_units)
    fakes.dense_factory.side_effect = RuntimeError("simulated dense query setup failure")
    original_queue_close = Celery.close
    original_database_dispose = Engine.dispose

    fakes.embedding_provider.close.side_effect = lambda: events.append("query-embedding")

    def close_queue(application: Celery) -> None:
        events.append("queue")
        original_queue_close(application)

    def dispose_database(engine: Engine) -> None:
        events.append("database")
        original_database_dispose(engine)

    monkeypatch.setattr(Celery, "close", close_queue)
    monkeypatch.setattr(Engine, "dispose", dispose_database)

    with pytest.raises(RuntimeError, match="simulated dense query setup failure"):
        build_api_container(make_m1_api_settings(tmp_path / "objects", citable_units=citable_units))

    assert events == ["query-embedding", "queue", "database"]


@pytest.mark.parametrize("citable_units", [False, True])
def test_api_container_releases_all_prior_resources_when_support_setup_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    citable_units: bool,
) -> None:
    events: list[str] = []
    fakes = install_api_provider_fakes(monkeypatch, citable_units=citable_units)
    fakes.support_factory.side_effect = RuntimeError("simulated support setup failure")
    original_queue_close = Celery.close
    original_database_dispose = Engine.dispose

    fakes.answer_generator.close.side_effect = lambda: events.append("answer-generation")
    fakes.dense_retriever.close.side_effect = lambda: events.append("dense-query")
    fakes.embedding_provider.close.side_effect = lambda: events.append("query-embedding")

    def close_queue(application: Celery) -> None:
        events.append("queue")
        original_queue_close(application)

    def dispose_database(engine: Engine) -> None:
        events.append("database")
        original_database_dispose(engine)

    monkeypatch.setattr(Celery, "close", close_queue)
    monkeypatch.setattr(Engine, "dispose", dispose_database)

    with pytest.raises(RuntimeError, match="simulated support setup failure"):
        build_api_container(make_m1_api_settings(tmp_path / "objects", citable_units=citable_units))

    assert events == [
        "answer-generation",
        "dense-query",
        "query-embedding",
        "queue",
        "database",
    ]


def test_api_releases_providers_when_answer_composition_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fakes = install_api_provider_fakes(monkeypatch)
    monkeypatch.setattr(
        bootstrap_module, "build_answer_services", Mock(side_effect=RuntimeError("answer setup"))
    )

    with pytest.raises(RuntimeError, match="answer setup"):
        build_api_container(make_m1_api_settings(tmp_path / "objects"))

    for provider in (
        fakes.embedding_provider,
        fakes.dense_retriever,
        fakes.answer_generator,
        fakes.support_evaluator,
        fakes.luna_answer_generator,
        fakes.luna_support_evaluator,
        fakes.legacy_luna_answer_generator,
        fakes.legacy_luna_support_evaluator,
        fakes.sol_answer_generator,
        fakes.sol_support_evaluator,
        fakes.terra_6_1_answer_generator,
        fakes.terra_6_1_support_evaluator,
    ):
        provider.close.assert_called_once_with()


@pytest.mark.parametrize("role", ["api", "worker"])
def test_failed_tracer_setup_releases_database(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, role: str
) -> None:
    dispose = Mock()
    monkeypatch.setattr(Engine, "dispose", dispose)
    monkeypatch.setattr(
        bootstrap_module, "create_operation_tracer", Mock(side_effect=RuntimeError("tracer setup"))
    )

    with pytest.raises(RuntimeError, match="tracer setup"):
        if role == "api":
            build_api_container(make_api_settings(tmp_path / "objects"))
        else:
            build_worker_container(make_worker_settings(tmp_path / "objects"))

    dispose.assert_called_once_with()


def test_application_lifespan_owns_container(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    closed_containers: list[ApiContainer] = []

    def record_close(container: ApiContainer) -> None:
        closed_containers.append(container)

    monkeypatch.setattr(ApiContainer, "close", record_close)
    application = create_app(make_api_settings(tmp_path / "objects"))

    assert not hasattr(application.state, "container")

    with TestClient(application):
        container = application.state.container
        assert isinstance(container, ApiContainer)

    assert closed_containers == [container]
    assert not hasattr(application.state, "container")


def test_api_owns_a_shared_pointwise_pool(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    install_api_provider_fakes(monkeypatch, citable_units=True)
    container = build_api_container(make_m1_api_settings(tmp_path / "objects", citable_units=True))
    try:
        ranker = container.retrieve_research_service._luna_reranker
        assert ranker is not None and ranker.pointwise_pool is not None
        pool = ranker.pointwise_pool
        assert pool.submit(int, "7").result(timeout=5) == 7
    finally:
        container.close()
    with pytest.raises(RuntimeError, match="shutdown"):
        pool.submit(int, "7")


def test_real_composition_shares_run_guard_and_forwards_search_strategy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fakes = install_api_provider_fakes(monkeypatch, citable_units=True)
    options = ApiCompositionOptions(
        lexical_strategy="websearch",
        text_neighbors=False,
        page_expansion=False,
        company_priority=False,
        admit_provider_attempt=Mock(),
        observe_provider_completion=Mock(),
        wrap_dense_retriever=Mock(return_value=Mock()),
    )
    factory = Mock(wraps=create_research_retrieval_unit_of_work_factory)
    monkeypatch.setattr(bootstrap_module, "create_research_retrieval_unit_of_work_factory", factory)
    container = build_api_container(
        make_m1_api_settings(tmp_path / "objects", citable_units=True), options=options
    )
    try:
        factory.assert_called_once_with(
            container.session_factory, lexical_strategy="websearch", include_sec_html=False
        )
        service = container.retrieve_research_service
        selector = service._context_selector
        assert not selector.expand_text_neighbors and not selector.expand_page_context
        assert selector.company_priority is None
        dependencies = service._m1_query_retrieval
        assert dependencies is not None
        assert dependencies.dense_retriever is not fakes.dense_retriever
        executor = container.provider_operation_executor
        assert executor is not None and executor.admit_attempt == options.admit_provider_attempt
        assert executor.observe_completion == options.observe_provider_completion
        assert dependencies.provider_operation_executor is executor
        services = container.answer_research_request_service.model_services
        assert services is not None and len(services) == len(ResearchModel) ** 2
        assert all(item._provider_operation_executor is executor for item in services.values())
        assert service._query_planner is not None and service._query_planner.executor is executor
        reranker = service._luna_reranker
        assert reranker is not None and reranker.executor is executor
        assert reranker.pointwise_pool is None
        assert container.follow_up_rewriter is not None
        assert container.follow_up_rewriter.executor is executor
        assert container.follow_up_rewriter.cost_policy == reranker.cost_policy
        assert reranker.model == ResearchModel.LUNA_6
        assert reranker.cost_policy.input_micro_usd_per_million_units == 100_000
        assert reranker.cost_policy.output_micro_usd_per_million_units == 500_000
    finally:
        container.close()


@pytest.mark.parametrize("value", [0, "", False])
def test_composition_requirement_keeps_falsy_configured_values(value: object) -> None:
    assert bootstrap_module._require(value, "configured value") is value


def test_composition_requirement_fails_explicitly_for_missing_dependency() -> None:
    # Unlike assert, this guard also holds when Python runs with -O.
    with pytest.raises(RuntimeError, match="provider monthly budget is required"):
        bootstrap_module._require(None, "provider monthly budget")


def test_provider_answer_services_require_an_operation_executor(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="operation executor"):
        answer_composition.build_answer_services(
            settings=make_m1_api_settings(tmp_path / "objects"),
            session_factory=Mock(),
            company_reader=Mock(),
            operation_tracer=Mock(),
            provider_operation_executor=None,
            generators={},
            evaluators={},
            citable_units_enabled=False,
        )


def test_sec_worker_composition_is_explicit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from investment_research.settings import SecClientSettings
    from tests.unit.test_sec_http import CONTACT

    settings = make_m1_acceptance_worker_settings(tmp_path / "objects", tmp_path / "dense.sqlite3")
    factory = Mock(wraps=create_outbox_delivery_unit_of_work_factory)
    monkeypatch.setattr(bootstrap_module, "create_outbox_delivery_unit_of_work_factory", factory)
    monkeypatch.setattr(bootstrap_module, "open_sec_redis", lambda _: nullcontext(Mock()))
    options = bootstrap_module.SecWorkerOptions(SecClientSettings(contact_email=CONTACT), 4096)
    container = build_worker_container(settings, sec=options)
    try:
        assert container.sec_executor is not None
        factory.assert_called_with(
            container.session_factory,
            maximum_processing_attempts=container.process_document_service._profile.maximum_attempts,
            enable_purge_repair=True,
            enable_sec_delivery=True,
        )
    finally:
        container.close()


@pytest.mark.parametrize(
    ("setting", "option", "places"), [(False, None, 0), (True, None, 40), (True, 0, 0)]
)
def test_the_company_search_follows_the_setting_unless_a_process_overrides_it(
    setting: bool,
    option: int | None,
    places: int,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    install_api_provider_fakes(monkeypatch, citable_units=True)
    settings = make_m1_api_settings(tmp_path / "objects", citable_units=True)
    assert not settings.company_search
    container = build_api_container(
        settings.model_copy(update={"company_search": setting}),
        options=ApiCompositionOptions(company_search=option),
    )
    try:
        assert container.retrieve_research_service._company_search == places
    finally:
        container.close()


def test_page_views_are_wired_only_when_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, worker_grpc_index: Mock
) -> None:
    redis = Mock()
    opened = Mock(side_effect=lambda _: nullcontext(redis))
    monkeypatch.setattr(bootstrap_module, "open_page_view_redis", opened)
    api_settings = make_api_settings(tmp_path / "objects")
    worker_settings = make_worker_settings(tmp_path / "objects").model_copy(
        update={"redis_url": api_settings.redis_url}
    )

    for enabled in (False, True):
        change = {"pdf_page_view": enabled}
        api = build_api_container(api_settings.model_copy(update=change))
        try:
            requests = api.request_page_view_service
            # Private references live in this one instance.
            assert requests.spans is api.resolve_evidence_span_service
            assert (requests.store is not None) is enabled
            assert (requests.dispatcher is not None) is enabled
        finally:
            api.close()
        worker = build_worker_container(worker_settings.model_copy(update=change))
        try:
            rendering = worker.render_page_view_service
            assert (rendering is not None) is enabled
            if rendering is not None:
                assert rendering.max_pages == worker_settings.max_pdf_pages
        finally:
            worker.close()
        assert opened.call_count == (2 if enabled else 0)


def test_image_text_is_wired_only_when_enabled(tmp_path: Path, worker_grpc_index: Mock) -> None:
    base = make_worker_settings(tmp_path / "objects").model_copy(
        update={"redis_url": SecretStr(LOCAL_REDIS_URL)}
    )
    for enabled, evidence in ((False, False), (True, False), (True, True)):
        worker = build_worker_container(
            base.model_copy(
                update={
                    "pdf_image_text": enabled,
                    "pdf_image_evidence": evidence,
                    "ocr_endpoint_url": "http://127.0.0.1:8200",
                }
            )
        )
        try:
            service = worker.read_image_text_service
            assert (service is not None) is enabled
            if service is not None:
                assert service.originals is worker.open_original_service
                assert service.reader.max_pdf_pages == base.max_pdf_pages
                assert isinstance(service.store, PostgresImageTextStore)
                kept = worker.object_storage if evidence else None
                assert service.store.page_images is kept
        finally:
            worker.close()


def test_archive_search_reads_image_text_only_when_enabled(tmp_path: Path) -> None:
    settings = make_api_settings(tmp_path / "objects")
    for enabled in (False, True):
        api = build_api_container(settings.model_copy(update={"pdf_image_text": enabled}))
        try:
            assert (api.search_archive_service._image_text is not None) is enabled
        finally:
            api.close()
