"""PostgreSQL integration tests for canonical lexical retrieval eligibility."""

from dataclasses import replace
from datetime import timedelta
from math import log
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, event, select, text

from investment_research.infrastructure.database.session import (
    create_session_factory,
    transactional_session,
)
from investment_research.infrastructure.search.postgresql import PostgresLexicalSearch
from investment_research.modules.documents.domain import (
    DocumentLifecycleState,
    OriginalMediaType,
    SourceLocatorKind,
)
from investment_research.modules.documents.persistence import DocumentRow, DocumentVersionRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.application import M1_PROCESSING_PROFILE
from investment_research.modules.processing.domain import ProcessingState
from investment_research.modules.search.application import build_lexical_search_query
from investment_research.modules.search.contracts import (
    DenseQualificationRequest,
    LexicalSearchHit,
    LexicalSearchQuery,
)
from investment_research.modules.search.domain import FocusVersion, RetrievalFilters
from tests.integration.factories import (
    FIXTURE_TIME,
    ResearchSource,
    make_research_source,
    persist_research_source,
)

ANSWERABLE_QUESTION = (
    "What was Northstar Grid Analytics' FY2025 revenue, and how did it change from FY2024?"
)
ANSWERABLE_TEXT = (
    "Northstar Grid Analytics FY2025 results and FY2024 change. "
    "FY2025 revenue was $184.2 million, up 22.0% from $151.0 million in FY2024."
)
UNANSWERABLE_QUESTION = "What dividend did Northstar Grid Analytics declare for FY2025?"


def with_chunk_texts(source: ResearchSource, texts: tuple[str, ...]) -> ResearchSource:
    """Replace synthetic block and chunk text while preserving their relationships."""

    assert len(texts) == len(source.blocks) == len(source.chunks)
    blocks = tuple(
        block.model_copy(
            update={
                "text": text,
                "end_character": len(text),
            }
        )
        for block, text in zip(source.blocks, texts, strict=True)
    )
    chunks = tuple(
        chunk.model_copy(
            update={
                "text": text,
                "token_count": len(text.split()),
            }
        )
        for chunk, text in zip(source.chunks, texts, strict=True)
    )
    return replace(source, blocks=blocks, chunks=chunks)


def make_query(
    source: ResearchSource,
    question: str,
    *,
    filters: RetrievalFilters | None = None,
    lexical_config_version: str | None = None,
    candidate_limit: int = 10,
) -> LexicalSearchQuery:
    """Build one query using a source's active lexical configuration by default."""

    return build_lexical_search_query(
        query_text=question,
        filters=filters or RetrievalFilters(),
        lexical_config_version=(
            lexical_config_version or source.processing_run.lexical_config_version
        ),
        candidate_limit=candidate_limit,
    )


def search(
    engine: Engine,
    context: WorkspaceContext,
    query: LexicalSearchQuery,
) -> tuple[LexicalSearchHit, ...]:
    """Execute a read-only lexical query in a short-lived session."""

    session_factory = create_session_factory(engine)
    with session_factory() as session:
        return PostgresLexicalSearch(session).search(context, query)


def test_pdf_neighbors_respect_physical_page_and_document_scope(
    integration_database_engine: Engine,
) -> None:
    source = make_research_source(label="PDF neighbors")
    sales, margin = source.blocks
    outlook = sales.model_copy(update={"id": uuid4(), "ordinal": 2})
    next_page = margin.model_copy(update={"id": uuid4(), "ordinal": 3})
    source = replace(
        source,
        processing_run=source.processing_run.model_copy(
            update={
                "state": ProcessingState.SEARCHABLE,
                "embedding_config_version": M1_PROCESSING_PROFILE.embedding_config_version,
                "dense_index_config_version": M1_PROCESSING_PROFILE.dense_index_config_version,
            }
        ),
        blocks=(
            sales,
            margin.model_copy(update={"page_number": sales.page_number}),
            outlook,
            next_page,
        ),
        chunks=(
            *source.chunks,
            source.chunks[0].model_copy(
                update={"id": uuid4(), "ordinal": 2, "structure_block_id": outlook.id}
            ),
            source.chunks[1].model_copy(
                update={"id": uuid4(), "ordinal": 3, "structure_block_id": next_page.id}
            ),
        ),
    )
    persist_research_source(integration_database_engine, source)
    query = make_query(source, "How did net sales and gross margin change?")
    index = DenseQualificationRequest(
        provider_hits=(),
        filters=query.filters,
        lexical_config_version=query.lexical_config_version,
        embedding_config_version=source.processing_run.embedding_config_version,
        dense_index_config_version=source.processing_run.dense_index_config_version,
    )
    first, middle, last, _ = (chunk.id for chunk in source.chunks)
    anchors = (first, middle, last)
    outside_scope = RetrievalFilters(document_ids=(uuid4(),))
    session_factory = create_session_factory(integration_database_engine)
    with session_factory() as session:
        reader = PostgresLexicalSearch(session)
        neighbors = reader.pdf_neighbors(source.context, query, index, anchors)
        excluded = reader.pdf_neighbors(
            source.context,
            query.model_copy(update={"filters": outside_scope}),
            index.model_copy(update={"filters": outside_scope}),
            anchors,
        )

    assert sorted(
        (item.anchor_id, item.hit.chunk_id, item.hit.page_number) for item in neighbors
    ) == sorted(
        [
            (first, middle, sales.page_number),
            (middle, first, sales.page_number),
            (middle, last, sales.page_number),
            (last, middle, sales.page_number),
        ]
    )
    assert excluded == ()


