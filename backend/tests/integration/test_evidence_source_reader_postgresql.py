"""PostgreSQL integration tests for canonical evidence-source reloading."""

from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import Engine

from investment_research.infrastructure.database.document_source_attribution import (
    PostgresDocumentSourceAttributionWriter,
)
from investment_research.infrastructure.database.session import create_session_factory
from investment_research.infrastructure.evidence.postgresql import (
    PostgresCanonicalEvidenceSourceReader,
)
from investment_research.modules.documents.source_attribution import (
    ReplaceDocumentSourceAttribution,
)
from investment_research.modules.evidence.contracts import M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION
from investment_research.modules.processing.persistence import (
    SqlAlchemyProcessingRepository,
    StructureBlockRow,
)
from tests.integration.factories import (
    make_research_source,
    make_retrieval_result,
    persist_research_source,
    persist_retrieval_result,
)


def test_reader_reloads_complete_canonical_candidate_state(
    integration_database_engine: Engine,
) -> None:
    source = make_research_source(label="Canonical Evidence Source")
    retrieval = make_retrieval_result(source)
    persist_research_source(integration_database_engine, source)
    persist_retrieval_result(integration_database_engine, source, retrieval)
    candidate = retrieval.candidates[0]

    session_factory = create_session_factory(integration_database_engine)
    with session_factory() as session:
        result = PostgresCanonicalEvidenceSourceReader(session).get_source(
            source.context,
            retrieval.run.id,
            candidate.id,
        )

    assert result is not None
    assert result.workspace_id == source.context.workspace_id
    assert result.retrieval_candidate_id == candidate.id
    assert result.retrieval_run_id == retrieval.run.id
    assert result.origin == candidate.origin
    assert result.chunk_id == source.chunks[0].id
    assert result.chunk_text == source.chunks[0].text
    assert result.chunk_set_is_active is True
    assert result.chunk_set_lexical_config_version == source.chunk_set.lexical_config_version
    assert result.processing_state == source.processing_run.state
    assert result.processing_lexical_config_version == source.processing_run.lexical_config_version
    assert result.document_id == source.document.id
    assert result.document_lifecycle_state == source.document.lifecycle_state
    assert result.document_current_version_id == source.document.current_version_id
    assert result.document_version_id == source.version.id
    assert result.version_available_at == source.version.available_at
    assert result.version_captured_at == source.version.captured_at
    assert result.structure_block_id == source.blocks[0].id
    assert result.page_number == source.blocks[0].page_number
    assert result.structure_block_text == source.blocks[0].text
    assert result.retrieval_filters == retrieval.run.filters
    assert result.retrieval_lexical_config_version == retrieval.run.lexical_config_version
    assert result.processing_run_id == source.processing_run.id
    assert result.document_attribution_context is None


@pytest.mark.parametrize("multiple", [False, True])
def test_reader_rechecks_current_attribution_before_using_a_candidate(
    integration_database_engine: Engine,
    multiple: bool,
) -> None:
    source = make_research_source(label="Canonical attribution filter")
    source = replace(source, version=source.version.model_copy(update={"username": "@Grid_IR"}))
    retrieval = make_retrieval_result(source)
    filters = retrieval.run.filters.model_copy(
        update={"source_authors": ("Another Author",), "source_handles": ("@other", "@grid_ir")}
        if multiple
        else {"source_attribution": "@grid_ir", "source_attribution_kind": "handle"}
    )
    retrieval = replace(retrieval, run=retrieval.run.model_copy(update={"filters": filters}))
    persist_research_source(integration_database_engine, source)
    persist_retrieval_result(integration_database_engine, source, retrieval)
    factory = create_session_factory(integration_database_engine)
    target = (source.context, retrieval.run.id, retrieval.candidates[0].id)

    with factory() as session:
        assert PostgresCanonicalEvidenceSourceReader(session).get_source(*target) is not None

    PostgresDocumentSourceAttributionWriter(factory).replace(
        source.context,
        source.document.id,
        ReplaceDocumentSourceAttribution(
            document_version_id=source.version.id, author_name="Grid IR", username="@Grid_IRextra"
        ),
    )
    with factory() as session:
        assert PostgresCanonicalEvidenceSourceReader(session).get_source(*target) is None


