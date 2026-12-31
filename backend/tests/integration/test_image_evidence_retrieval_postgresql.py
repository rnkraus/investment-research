"""Find, qualify and show rows read from images beside the searched text layer."""

from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import Engine, select, update

from investment_research.infrastructure.database.session import (
    create_session_factory,
    transactional_session,
)
from investment_research.infrastructure.evidence.cited_images import StoredCitedImageReader
from investment_research.infrastructure.evidence.postgresql import (
    PostgresCanonicalEvidenceSourceReader,
)
from investment_research.infrastructure.evidence.sec_members import selected_members
from investment_research.infrastructure.object_storage.local import LocalObjectStorage
from investment_research.infrastructure.search.postgresql import PostgresLexicalSearch
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.evidence.application import ValidateGeneratedAnswerService
from investment_research.modules.evidence.domain import EvidenceSpan
from investment_research.modules.evidence.persistence import EvidenceSpanRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.application import M1_PROCESSING_PROFILE
from investment_research.modules.processing.domain import ProcessingState
from investment_research.modules.processing.persistence import ChunkRow, ChunkSetRow
from investment_research.modules.research.citable_unit_contracts import CitableUnitError
from investment_research.modules.search.application import build_lexical_search_query
from investment_research.modules.search.contracts import (
    DenseQualificationRequest,
    LexicalSearchHit,
    image_evidence_selector_version,
)
from investment_research.modules.search.domain import (
    RetrievalCandidate,
    RetrievalFilters,
    RetrievalMode,
    RetrievalOrigin,
    RetrievalRun,
)
from investment_research.modules.search.page_context import PAGE_SELECTOR_VERSION
from tests.integration.factories import (
    FIXTURE_TIME,
    ResearchSource,
    RetrievalResultFixture,
    make_searchable_research_source,
    persist_research_source,
    persist_retrieval_result,
)
from tests.integration.test_image_evidence_postgresql import (
    MARGIN,
    blocks_of,
    make_reading,
    publish,
)

QUESTION = "What was the zephyrine margin in March?"
ROW = "Zephyrine margin | March 2026: 1,234.5"


def published_source(engine: Engine, label: str, storage: LocalObjectStorage) -> ResearchSource:
    """Store a searchable document with one row that was read from an image on page 3."""
    source = make_searchable_research_source(
        label=label,
        primary_text="Orders grew in every region.",
        lexical_config_version=M1_PROCESSING_PROFILE.lexical_config_version,
    )
    source = replace(
        source,
        processing_run=source.processing_run.model_copy(
            update={
                "state": ProcessingState.SEARCHABLE,
                "embedding_config_version": M1_PROCESSING_PROFILE.embedding_config_version,
                "dense_index_config_version": M1_PROCESSING_PROFILE.dense_index_config_version,
            }
        ),
    )
    persist_research_source(engine, source)
    publish(engine, source, storage, make_reading(3))
    return source


def find(
    engine: Engine,
    context: WorkspaceContext,
    question: str = QUESTION,
    *,
    filters: RetrievalFilters | None = None,
    embedding: str = M1_PROCESSING_PROFILE.embedding_config_version,
) -> tuple[LexicalSearchHit, ...]:
    query = build_lexical_search_query(
        query_text=question,
        filters=filters or RetrievalFilters(),
        lexical_config_version=M1_PROCESSING_PROFILE.lexical_config_version,
        candidate_limit=10,
    )
    index = DenseQualificationRequest(
        provider_hits=(),
        filters=query.filters,
        lexical_config_version=query.lexical_config_version,
        embedding_config_version=embedding,
        dense_index_config_version=M1_PROCESSING_PROFILE.dense_index_config_version,
    )
    with create_session_factory(engine)() as session:
        reader = PostgresLexicalSearch(session)
        # The text search never returns a reading of an image.
        assert SourceLocatorKind.PDF_IMAGE_REGION not in {
            hit.source_locator_kind for hit in reader.search(context, query)
        }
        return reader.image_evidence(context, query, index)


def deactivate_text_layer(engine: Engine, source: ResearchSource) -> None:
    with transactional_session(create_session_factory(engine)) as session:
        session.execute(
            update(ChunkSetRow).where(ChunkSetRow.id == source.chunk_set.id).values(is_active=False)
        )


def select_row(engine: Engine, source: ResearchSource) -> RetrievalResultFixture:
    """Record a search that added the row to the selection of an answer."""
    (block,) = blocks_of(engine, source)
    with create_session_factory(engine)() as session:
        chunk_id = session.scalar(
            select(ChunkRow.id).where(ChunkRow.structure_block_id == block.id)
        )
    assert chunk_id is not None
    completed = FIXTURE_TIME + timedelta(hours=2)
    run = RetrievalRun(
        id=uuid4(),
        workspace_id=source.context.workspace_id,
        research_request_id=source.request.id,
        query_text=source.request.question,
        normalized_query="zephyrine margin",
        filters=RetrievalFilters(),
        mode=RetrievalMode.DUAL_LANE,
        lexical_config_version=M1_PROCESSING_PROFILE.lexical_config_version,
        embedding_config_version=M1_PROCESSING_PROFILE.embedding_config_version,
        dense_index_config_version=M1_PROCESSING_PROFILE.dense_index_config_version,
        selector_config_version=image_evidence_selector_version(PAGE_SELECTOR_VERSION),
        lexical_candidate_limit=10,
        dense_candidate_limit=10,
        context_chunk_limit=8,
        context_character_limit=10_000,
        started_at=completed,
        completed_at=completed,
    )
    candidate = RetrievalCandidate(
        id=uuid4(),
        workspace_id=source.context.workspace_id,
        retrieval_run_id=run.id,
        chunk_id=chunk_id,
        origin=RetrievalOrigin.STRUCTURED,
        rank=1,
        raw_score=1.0,
        selection_rank=1,
        created_at=completed,
    )
    result = RetrievalResultFixture(run=run, candidates=(candidate,))
    persist_retrieval_result(engine, source, result)
    return result