def test_nearby_pdf_chunks_stay_in_the_page_window_and_eligible_scope(
    integration_database_engine: Engine,
) -> None:
    def searchable(source: ResearchSource) -> ResearchSource:
        """Spread five chunks over the pages 1, 2, 3, 3 and 4."""
        blocks = tuple(
            source.blocks[0].model_copy(
                update={"id": uuid4(), "ordinal": ordinal, "page_number": page}
            )
            for ordinal, page in enumerate((1, 2, 3, 3, 4))
        )
        return replace(
            source,
            processing_run=source.processing_run.model_copy(
                update={
                    "state": ProcessingState.SEARCHABLE,
                    "embedding_config_version": M1_PROCESSING_PROFILE.embedding_config_version,
                    "dense_index_config_version": M1_PROCESSING_PROFILE.dense_index_config_version,
                }
            ),
            blocks=blocks,
            chunks=tuple(
                source.chunks[0].model_copy(
                    update={
                        "id": uuid4(),
                        "ordinal": block.ordinal,
                        "structure_block_id": block.id,
                    }
                )
                for block in blocks
            ),
        )

    source = searchable(make_research_source(label="Earlier PDF chunks"))
    foreign = searchable(make_research_source(label="Foreign earlier PDF chunks"))
    persist_research_source(integration_database_engine, source)
    persist_research_source(integration_database_engine, foreign)
    query = make_query(source, "What were net other items?")
    index = DenseQualificationRequest(
        provider_hits=(),
        filters=query.filters,
        lexical_config_version=query.lexical_config_version,
        embedding_config_version=source.processing_run.embedding_config_version,
        dense_index_config_version=source.processing_run.dense_index_config_version,
    )
    ids = [chunk.id for chunk in source.chunks]
    anchors = (ids[0], ids[3], ids[4], foreign.chunks[4].id)
    outside_scope = RetrievalFilters(document_ids=(uuid4(),))
    session_factory = create_session_factory(integration_database_engine)
    with session_factory() as session:
        reader = PostgresLexicalSearch(session)
        found = reader.earlier_pdf_chunks(source.context, query, index, anchors)
        assert reader.earlier_pdf_chunks(source.context, query, index, ()) == ()
        assert (
            reader.earlier_pdf_chunks(
                source.context,
                query.model_copy(update={"filters": outside_scope}),
                index.model_copy(update={"filters": outside_scope}),
                anchors,
            )
            == ()
        )
        assert reader.earlier_pdf_chunks(foreign.context, query, index, ids) == ()
        following = reader.later_pdf_chunks(source.context, query, index, anchors)
        assert reader.later_pdf_chunks(source.context, query, index, ()) == ()
        assert reader.later_pdf_chunks(foreign.context, query, index, ids) == ()

    # Page 4 is more than two pages after page 1, and nothing follows the last chunk.
    assert {(item.anchor_id, item.distance, item.hit.chunk_id) for item in following} == {
        (ids[0], 1, ids[1]),
        (ids[0], 2, ids[2]),
        (ids[0], 3, ids[3]),
        (ids[3], 1, ids[4]),
    }
    assert {(item.anchor_id, item.distance, item.hit.chunk_id) for item in found} == {
        (ids[3], 1, ids[2]),
        (ids[3], 2, ids[1]),
        (ids[3], 3, ids[0]),
        # Page 1 is more than two pages before page 4.
        (ids[4], 1, ids[3]),
        (ids[4], 2, ids[2]),
        (ids[4], 3, ids[1]),
    }
    assert {item.hit.page_number for item in found} == {1, 2, 3}

    with transactional_session(session_factory) as session:
        document = session.get(DocumentRow, source.document.id)
        assert document is not None
        document.lifecycle_state = DocumentLifecycleState.PURGE_PENDING
    with session_factory() as session:
        reader = PostgresLexicalSearch(session)
        assert reader.earlier_pdf_chunks(source.context, query, index, anchors) == ()
        assert reader.later_pdf_chunks(source.context, query, index, anchors) == ()


