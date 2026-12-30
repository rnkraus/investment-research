"""A.14 synthetic retrieval through the normal and mixed PostgreSQL readers."""

from dataclasses import replace
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine

from investment_research.infrastructure.database.session import (
    create_session_factory,
    transactional_session,
)
from investment_research.infrastructure.search.postgresql import PostgresLexicalSearch
from investment_research.infrastructure.search.sec_lexical import MixedRetrievalProbe
from investment_research.modules.companies.persistence import CompanyRow
from investment_research.modules.documents.persistence import DocumentCompanyRow
from investment_research.modules.research.company_search import company_queries
from investment_research.modules.search.contracts import PassageLabel
from investment_research.modules.search.domain import RetrievalFilters
from tests.integration.factories import (
    FIXTURE_TIME,
    ResearchSource,
    make_research_source,
    persist_research_source,
)
from tests.integration.test_document_deletion_postgresql import (
    persist_related_source,
    related_source,
)
from tests.integration.test_lexical_search_postgresql import make_query, with_chunk_texts

QUESTION = "What did CDRI discuss about capacity in its Q2 2025 earnings call?"
TITLE = "Cedar Q2 2025 Earnings Call Transcript"


def link(engine: Engine, source: ResearchSource, company: UUID | None = None) -> UUID:
    with transactional_session(create_session_factory(engine)) as session:
        if company is None:
            company = uuid4()
            session.add(
                CompanyRow(
                    id=company,
                    workspace_id=source.context.workspace_id,
                    name="Cedar Industrial",
                    normalized_name="cedar industrial",
                    ticker="CDRI",
                    created_by=source.context.user_id,
                )
            )
            session.flush()
        session.add(
            DocumentCompanyRow(
                workspace_id=source.context.workspace_id,
                document_id=source.document.id,
                company_id=company,
                reviewed_at=FIXTURE_TIME,
                reviewed_by=source.context.user_id,
            )
        )
    return company


def report(source: ResearchSource) -> ResearchSource:
    return with_chunk_texts(
        replace(source, version=source.version.model_copy(update={"title": TITLE})),
        ("Capacity doubled.", "Investments continued."),
    )


