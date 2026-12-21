"""Tests for strict, versioned M0.0 API contracts."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from pydantic import TypeAdapter, ValidationError

from investment_research.api.contracts import (
    ContextPassage,
    DocumentMetadataInput,
    EvidenceHtmlBlockLocator,
    EvidencePdfPageLocator,
    EvidenceSpanResult,
    ResearchContextEvent,
    ResearchRequestContext,
    ResearchRequestInput,
    ResearchStreamEvent,
)
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.research.domain import TemporalMode


def test_selected_context_requires_unique_bounded_sources() -> None:
    source = ContextPassage(
        retrieval_candidate_id=uuid4(),
        chunk_id=uuid4(),
        document_id=uuid4(),
        document_version_id=uuid4(),
        structure_block_id=uuid4(),
        source_locator_kind=SourceLocatorKind.TEXT_PASSAGE,
        text="Synthetic passage.",
    )
    request_id = uuid4()
    assert ResearchContextEvent(research_request_id=request_id, sources=()).sources == ()
    assert ResearchContextEvent(research_request_id=request_id, sources=(source,)).sources == (
        source,
    )
    with pytest.raises(ValidationError, match="unique"):
        ResearchContextEvent(research_request_id=request_id, sources=(source, source))
    with pytest.raises(ValidationError, match="character limit"):
        ResearchContextEvent(
            research_request_id=request_id,
            sources=(source.model_copy(update={"text": "x" * 24_001}),),
        )
    with pytest.raises(ValidationError, match="32"):
        ResearchContextEvent(research_request_id=request_id, sources=(source,) * 33)


def test_research_request_rejects_client_workspace_scope() -> None:
    with pytest.raises(ValidationError, match="workspace_id"):
        ResearchRequestInput.model_validate(
            {
                "question": "What did management report?",
                "workspace_id": "00000000-0000-4000-8000-000000000099",
            }
        )


def test_research_request_defaults_to_current_archive_state() -> None:
    request = ResearchRequestInput(question="What did management report?")

    assert request.context == ResearchRequestContext(
        temporal_mode=TemporalMode.CURRENT,
        cutoff_at=None,
    )


@pytest.mark.parametrize(
    "temporal_mode",
    [TemporalMode.PUBLIC_KNOWLEDGE, TemporalMode.PERSONAL_ARCHIVE],
)
def test_historical_research_request_requires_cutoff(temporal_mode: TemporalMode) -> None:
    with pytest.raises(ValidationError, match="historical temporal mode requires cutoff_at"):
        ResearchRequestContext(temporal_mode=temporal_mode)


def test_current_research_request_rejects_cutoff() -> None:
    with pytest.raises(ValidationError, match="CURRENT temporal mode must not define cutoff_at"):
        ResearchRequestContext(
            temporal_mode=TemporalMode.CURRENT,
            cutoff_at=datetime(2025, 12, 31, tzinfo=UTC),
        )


def test_historical_research_request_accepts_explicit_cutoff() -> None:
    cutoff = datetime(2025, 12, 31, tzinfo=UTC)

    context = ResearchRequestContext(
        temporal_mode=TemporalMode.PUBLIC_KNOWLEDGE,
        cutoff_at=cutoff,
    )

    assert context.cutoff_at == cutoff


def test_document_language_metadata_is_extensible_beyond_english() -> None:
    metadata = DocumentMetadataInput(title=" Annual report ", language="de-DE")

    assert metadata.title == "Annual report"
    assert metadata.language == "de-DE"


def test_evidence_span_requires_an_ordered_source_range() -> None:
    with pytest.raises(ValidationError, match="end_character"):
        EvidenceSpanResult(
            evidence_span_id=UUID("00000000-0000-4000-8000-000000000010"),
            document_id=UUID("00000000-0000-4000-8000-000000000011"),
            document_version_id=UUID("00000000-0000-4000-8000-000000000012"),
            document_title="Synthetic earnings brief",
            start_character=20,
            end_character=20,
            exact_text="Revenue increased.",
            text_sha256="a" * 64,
            locator=EvidencePdfPageLocator(page=1),
            viewer_url="/sources/00000000-0000-4000-8000-000000000010",
        )


def test_stream_event_discriminator_rejects_unknown_event_types() -> None:
    adapter: TypeAdapter[ResearchStreamEvent] = TypeAdapter(ResearchStreamEvent)

    with pytest.raises(ValidationError, match="event"):
        adapter.validate_python(
            {
                "schema_version": "1.0",
                "research_request_id": "00000000-0000-4000-8000-000000000020",
                "event": "answer.raw-token",
            }
        )


def test_html_span_api_contract() -> None:
    block = uuid4()
    data = dict(
        evidence_span_id=uuid4(),
        document_id=uuid4(),
        document_version_id=uuid4(),
        document_title="Exhibit",
        start_character=2,
        end_character=5,
        exact_text="12%",
        text_sha256="b" * 64,
        locator={"kind": "HTML_BLOCK", "structure_block_id": block},
        viewer_url="/sources/example",
    )
    assert EvidenceSpanResult.model_validate(data).locator == EvidenceHtmlBlockLocator(
        structure_block_id=block
    )
    for invalid in (
        {"end_character": 6},
        {"locator": {"kind": "HTML_BLOCK"}},
        {"locator": {"kind": "HTML_BLOCK", "structure_block_id": block, "page": 1}},
    ):
        with pytest.raises(ValidationError):
            EvidenceSpanResult.model_validate({**data, **invalid})
