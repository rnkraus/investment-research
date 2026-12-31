"""Reuse validated document embeddings before reserving any provider spend."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from typing import Protocol
from uuid import UUID

from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.search.application import validate_embedding_response
from investment_research.modules.search.contracts import (
    M1_EMBEDDING_DIMENSIONS,
    EmbeddingInput,
    EmbeddingPurpose,
    EmbeddingRequest,
    EmbeddingResult,
    EmbeddingVector,
)

type Values = tuple[float, ...]


@dataclass(frozen=True, slots=True)
class CacheScope:
    context: WorkspaceContext
    run_id: UUID
    # Comparisons must use the active set. Indexing must own the processing lease.
    lease_id: UUID | None = None
    version_id: UUID | None = None
    embedding_config_version: str | None = None


class DocumentEmbeddingCache(Protocol):
    def read(self, scope: CacheScope, keys: set[bytes]) -> dict[bytes, Values]: ...

    def write(self, scope: CacheScope, values: dict[bytes, Values]) -> None: ...


def embed_documents(
    cache: DocumentEmbeddingCache,
    scope: CacheScope,
    request: EmbeddingRequest,
    *,
    provider: str,
    model: str,
    embed_missing: Callable[[EmbeddingRequest], EmbeddingResult],
) -> EmbeddingResult:
    """Keep vector identity separate from chunk, run, ranking and citation identities."""
    if (
        not provider
        or not model
        or any(item.purpose != EmbeddingPurpose.DOCUMENT for item in request.inputs)
    ):
        raise ValueError("invalid document embedding scope")
    profile = json.dumps(
        [
            "document-utf8-v1",
            provider,
            model,
            M1_EMBEDDING_DIMENSIONS,
            request.embedding_config_version,
        ],
        separators=(",", ":"),
    ).encode()
    keys = [sha256(profile + item.text.encode("utf-8")).digest() for item in request.inputs]
    found = cache.read(scope, set(keys))
    missing: dict[bytes, EmbeddingInput] = {}
    for key, item in zip(keys, request.inputs, strict=True):
        if key not in found:
            missing.setdefault(key, item)
    usage = ProviderUsage(input_units=0, output_units=0)
    if missing:
        subset = EmbeddingRequest(
            inputs=tuple(missing.values()),
            embedding_config_version=request.embedding_config_version,
        )
        response = validate_embedding_response(subset, embed_missing(subset))
        usage = response.usage
        fresh = {k: v.values for k, v in zip(missing, response.vectors, strict=True)}
        cache.write(scope, fresh)
        found.update(fresh)
    return EmbeddingResult(
        vectors=tuple(
            EmbeddingVector(
                input_id=item.input_id,
                values=found[key],
                embedding_config_version=request.embedding_config_version,
            )
            for key, item in zip(keys, request.inputs, strict=True)
        ),
        usage=usage,
    )