@pytest.mark.parametrize(
    ("header", "additional_headers"),
    [
        ("Northstar Grid Analytics\nCapacity Update\nPublished July 22, 2026", ()),
        (
            "Corrected Transcript",
            (
                "Transcript service",
                "Northstar Grid Analytics Earnings Call",
                "Other company mentioned in a note",
            ),
        ),
        ("🌱" * 801, ("Excluded by the character limit",)),
    ],
    ids=["single-cover-block", "split-cover", "character-limit"],
)
def test_document_context_reads_bounded_cover_only_from_the_candidate_processing_run(
    integration_database_engine: Engine,
    header: str,
    additional_headers: tuple[str, ...],
) -> None:
    source = make_research_source(label="Document Attribution")
    first_text = f" \n{header}\n\nOriginal body."
    first = source.blocks[0].model_copy(
        update={"text": first_text, "end_character": len(first_text)}
    )
    additional = tuple(
        first.model_copy(
            update={
                "id": uuid4(),
                "ordinal": ordinal,
                "text": text,
                "end_character": len(text),
            }
        )
        for ordinal, text in enumerate(additional_headers, 1)
    )
    quote_block = source.blocks[1].model_copy(update={"ordinal": len(additional) + 1})
    source = replace(
        source,
        blocks=(first, *additional, quote_block),
        chunks=(
            source.chunks[0].model_copy(update={"text": first_text}),
            source.chunks[1],
        ),
    )
    retrieval = make_retrieval_result(source)
    persist_research_source(integration_database_engine, source)
    persist_retrieval_result(integration_database_engine, source, retrieval)
    candidate = retrieval.candidates[1]
    session_factory = create_session_factory(integration_database_engine)
    # A different processing output for the same version must never provide the prefix.
    decoy_run = source.processing_run.model_copy(update={"id": uuid4()})
    decoy_text = "Different report identity."
    decoy_block = first.model_copy(
        update={
            "id": uuid4(),
            "processing_run_id": decoy_run.id,
            "text": decoy_text,
            "end_character": len(decoy_text),
        }
    )
    with session_factory.begin() as session:
        SqlAlchemyProcessingRepository(session).add_run(source.context, decoy_run)
        session.flush()
        session.add(StructureBlockRow(**decoy_block.model_dump()))
    with session_factory() as session:
        reader = PostgresCanonicalEvidenceSourceReader(session, include_document_attribution=True)
        result = reader.get_source(source.context, retrieval.run.id, candidate.id)
        foreign_context = source.context.model_copy(update={"workspace_id": uuid4()})
        assert reader.get_source(foreign_context, retrieval.run.id, candidate.id) is None

    assert result is not None
    attribution = result.document_attribution_context
    assert attribution is not None
    assert attribution.policy_version == M1_5_DOCUMENT_ATTRIBUTION_POLICY_VERSION
    assert attribution.workspace_id == source.context.workspace_id
    assert attribution.document_id == source.document.id
    assert attribution.document_version_id == source.version.id
    assert attribution.processing_run_id == source.processing_run.id
    assert attribution.structure_block_id == first.id != result.structure_block_id
    assert attribution.text == header[:800]
    assert first.text[attribution.start_character : attribution.end_character] == attribution.text
    expected_additional = additional[:2] if len(header) < 800 else ()
    assert attribution.structure_block_ids == (
        first.id,
        *(block.id for block in expected_additional),
    )
    assert attribution.support_text == "\n\n".join(
        (header[:800], *(block.text for block in expected_additional))
    )
    for selected_range, block in zip(
        attribution.additional_ranges, expected_additional, strict=True
    ):
        assert (
            block.text[selected_range.start_character : selected_range.end_character]
            == selected_range.text
        )
    assert result.structure_block_text == quote_block.text