def test_rows_are_found_only_in_scope_and_beside_the_searched_text_layer(
    integration_database_engine: Engine, tmp_path: Path
) -> None:
    engine = integration_database_engine
    storage = LocalObjectStorage(tmp_path)
    source = published_source(engine, "Image rows", storage)
    published_source(engine, "Image rows foreign", storage)
    context, document_id = source.context, source.document.id

    (hit,) = find(engine, context)
    assert (hit.document_id, hit.page_number, hit.text) == (document_id, 3, ROW)
    assert hit.source_locator_kind is SourceLocatorKind.PDF_IMAGE_REGION
    assert find(engine, context, filters=RetrievalFilters(document_ids=(document_id,))) == (hit,)

    assert find(engine, context, filters=RetrievalFilters(document_ids=(uuid4(),))) == ()
    assert find(engine, context, "Which sites are planned?") == ()
    assert find(engine, context, embedding="another-embedding-v1") == ()
    deactivate_text_layer(engine, source)
    assert find(engine, context) == ()


def test_a_selected_row_is_evidence_until_its_text_layer_is_gone(
    integration_database_engine: Engine, tmp_path: Path
) -> None:
    engine = integration_database_engine
    source = published_source(engine, "Image row evidence", LocalObjectStorage(tmp_path))
    context = source.context
    selected = select_row(engine, source)
    target = (selected.run.id, selected.candidates[0].id)
    (block,) = blocks_of(engine, source)
    sessions = create_session_factory(engine)

    with sessions() as session:
        reader = PostgresCanonicalEvidenceSourceReader(session, include_document_attribution=True)
        found = reader.get_source(context, *target)
        (bound,) = selected_members(session, context, selected.run.id, source.request.id)
        foreign = context.model_copy(update={"workspace_id": uuid4()})
        assert reader.get_source(foreign, *target) is None

    assert found is not None and found.image_row is not None
    assert ValidateGeneratedAnswerService.is_source_eligible(context, selected.run.id, found)
    assert (found.chunk_text, found.page_number) == (ROW, 3)
    assert found.table_unit_header == "(in millions)"
    # The text layer names the document. The reading has no opening page of its own.
    assert found.text_run_id == source.processing_run.id != found.processing_run_id
    assert found.document_attribution_context is not None
    assert found.document_attribution_context.processing_run_id == source.processing_run.id
    assert found.document_attribution_context.structure_block_id == source.blocks[0].id
    assert [member.block.id for member in bound.members] == [block.id]

    deactivate_text_layer(engine, source)
    with sessions() as session:
        reader = PostgresCanonicalEvidenceSourceReader(session, include_document_attribution=True)
        assert reader.get_source(context, *target) is None
        with pytest.raises(CitableUnitError):
            selected_members(session, context, selected.run.id, source.request.id)


def test_a_citation_shows_the_stored_image_with_its_value(
    integration_database_engine: Engine, tmp_path: Path
) -> None:
    engine = integration_database_engine
    storage = LocalObjectStorage(tmp_path)
    source = published_source(engine, "Image row view", storage)
    (block,) = blocks_of(engine, source)
    span = EvidenceSpan(
        id=uuid4(),
        workspace_id=source.context.workspace_id,
        document_version_id=source.version.id,
        structure_block_id=block.id,
        source_locator_kind=SourceLocatorKind.PDF_IMAGE_REGION,
        page_number=3,
        source_start_character=None,
        source_end_character=None,
        start_character=0,
        end_character=len(ROW),
        exact_text=ROW,
        text_sha256=sha256(ROW.encode()).hexdigest(),
        created_at=FIXTURE_TIME,
    )
    sessions = create_session_factory(engine)
    with transactional_session(sessions) as session:
        session.add(EvidenceSpanRow.from_domain(span))
    with sessions() as session:
        assert session.get_one(EvidenceSpanRow, span.id).page_number == 3

    reader = StoredCitedImageReader(sessions, storage)
    image = reader.read(source.context, span)
    assert image is not None
    assert (image.page_number, image.regions) == (3, (MARGIN,))
    assert image.image_png == make_reading(3).image.image_png
    assert reader.is_intact(source.context, block.id)
    foreign = source.context.model_copy(update={"workspace_id": uuid4()})
    assert reader.read(foreign, span) is None
    assert not reader.is_intact(foreign, block.id)