def test_quarter_followup_reads_only_eligible_report_titles_and_passages(
    integration_database_engine: Engine,
) -> None:
    source = make_research_source(label="Quarter comparison")
    foreign = make_research_source(label="Foreign quarter comparison")

    def searchable(item: ResearchSource, title: str) -> ResearchSource:
        return replace(
            item,
            version=item.version.model_copy(update={"title": title}),
            processing_run=item.processing_run.model_copy(
                update={
                    "state": ProcessingState.SEARCHABLE,
                    "embedding_config_version": M1_PROCESSING_PROFILE.embedding_config_version,
                    "dense_index_config_version": M1_PROCESSING_PROFILE.dense_index_config_version,
                }
            ),
        )

    source = searchable(source, "Example FY2027-Q3 earnings release")
    foreign = searchable(foreign, "Foreign 3Q27 earnings release")
    persist_research_source(integration_database_engine, source)
    persist_research_source(integration_database_engine, foreign)
    query = make_query(source, "Compare Q2 and Q3 FY2027 operating margin")
    index = DenseQualificationRequest(
        provider_hits=(),
        filters=query.filters,
        lexical_config_version=query.lexical_config_version,
        embedding_config_version=source.processing_run.embedding_config_version,
        dense_index_config_version=source.processing_run.dense_index_config_version,
    )
    excluded = RetrievalFilters(document_ids=(foreign.document.id,))
    session_factory = create_session_factory(integration_database_engine)
    with session_factory() as session:
        reader = PostgresLexicalSearch(session)
        reports = reader.quarter_reports(source.context, query, index)
        assert set(reports) == {source.document.id}
        report = reports[source.document.id]
        assert report.title == source.version.title
        assert report.category == source.document.document_type
        assert report.published_at == source.version.published_at
        hits, query_terms = reader.quarter_passages(
            source.context, query, index, frozenset({source.document.id, foreign.document.id})
        )
        assert {item.hit.chunk_id for item in hits} == {chunk.id for chunk in source.chunks}
        assert "margin" in query_terms and all(item.lexemes for item in hits)
        assert (
            reader.quarter_passages(
                source.context,
                query.model_copy(update={"filters": excluded}),
                index.model_copy(update={"filters": excluded}),
                frozenset({source.document.id}),
            )[0]
            == ()
        )


def test_known_passage_is_retrieved_and_unanswerable_question_returns_no_hit(
    integration_database_engine: Engine,
) -> None:
    source = with_chunk_texts(
        make_research_source(label="Lexical Acceptance"),
        (ANSWERABLE_TEXT, "Operating margin increased to 18.4 percent."),
    )
    persist_research_source(integration_database_engine, source)

    answerable_hits = search(
        integration_database_engine,
        source.context,
        make_query(source, ANSWERABLE_QUESTION),
    )
    unanswerable_hits = search(
        integration_database_engine,
        source.context,
        make_query(source, UNANSWERABLE_QUESTION),
    )

    assert [hit.chunk_id for hit in answerable_hits] == [source.chunks[0].id]
    assert answerable_hits[0].document_id == source.document.id
    assert answerable_hits[0].document_version_id == source.version.id
    assert answerable_hits[0].structure_block_id == source.blocks[0].id
    assert answerable_hits[0].source_locator_kind is SourceLocatorKind.PDF_PAGE
    assert answerable_hits[0].page_number == 1
    assert answerable_hits[0].text == ANSWERABLE_TEXT
    assert answerable_hits[0].raw_score > 0
    assert unanswerable_hits == ()


