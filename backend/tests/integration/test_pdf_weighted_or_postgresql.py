"""Check the offline ranking SQL against PostgreSQL without a local archive."""

from sqlalchemy import Engine

from investment_research.modules.processing.application import M1_PROCESSING_PROFILE
from investment_research.modules.search.application import build_lexical_search_query
from investment_research.modules.search.domain import RetrievalFilters
from scripts.pdf_weighted_or import ranking_sql


def test_pdf_preview_terms_use_scope_rarity_and_stable_order(
    integration_database_engine: Engine,
) -> None:
    with integration_database_engine.connect() as db:
        db.exec_driver_sql(
            "CREATE TEMP TABLE chunks (id integer PRIMARY KEY, search_vector tsvector, "
            "context_vector tsvector NOT NULL DEFAULT '') ON COMMIT DROP"
        )
        db.exec_driver_sql(
            "INSERT INTO pg_temp.chunks VALUES "
            "(0,to_tsvector('english','power power')), "
            "(1,to_tsvector('english','power')), "
            "(2,to_tsvector('english','capacity')), "
            "(3,to_tsvector('english','power capacity'))"
        )
        for phrase, expected in (("power capacity", [3, 2, 0, 1]), ('"power capacity"', [3])):
            query = build_lexical_search_query(
                query_text=phrase,
                filters=RetrievalFilters(),
                lexical_config_version=M1_PROCESSING_PROFILE.lexical_config_version,
                candidate_limit=10,
                lexical_strategy="weighted_or",
            )
            terms = db.exec_driver_sql(
                "SELECT tsvector_to_array(to_tsvector('english','power capacity'))"
            ).scalar_one()
            sql, weighted = ranking_sql(query, tuple(terms))
            assert weighted == (phrase[0] != '"')
            assert list(db.exec_driver_sql(sql).scalars()) == expected