def test_reader_finds_table_labels_only_in_the_candidate_processing_run(
    integration_database_engine: Engine,
) -> None:
    source = make_research_source(label="Continued table")
    labels = "Three Months Ended June 30,\n2031 2030\n"
    texts = (
        f"Statements of Operations (in millions)\n{labels}Gross sales 910 820",
        "Net other items (12) 35",
    )
    # The numbers of the labels, then the values of the rows in the same two columns.
    edges = ((100, 6_000, 8_000, 6_000, 8_000), (6_000, 8_000))
    blocks = tuple(
        block.model_copy(update={"text": text, "end_character": len(text), "value_edges": each})
        for block, text, each in zip(source.blocks, texts, edges, strict=True)
    )
    source = replace(
        source,
        blocks=blocks,
        chunks=tuple(
            chunk.model_copy(update={"text": text})
            for chunk, text in zip(source.chunks, texts, strict=True)
        ),
    )
    retrieval = make_retrieval_result(source)
    persist_research_source(integration_database_engine, source)
    persist_retrieval_result(integration_database_engine, source, retrieval)
    target = (source.context, retrieval.run.id, retrieval.candidates[1].id)
    # Another processing output of the same version must never supply the labels.
    decoy_run = source.processing_run.model_copy(update={"id": uuid4()})
    decoy_text = texts[0].replace("June 30", "September 30")
    decoy_block = blocks[1].model_copy(
        update={
            "id": uuid4(),
            "processing_run_id": decoy_run.id,
            "ordinal": 0,
            "text": decoy_text,
            "end_character": len(decoy_text),
        }
    )
    session_factory = create_session_factory(integration_database_engine)
    with session_factory.begin() as session:
        SqlAlchemyProcessingRepository(session).add_run(source.context, decoy_run)
        session.flush()
        session.add(StructureBlockRow(**decoy_block.model_dump()))
    with session_factory() as session:
        plain = PostgresCanonicalEvidenceSourceReader(session).get_source(*target)
        reader = PostgresCanonicalEvidenceSourceReader(session, include_table_pairs=True)
        heading = reader.get_source(source.context, retrieval.run.id, retrieval.candidates[0].id)
        row = reader.get_source(*target)

    assert plain is not None and plain.table_pair is None and plain.block_ordinal is None
    assert heading is not None and heading.table_pair is None
    assert row is not None and row.table_pair is not None
    assert row.table_pair.heading_block_id == blocks[0].id
    assert (heading.block_ordinal, row.block_ordinal) == (blocks[0].ordinal, blocks[1].ordinal)
    assert texts[0][row.table_pair.label_start : row.table_pair.label_end] == labels
    assert row.table_pair.rows_end == len(texts[1])
    assert row.table_pair.columns == (
        "Three Months Ended June 30, 2031",
        "Three Months Ended June 30, 2030",
    )
    assert row.table_pair.checked_columns
    assert row.table_pair.rows[0].values == ("(12)", "35")
    unit = texts[0][row.table_pair.unit_start : row.table_pair.unit_end]
    assert unit == "(in millions)"


def test_reader_refuses_a_heading_if_stored_words_name_other_columns(
    integration_database_engine: Engine,
) -> None:
    source = make_research_source(label="Other columns")
    texts = (
        "Three Months Ended June 30,\n2031 2030\nGross sales 910 820",
        "Group Parent\nNet other items (12) 35",
    )
    edges = ((100, 6_000, 8_000, 6_000, 8_000), (6_000, 8_000))
    names = (None, ((0, 5_500, 6_000), (6, 7_400, 8_000)))
    source = replace(
        source,
        blocks=tuple(
            block.model_copy(
                update={
                    "text": text,
                    "end_character": len(text),
                    "value_edges": each,
                    "word_spans": spans,
                }
            )
            for block, text, each, spans in zip(source.blocks, texts, edges, names, strict=True)
        ),
        chunks=tuple(
            chunk.model_copy(update={"text": text})
            for chunk, text in zip(source.chunks, texts, strict=True)
        ),
    )
    retrieval = make_retrieval_result(source)
    persist_research_source(integration_database_engine, source)
    persist_retrieval_result(integration_database_engine, source, retrieval)
    session_factory = create_session_factory(integration_database_engine)
    with session_factory() as session:
        stored = session.get_one(StructureBlockRow, source.blocks[1].id)
        assert stored.word_spans == names[1]
        row = PostgresCanonicalEvidenceSourceReader(session, include_table_pairs=True).get_source(
            source.context, retrieval.run.id, retrieval.candidates[1].id
        )

    assert row is not None and row.table_pair is None


@pytest.mark.parametrize("document_attribution", [False, True])
def test_reader_hides_wrong_run_unknown_and_cross_workspace_candidates(
    integration_database_engine: Engine,
    document_attribution: bool,
) -> None:
    source = make_research_source(label="Visible Evidence Source")
    foreign = make_research_source(label="Foreign Evidence Source")
    retrieval = make_retrieval_result(source)
    persist_research_source(integration_database_engine, source)
    persist_research_source(integration_database_engine, foreign)
    persist_retrieval_result(integration_database_engine, source, retrieval)
    candidate_id = retrieval.candidates[0].id

    session_factory = create_session_factory(integration_database_engine)
    with session_factory() as session:
        reader = PostgresCanonicalEvidenceSourceReader(
            session, include_document_attribution=document_attribution
        )
        wrong_run = reader.get_source(source.context, uuid4(), candidate_id)
        unknown = reader.get_source(source.context, retrieval.run.id, uuid4())
        foreign_result = reader.get_source(foreign.context, retrieval.run.id, candidate_id)

    assert wrong_run is None
    assert unknown is None
    assert foreign_result is None