def test_research_lexical_strategies_respect_scope_and_weight_rare_terms(
    integration_database_engine: Engine,
) -> None:
    rare = with_chunk_texts(
        make_research_source(label="Weighted OR rare"),
        ("Signalforge released a production update.", "Production capacity grew."),
    )
    outside = with_chunk_texts(
        make_research_source(label="Weighted OR outside"),
        ("Signalforge production bottleneck.", "An unrelated paragraph."),
    )
    for source in (rare, outside):
        persist_research_source(integration_database_engine, source)
    query = make_query(
        rare,
        "Signalforge production bottleneck",
        filters=RetrievalFilters(document_ids=(rare.document.id, outside.document.id)),
        candidate_limit=2,
    )
    with create_session_factory(integration_database_engine)() as session:
        lexical = PostgresLexicalSearch(session, strategy="weighted_or")
        hits = lexical.search(rare.context, query)
        limited_hits = lexical.search(rare.context, query.model_copy(update={"candidate_limit": 1}))
        plain_hits = lexical.search(
            rare.context, query.model_copy(update={"lexical_strategy": "plain_or"})
        )
        websearch_hits = lexical.search(
            rare.context, query.model_copy(update={"lexical_strategy": "websearch"})
        )

    assert [hit.chunk_id for hit in hits] == [chunk.id for chunk in rare.chunks]
    assert limited_hits == hits[:1]
    # The rare term adds more to the first score than the common term shared by both.
    assert hits[0].raw_score > 2 * hits[1].raw_score
    assert {hit.chunk_id for hit in plain_hits} == {chunk.id for chunk in rare.chunks}
    assert websearch_hits == ()


def test_added_words_count_half_and_never_reach_the_text(
    integration_database_engine: Engine,
) -> None:
    source = with_chunk_texts(
        make_research_source(label="Weighted OR context"),
        ("Zentral orders 910 820", "Margins improved."),
    )
    # The first chunk has one word in its text and one in the added words.
    first = source.chunks[0].model_copy(update={"search_context": "Quillfeather zentral"})
    with_context = replace(source, chunks=(first, *source.chunks[1:]))
    persist_research_source(integration_database_engine, with_context)
    scope = RetrievalFilters(document_ids=(source.document.id,))

    def scores(question: str) -> dict[UUID, float]:
        query = make_query(source, question, filters=scope)
        with create_session_factory(integration_database_engine)() as session:
            hits = PostgresLexicalSearch(session, strategy="weighted_or").search(
                source.context, query
            )
        assert all("Quillfeather" not in hit.text for hit in hits)
        return {hit.chunk_id: hit.raw_score for hit in hits}

    # One of two chunks holds "zentral", none holds "quillfeather" in its text.
    rare, absent = log(1 + 1.5 / 1.5), log(1 + 2.5 / 0.5)
    assert scores("zentral") == {first.id: pytest.approx(rare)}
    assert scores("quillfeather") == {first.id: pytest.approx(absent / 2)}
    assert scores("quillfeather zentral") == {first.id: pytest.approx(rare + absent / 2)}


def test_or_strategies_preserve_explicit_phrase_and_exclusion(
    integration_database_engine: Engine,
) -> None:
    source = with_chunk_texts(
        make_research_source(label="Weighted OR explicit syntax"),
        ("Accelerator capacity doubled.", "Accelerator capacity was reserved."),
    )
    persist_research_source(integration_database_engine, source)
    query = make_query(
        source,
        '"accelerator capacity" -reserved',
        filters=RetrievalFilters(document_ids=(source.document.id,)),
    )
    with create_session_factory(integration_database_engine)() as session:
        lexical = PostgresLexicalSearch(session)
        for strategy in ("plain_or", "weighted_or"):
            hits = lexical.search(
                source.context, query.model_copy(update={"lexical_strategy": strategy})
            )
            assert [hit.chunk_id for hit in hits] == [source.chunks[0].id]


