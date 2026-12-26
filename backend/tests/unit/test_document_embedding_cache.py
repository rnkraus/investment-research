"""Synthetic provider calls and bounded document-only reuse."""

from dataclasses import dataclass, field, replace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from investment_research.modules.search.application import EmbeddingResponseContractError
from investment_research.modules.search.contracts import (
    EmbeddingInput,
    EmbeddingPurpose,
    EmbeddingRequest,
    EmbeddingResult,
)
from investment_research.modules.search.embedding_cache import CacheScope, Values, embed_documents
from tests.unit.test_processing_indexing import (
    EMBEDDING_CONFIG_VERSION,
    RecordingEmbeddingProvider,
    make_chunk,
    make_context,
    make_run,
    make_service,
)


@dataclass
class Cache:
    data: dict[bytes, Values] = field(default_factory=dict)

    def read(self, scope: CacheScope, keys: set[bytes]) -> dict[bytes, Values]:
        return {key: self.data[key] for key in keys if key in self.data}

    def write(self, scope: CacheScope, values: dict[bytes, Values]) -> None:
        self.data.update(values)


def test_index_reuses_unchanged_text_but_always_writes_current_ids() -> None:
    service, provider, writer, _, executor = make_service()
    cache = Cache()
    service = replace(service, embedding_cache=cache)
    original = [make_chunk(i) for i in range(3)]
    updated = [
        make_chunk(4, text=original[2].text),
        make_chunk(5, text="changed"),
        make_chunk(6, text=original[0].text),
        make_chunk(7, text="changed"),
    ]
    first = service.index(make_context(), make_run(), original)
    second = service.index(make_context(), make_run(), updated)
    assert service.index(make_context(), make_run(), updated) == second
    assert len(provider.calls) == executor.execute.call_count == 2
    assert len(provider.calls[0].inputs) == 3
    assert [i.text for i in provider.calls[1].inputs] == ["changed"]
    assert executor.execute.call_args.args[1].maximum_usage.input_units == len(b"changed")
    assert len(cache.data) == 4
    assert set(first.vector_ids).isdisjoint(second.vector_ids)
    assert len(second.vector_ids) == 4
    assert len(writer.upsert_calls) == len(writer.fetch_calls) == 3


def test_cache_key_depends_on_exact_input_and_profile() -> None:
    cache = Cache()
    provider = RecordingEmbeddingProvider()

    def run(
        text: str,
        *,
        model: str = "m",
        source: str = "openai",
        config: str = EMBEDDING_CONFIG_VERSION,
    ) -> EmbeddingResult:
        return embed_documents(
            cache,
            CacheScope(make_context(), uuid4()),
            EmbeddingRequest(
                embedding_config_version=config,
                inputs=(
                    EmbeddingInput(input_id=uuid4(), text=text, purpose=EmbeddingPurpose.DOCUMENT),
                ),
            ),
            provider=source,
            model=model,
            embed_missing=provider.embed,
        )

    first = run("Résumé")
    second = run("Résumé")
    assert first.vectors[0].input_id != second.vectors[0].input_id
    assert len(provider.calls) == 1
    run("Résumé ")
    run("Résumé", source="other")
    run("Résumé", model="other")
    run("Résumé", config="new-profile")
    assert len(provider.calls) == 5


def test_cache_rejects_query_before_access_and_wrong_order_before_store() -> None:
    cache = Mock()
    cache.read.return_value = {}
    provider = RecordingEmbeddingProvider(reverse_response=True)

    def run(purpose: EmbeddingPurpose) -> None:
        embed_documents(
            cache,
            CacheScope(make_context(), uuid4()),
            EmbeddingRequest(
                embedding_config_version=EMBEDDING_CONFIG_VERSION,
                inputs=tuple(
                    EmbeddingInput(input_id=uuid4(), text=text, purpose=purpose)
                    for text in ("One", "Two")
                ),
            ),
            provider="openai",
            model="m",
            embed_missing=provider.embed,
        )

    with pytest.raises(ValueError, match="scope"):
        run(EmbeddingPurpose.QUERY)
    cache.read.assert_not_called()
    assert not provider.calls
    with pytest.raises(EmbeddingResponseContractError):
        run(EmbeddingPurpose.DOCUMENT)
    cache.write.assert_not_called()
