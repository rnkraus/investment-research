"""Application-owned orchestration for bounded document-vector indexing."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from time import monotonic, sleep
from typing import Protocol

from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import (
    ExecuteProviderOperationService,
    ProviderCostPolicy,
    ProviderOperationAttempt,
)
from investment_research.modules.operations.domain import (
    ProviderOperationErrorCode,
    ProviderOperationKind,
    ProviderUsage,
)
from investment_research.modules.processing.domain import Chunk, ProcessingRun, ProcessingState
from investment_research.modules.search.application import (
    EmbeddingResponseContractError,
    build_dense_index_vector,
    validate_embedding_response,
)
from investment_research.modules.search.contracts import (
    M1_EMBEDDING_BATCH_LIMIT,
    M1_EMBEDDING_CHARACTER_LIMIT,
    M1_PROVIDER_MAX_ATTEMPTS,
    M1_PROVIDER_RETRY_DELAY_SECONDS,
    DenseIndexWriteRequest,
    DenseIndexWriteResult,
    DenseVectorId,
    EmbeddingInput,
    EmbeddingPurpose,
    EmbeddingRequest,
    EmbeddingResult,
)
from investment_research.modules.search.embedding_cache import (
    CacheScope,
    DocumentEmbeddingCache,
    embed_documents,
)
from investment_research.modules.search.ports import (
    DenseIndexWriter,
    EmbeddingProvider,
    SearchProviderConfigurationError,
    SearchProviderContractError,
    SearchProviderTransientError,
)

M1_DENSE_INDEX_READINESS_TIMEOUT_SECONDS = 30.0
M1_DENSE_INDEX_POLL_INTERVAL_SECONDS = 0.5

type MonotonicClock = Callable[[], float]
type Sleeper = Callable[[float], None]


class DenseIndexingInputError(ValueError):
    """Reject canonical processing data that cannot form one coherent index operation."""


class DenseIndexReadinessTimeoutError(SearchProviderTransientError):
    """Request a later retry when written vectors do not become visible in time."""


@dataclass(frozen=True, slots=True)
class DocumentIndexingResult:
    """Describe one completed document-index operation without provider response objects."""

    vector_ids: tuple[DenseVectorId, ...]
    batch_count: int


@dataclass(frozen=True, slots=True)
class DocumentEmbeddingAccountingProfile:
    """Provider identity and reviewed unit pricing for document embeddings."""

    provider: str
    model: str
    cost_policy: ProviderCostPolicy


class EmbeddingText(Protocol):
    @property
    def text(self) -> str: ...


def embedding_input_bytes(items: Sequence[EmbeddingText]) -> int:
    return sum(len(item.text.encode("utf-8")) for item in items)


def document_embedding_batches[T: EmbeddingText](chunks: Sequence[T]) -> tuple[tuple[T, ...], ...]:
    """Pack stable batches under both the item and total-character limits."""

    batches: list[tuple[T, ...]] = []
    current_batch: list[T] = []
    current_characters = 0
    for chunk in chunks:
        chunk_characters = len(chunk.text)
        if chunk_characters > M1_EMBEDDING_CHARACTER_LIMIT:
            raise DenseIndexingInputError("one canonical chunk exceeds the embedding limit")
        if current_batch and (
            len(current_batch) == M1_EMBEDDING_BATCH_LIMIT
            or current_characters + chunk_characters > M1_EMBEDDING_CHARACTER_LIMIT
        ):
            batches.append(tuple(current_batch))
            current_batch = []
            current_characters = 0
        current_batch.append(chunk)
        current_characters += chunk_characters
    if current_batch:
        batches.append(tuple(current_batch))
    return tuple(batches)


@dataclass(frozen=True, slots=True)
class IndexActiveChunksService:
    """Embed and index one run's active canonical chunks outside database transactions."""

    embedding_provider: EmbeddingProvider
    dense_index_writer: DenseIndexWriter
    provider_operation_executor: ExecuteProviderOperationService
    embedding_accounting: DocumentEmbeddingAccountingProfile
    readiness_timeout_seconds: float = M1_DENSE_INDEX_READINESS_TIMEOUT_SECONDS
    poll_interval_seconds: float = M1_DENSE_INDEX_POLL_INTERVAL_SECONDS
    retry_delay_seconds: float = M1_PROVIDER_RETRY_DELAY_SECONDS
    monotonic_clock: MonotonicClock = monotonic
    sleeper: Sleeper = sleep
    embedding_cache: DocumentEmbeddingCache | None = None

    def __post_init__(self) -> None:
        """Reject policies that would remove or exceed the frozen M1 bounds."""

        if not 0 < self.readiness_timeout_seconds <= M1_DENSE_INDEX_READINESS_TIMEOUT_SECONDS:
            raise ValueError("dense-index readiness timeout must be between 0 and 30 seconds")
        if not 0 < self.poll_interval_seconds <= self.readiness_timeout_seconds:
            raise ValueError("dense-index poll interval must fit inside the readiness timeout")
        if not 0 <= self.retry_delay_seconds <= self.readiness_timeout_seconds:
            raise ValueError("provider retry delay must fit inside the readiness timeout")

    def index(
        self,
        context: WorkspaceContext,
        run: ProcessingRun,
        chunks: Sequence[Chunk],
    ) -> DocumentIndexingResult:
        """Create deterministic visible vectors for one leased M1 processing run."""

        ordered_chunks = self._validate_and_order_chunks(context, run, chunks)
        vector_ids: list[DenseVectorId] = []
        batch_count = 0

        for chunk_batch in document_embedding_batches(ordered_chunks):
            request = EmbeddingRequest(
                inputs=tuple(
                    EmbeddingInput(
                        input_id=chunk.id,
                        text=chunk.text,
                        purpose=EmbeddingPurpose.DOCUMENT,
                    )
                    for chunk in chunk_batch
                ),
                embedding_config_version=run.embedding_config_version,
            )
            if self.embedding_cache is None:
                embedding_result = self._embed_with_retry(context, run, request)
            else:
                embedding_result = embed_documents(
                    self.embedding_cache,
                    CacheScope(
                        context,
                        run.id,
                        run.lease_id,
                        run.document_version_id,
                        run.embedding_config_version,
                    ),
                    request,
                    provider=self.embedding_accounting.provider,
                    model=self.embedding_accounting.model,
                    embed_missing=lambda subset: self._embed_with_retry(context, run, subset),
                )
            embeddings = embedding_result.vectors
            vectors = tuple(
                build_dense_index_vector(
                    context,
                    chunk_id=chunk.id,
                    document_version_id=chunk.document_version_id,
                    chunk_set_id=chunk.chunk_set_id,
                    embedding=embedding,
                    dense_index_config_version=run.dense_index_config_version,
                )
                for chunk, embedding in zip(chunk_batch, embeddings, strict=True)
            )
            write_request = DenseIndexWriteRequest(
                vectors=vectors,
                dense_index_config_version=run.dense_index_config_version,
            )
            write_result = self._upsert_with_retry(context, write_request)
            expected_ids = tuple(vector.vector_id for vector in vectors)
            if write_result.vector_ids != expected_ids:
                raise SearchProviderContractError(
                    "dense index provider acknowledged unexpected vector identities"
                )
            vector_ids.extend(expected_ids)
            batch_count += 1

        completed_ids = tuple(vector_ids)
        self._await_visibility(context, completed_ids)
        return DocumentIndexingResult(
            vector_ids=completed_ids,
            batch_count=batch_count,
        )

    @staticmethod
    def _validate_and_order_chunks(
        context: WorkspaceContext,
        run: ProcessingRun,
        chunks: Sequence[Chunk],
    ) -> tuple[Chunk, ...]:
        """Require one scoped leased run and one internally coherent active chunk set."""

        if run.workspace_id != context.workspace_id:
            raise DenseIndexingInputError("processing run is outside the trusted workspace")
        if run.state not in {ProcessingState.LEXICAL_READY, ProcessingState.INDEXING}:
            raise DenseIndexingInputError("dense indexing requires a ready or indexing run")
        if not run.dense_indexing_enabled:
            raise DenseIndexingInputError("processing run has dense indexing disabled")
        if run.lease_id is None:
            raise DenseIndexingInputError("dense indexing requires an owned processing lease")

        ordered_chunks = tuple(sorted(chunks, key=lambda chunk: (chunk.ordinal, chunk.id)))
        if not ordered_chunks:
            raise DenseIndexingInputError("dense indexing requires active canonical chunks")
        chunk_ids = tuple(chunk.id for chunk in ordered_chunks)
        if len(chunk_ids) != len(set(chunk_ids)):
            raise DenseIndexingInputError("active canonical chunk IDs must be unique")
        if len({chunk.chunk_set_id for chunk in ordered_chunks}) != 1:
            raise DenseIndexingInputError("active canonical chunks must share one chunk set")
        if any(
            chunk.workspace_id != context.workspace_id
            or chunk.processing_run_id != run.id
            or chunk.document_version_id != run.document_version_id
            for chunk in ordered_chunks
        ):
            raise DenseIndexingInputError(
                "active canonical chunks do not belong to the processing run"
            )
        return ordered_chunks

    def _embed_with_retry(
        self,
        context: WorkspaceContext,
        run: ProcessingRun,
        request: EmbeddingRequest,
    ) -> EmbeddingResult:
        """Own the two-attempt M1 embedding retry policy above a retry-free adapter."""

        for attempt in range(M1_PROVIDER_MAX_ATTEMPTS):
            try:
                return self.provider_operation_executor.execute(
                    context,
                    ProviderOperationAttempt(
                        correlation_id=run.id,
                        research_request_id=None,
                        processing_run_id=run.id,
                        operation=ProviderOperationKind.DOCUMENT_EMBEDDING,
                        provider=self.embedding_accounting.provider,
                        model=self.embedding_accounting.model,
                        configuration_version=request.embedding_config_version,
                        maximum_usage=ProviderUsage(
                            input_units=embedding_input_bytes(request.inputs),
                            output_units=0,
                        ),
                        cost_policy=self.embedding_accounting.cost_policy,
                    ),
                    lambda: validate_embedding_response(
                        request,
                        self.embedding_provider.embed(request),
                    ),
                    lambda result: result.usage,
                    self._classify_embedding_error,
                )
            except SearchProviderTransientError:
                if attempt + 1 == M1_PROVIDER_MAX_ATTEMPTS:
                    raise
                self.sleeper(self.retry_delay_seconds)
        raise RuntimeError("embedding retry loop terminated without a result")

    @staticmethod
    def _classify_embedding_error(error: Exception) -> ProviderOperationErrorCode:
        """Map document-embedding failures to content-free canonical categories."""

        if isinstance(error, SearchProviderTransientError):
            return ProviderOperationErrorCode.UNAVAILABLE
        if isinstance(error, (SearchProviderContractError, EmbeddingResponseContractError)):
            return ProviderOperationErrorCode.CONTRACT
        if isinstance(error, SearchProviderConfigurationError):
            return ProviderOperationErrorCode.CONFIGURATION
        return ProviderOperationErrorCode.UNAVAILABLE

    def _upsert_with_retry(
        self,
        context: WorkspaceContext,
        request: DenseIndexWriteRequest,
    ) -> DenseIndexWriteResult:
        """Own the two-attempt M1 upsert retry policy above a retry-free adapter."""

        for attempt in range(M1_PROVIDER_MAX_ATTEMPTS):
            try:
                return self.dense_index_writer.upsert(context, request)
            except SearchProviderTransientError:
                if attempt + 1 == M1_PROVIDER_MAX_ATTEMPTS:
                    raise
                self.sleeper(self.retry_delay_seconds)
        raise RuntimeError("dense-index retry loop terminated without a result")

    def _await_visibility(
        self,
        context: WorkspaceContext,
        vector_ids: tuple[DenseVectorId, ...],
    ) -> None:
        """Poll bounded fetch batches until every deterministic identity is visible."""

        deadline = self.monotonic_clock() + self.readiness_timeout_seconds
        pending = set(vector_ids)
        transient_failures = 0
        while pending:
            requested_ids = tuple(vector_id for vector_id in vector_ids if vector_id in pending)
            try:
                for offset in range(0, len(requested_ids), M1_EMBEDDING_BATCH_LIMIT):
                    batch = requested_ids[offset : offset + M1_EMBEDDING_BATCH_LIMIT]
                    remaining = deadline - self.monotonic_clock()
                    if remaining <= 0:
                        raise DenseIndexReadinessTimeoutError(
                            "dense index visibility deadline expired"
                        )
                    visible = tuple(
                        self.dense_index_writer.fetch_visible(
                            context, batch, timeout_seconds=remaining
                        )
                    )
                    if self.monotonic_clock() >= deadline:
                        raise DenseIndexReadinessTimeoutError(
                            "dense index visibility deadline expired"
                        )
                    if not set(visible).issubset(batch):
                        raise SearchProviderContractError(
                            "dense index provider returned unexpected visible identities"
                        )
                    pending.difference_update(visible)
                transient_failures = 0
            except SearchProviderTransientError:
                transient_failures += 1
                if transient_failures >= M1_PROVIDER_MAX_ATTEMPTS:
                    raise

            if not pending:
                return
            remaining = deadline - self.monotonic_clock()
            if remaining <= 0:
                raise DenseIndexReadinessTimeoutError("dense index visibility deadline expired")
            self.sleeper(min(self.poll_interval_seconds, remaining))