def test_unfiltered_weighted_or_applies_and_restores_the_local_join_order(
    integration_database_engine: Engine,
) -> None:
    source = with_chunk_texts(
        make_research_source(label="Unfiltered Weighted OR"),
        ("Signalforge accelerator capacity doubled.", "Accelerator orders rose."),
    )
    persist_research_source(integration_database_engine, source)
    query = make_query(source, "Signalforge accelerator milestones")
    issued: list[str] = []

    def record_statement(
        connection: object,
        cursor: object,
        statement: str,
        parameters: object,
        execution_context: object,
        executemany: bool,
    ) -> None:
        if statement.startswith(("SET LOCAL join_collapse_limit", "WITH scoped_lexeme_matches")):
            issued.append(statement.splitlines()[0])

    with create_session_factory(integration_database_engine)() as session:
        reader = PostgresLexicalSearch(session, strategy="weighted_or")
        connection = session.connection()
        session.execute(text("SET LOCAL join_collapse_limit = 5"))
        ordinary_plan = (
            session.execute(reader.ranked_statement(source.context, query)).tuples().all()
        )
        event.listen(connection, "before_cursor_execute", record_statement)
        try:
            hits = reader.search(source.context, query)
            assert len(ordinary_plan) == len(hits) == 2
            assert [(hit.chunk_id, hit.raw_score) for hit in hits] == [
                (row[0], float(row[7])) for row in ordinary_plan
            ]
            assert issued[0] == "SET LOCAL join_collapse_limit = 1"
            assert issued[1].startswith("WITH scoped_lexeme_matches")
            assert session.execute(text("SHOW join_collapse_limit")).scalar_one() == "5"

            issued.clear()
            filtered = query.model_copy(
                update={"filters": RetrievalFilters(document_ids=(source.document.id,))}
            )
            assert reader.search(source.context, filtered) == hits
            assert len(issued) == 1
            assert issued[0].startswith("WITH scoped_lexeme_matches")
        finally:
            event.remove(connection, "before_cursor_execute", record_statement)


def test_pasted_text_hit_preserves_text_passage_locator(
    integration_database_engine: Engine,
) -> None:
    source = with_chunk_texts(
        make_research_source(label="Pasted Text Lexical Source"),
        (ANSWERABLE_TEXT, "Operating margin increased to 18.4 percent."),
    )
    source = replace(
        source,
        original=source.original.model_copy(
            update={
                "storage_key": source.original.storage_key.removesuffix(".pdf") + ".txt",
                "media_type": OriginalMediaType.PLAIN_TEXT,
            }
        ),
        blocks=tuple(
            block.model_copy(
                update={
                    "source_locator_kind": SourceLocatorKind.TEXT_PASSAGE,
                    "page_number": None,
                }
            )
            for block in source.blocks
        ),
    )
    persist_research_source(integration_database_engine, source)

    hits = search(
        integration_database_engine,
        source.context,
        make_query(source, ANSWERABLE_QUESTION),
    )

    assert [hit.chunk_id for hit in hits] == [source.chunks[0].id]
    assert hits[0].source_locator_kind is SourceLocatorKind.TEXT_PASSAGE
    assert hits[0].page_number is None
    assert hits[0].text == ANSWERABLE_TEXT


def test_workspace_document_configuration_and_time_filters_are_applied_in_sql(
    integration_database_engine: Engine,
) -> None:
    source = make_research_source(label="Eligible Lexical Source")
    foreign_source = make_research_source(label="Foreign Lexical Source")
    persist_research_source(integration_database_engine, source)
    persist_research_source(integration_database_engine, foreign_source)

    visible_hits = search(
        integration_database_engine,
        source.context,
        make_query(source, "FY2025 revenue"),
    )
    foreign_document_hits = search(
        integration_database_engine,
        source.context,
        make_query(
            source,
            "FY2025 revenue",
            filters=RetrievalFilters(document_ids=(foreign_source.document.id,)),
        ),
    )
    wrong_configuration_hits = search(
        integration_database_engine,
        source.context,
        make_query(
            source,
            "FY2025 revenue",
            lexical_config_version="different-english-lexical-v1",
        ),
    )
    too_early_public_hits = search(
        integration_database_engine,
        source.context,
        make_query(
            source,
            "FY2025 revenue",
            filters=RetrievalFilters(
                available_at_cutoff=FIXTURE_TIME - timedelta(seconds=1),
            ),
        ),
    )
    too_early_archive_hits = search(
        integration_database_engine,
        source.context,
        make_query(
            source,
            "FY2025 revenue",
            filters=RetrievalFilters(
                available_at_cutoff=FIXTURE_TIME + timedelta(seconds=1),
                captured_at_cutoff=FIXTURE_TIME - timedelta(seconds=1),
            ),
        ),
    )

    assert [hit.chunk_id for hit in visible_hits] == [source.chunks[0].id]
    assert foreign_source.chunks[0].id not in {hit.chunk_id for hit in visible_hits}
    assert foreign_document_hits == ()
    assert wrong_configuration_hits == ()
    assert too_early_public_hits == ()
    assert too_early_archive_hits == ()