@pytest.mark.parametrize("reader_type", [PostgresLexicalSearch, MixedRetrievalProbe])
def test_report_scope_recovers_a_missing_hit_without_widening_eligibility(
    integration_database_engine: Engine,
    reader_type: type[PostgresLexicalSearch],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = integration_database_engine
    main, foreign = report(make_research_source()), report(make_research_source())
    for source in (main, foreign):
        persist_research_source(engine, source)
    company = link(engine, main)
    link(engine, foreign)
    other_ids = []
    for index in range(3):
        other = related_source(main)
        other = with_chunk_texts(
            replace(
                other,
                version=other.version.model_copy(
                    update={
                        "title": f"Cedar Q2 2025 Follow-up Call Transcript {index}",
                        "available_at": FIXTURE_TIME - timedelta(days=2),
                    }
                ),
            ),
            (QUESTION, QUESTION),
        )
        persist_related_source(engine, other)
        link(engine, other, company)
        other_ids.append(other.document.id)

    query = make_query(main, QUESTION, candidate_limit=6)
    scoped = query.model_copy(update={"report_question": QUESTION})
    context = main.context
    with create_session_factory(engine)() as session:
        reader = reader_type(session, strategy="weighted_or")
        control = reader.search(context, query)
        assert len(control) == 6 and all(h.document_id in other_ids for h in control)
        hits = reader.search(context, scoped)
        assert hits[:4] == control[:4] and hits[5:] == control[4:5]
        assert hits[4].chunk_id == main.chunks[0].id
        assert hits[4].document_version_id == main.version.id
        assert hits[4].raw_score == pytest.approx(
            reader.search(
                context,
                query.model_copy(
                    update={"filters": RetrievalFilters(document_ids=(main.document.id,))}
                ),
            )[0].raw_score
        )

        for filters in (
            RetrievalFilters(document_ids=tuple(other_ids)),
            RetrievalFilters(available_at_cutoff=FIXTURE_TIME - timedelta(days=1)),
        ):
            # Filtering changes document frequencies, so compare scores within the same scope.
            filtered = reader.search(context, scoped.model_copy(update={"filters": filters}))
            assert filtered == reader.search(context, query.model_copy(update={"filters": filters}))
            assert [h.chunk_id for h in filtered] == [h.chunk_id for h in control]
        for strategy in ("plain_or", "websearch"):
            assert reader.search(
                context, scoped.model_copy(update={"lexical_strategy": strategy})
            ) == reader.search(context, query.model_copy(update={"lexical_strategy": strategy}))
        with monkeypatch.context() as patch:
            patch.setattr(
                "investment_research.infrastructure.search.postgresql.QUARTER_REPORT_LIMIT", 3
            )
            assert reader.search(context, scoped) == control

        # A second matching version in another document must cancel the preference.
        duplicate = report(related_source(main))
        persist_related_source(engine, duplicate)
        link(engine, duplicate, company)
        assert reader.search(context, scoped) == reader.search(context, query)


@pytest.mark.parametrize("reader_type", [PostgresLexicalSearch, MixedRetrievalProbe])
def test_company_scope_finds_a_missing_hit_and_only_eligible_versions(
    integration_database_engine: Engine, reader_type: type[PostgresLexicalSearch]
) -> None:
    engine = integration_database_engine
    main, foreign = report(make_research_source()), report(make_research_source())
    for source in (main, foreign):
        persist_research_source(engine, source)
    company = link(engine, main)
    link(engine, foreign)
    for _ in range(3):
        # These passages repeat the question but belong to no company.
        persist_related_source(engine, with_chunk_texts(related_source(main), (QUESTION, QUESTION)))
    later = report(related_source(main))
    persist_related_source(engine, later)
    link(engine, later, company)

    query = make_query(main, QUESTION, candidate_limit=6)
    (scoped,) = company_queries(query, (company,), 4)
    with create_session_factory(engine)() as session:
        reader = reader_type(session, strategy="weighted_or")
        own = {main.document.id, later.document.id}
        assert not own & {hit.document_id for hit in reader.search(main.context, query)}
        hits = reader.search(main.context, scoped)
        assert {hit.document_id for hit in hits} == own
        versions = reader.eligible_versions(main.context, scoped, 100)
        assert set(versions) == {main.version.id, later.version.id}
        assert len(reader.eligible_versions(main.context, scoped, 1)) == 1
        # The user's other filters stay in force.
        early = query.model_copy(
            update={"filters": RetrievalFilters(document_ids=(later.document.id,))}
        )
        (narrow,) = company_queries(early, (company,), 4)
        assert reader.eligible_versions(main.context, narrow, 100) == (later.version.id,)
        assert reader.eligible_versions(foreign.context, scoped, 100) == ()


@pytest.mark.parametrize("reader_type", [PostgresLexicalSearch, MixedRetrievalProbe])
def test_labels_hold_the_title_and_the_carried_heading_of_eligible_chunks(
    integration_database_engine: Engine, reader_type: type[PostgresLexicalSearch]
) -> None:
    engine = integration_database_engine
    main, foreign = report(make_research_source()), report(make_research_source())
    heading = "Three Months Ended June 30,\n2031 2030"
    words = f"{TITLE}\n{heading}"
    first = main.chunks[0].model_copy(update={"search_context": words})
    main = replace(main, chunks=(first, *main.chunks[1:]))
    for source in (main, foreign):
        persist_research_source(engine, source)
    ids = tuple(chunk.id for source in (main, foreign) for chunk in source.chunks)
    query = make_query(main, QUESTION, candidate_limit=6)
    with create_session_factory(engine)() as session:
        labels = reader_type(session).passage_labels(main.context, query, ids)
    assert set(labels) == {chunk.id for chunk in main.chunks}
    assert labels[first.id] == PassageLabel(report=TITLE, heading=heading)
    assert labels[main.chunks[1].id] == PassageLabel(report=TITLE)