def test_focus_versions_apply_scope_before_text_matching(
    integration_database_engine: Engine,
) -> None:
    source = make_research_source(label="Focus eligibility")
    foreign = make_research_source(label="Other workspace")
    persist_research_source(integration_database_engine, source)
    persist_research_source(integration_database_engine, foreign)
    ids = (source.document.id, foreign.document.id)
    early = FIXTURE_TIME - timedelta(seconds=1)
    with create_session_factory(integration_database_engine)() as session:
        reader = PostgresLexicalSearch(session)
        query = make_query(source, "unmatchedsyntheticterm")
        assert not reader.search(source.context, query)
        assert reader.eligible_focus_versions(source.context, query, ids) == (
            FocusVersion(document_id=source.document.id, document_version_id=source.version.id),
        )
        for filters in (
            RetrievalFilters(document_ids=(foreign.document.id,)),
            RetrievalFilters(company_id=uuid4()),
            RetrievalFilters(available_at_cutoff=early),
            RetrievalFilters(available_at_cutoff=FIXTURE_TIME, captured_at_cutoff=early),
        ):
            scoped = make_query(source, "revenue", filters=filters)
            assert reader.eligible_focus_versions(source.context, scoped, ids) == ()
        document = session.scalar(select(DocumentRow).where(DocumentRow.id == source.document.id))
        assert document is not None
        document.lifecycle_state = DocumentLifecycleState.PURGE_PENDING
        session.flush()
        assert reader.eligible_focus_versions(source.context, query, ids) == ()


def test_inactive_chunk_set_and_noncurrent_document_version_are_excluded(
    integration_database_engine: Engine,
) -> None:
    inactive_source = make_research_source(label="Inactive Chunk Set")
    inactive_source = replace(
        inactive_source,
        chunk_set=inactive_source.chunk_set.model_copy(update={"is_active": False}),
    )
    stale_source = make_research_source(label="Stale Document Version")
    persist_research_source(integration_database_engine, inactive_source)
    persist_research_source(integration_database_engine, stale_source)

    current_version = stale_source.version.model_copy(
        update={
            "id": uuid4(),
            "version_number": 2,
            "content_sha256": "d" * 64,
            "captured_at": FIXTURE_TIME + timedelta(seconds=1),
        }
    )
    session_factory = create_session_factory(integration_database_engine)
    with transactional_session(session_factory) as session:
        session.add(DocumentVersionRow.from_domain(current_version))
        document_row = session.scalar(
            select(DocumentRow).where(DocumentRow.id == stale_source.document.id)
        )
        assert document_row is not None
        document_row.current_version_id = current_version.id

    inactive_hits = search(
        integration_database_engine,
        inactive_source.context,
        make_query(inactive_source, "FY2025 revenue"),
    )
    stale_hits = search(
        integration_database_engine,
        stale_source.context,
        make_query(stale_source, "FY2025 revenue"),
    )

    assert inactive_hits == ()
    assert stale_hits == ()
    with session_factory() as session:
        for source in (inactive_source, stale_source):
            assert (
                PostgresLexicalSearch(session).eligible_focus_versions(
                    source.context, make_query(source, "revenue"), (source.document.id,)
                )
                == ()
            )


def test_equal_scores_use_chunk_id_tiebreaker_before_applying_limit(
    integration_database_engine: Engine,
) -> None:
    source = with_chunk_texts(
        make_research_source(label="Stable Lexical Ranking"),
        ("Commonmetric result.", "Commonmetric result."),
    )
    persist_research_source(integration_database_engine, source)
    expected_ids = sorted(chunk.id for chunk in source.chunks)

    all_hits = search(
        integration_database_engine,
        source.context,
        make_query(source, "commonmetric", candidate_limit=2),
    )
    limited_hits = search(
        integration_database_engine,
        source.context,
        make_query(source, "commonmetric", candidate_limit=1),
    )

    assert [hit.chunk_id for hit in all_hits] == expected_ids
    assert [hit.chunk_id for hit in limited_hits] == expected_ids[:1]
