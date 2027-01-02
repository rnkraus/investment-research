"""Slow archive reads must fix the join order before they run. No database needed."""

from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from investment_research.infrastructure.search.postgresql import (
    PostgresDenseCandidateQualifier,
    PostgresLexicalSearch,
)
from investment_research.infrastructure.search.sec_lexical import MixedRetrievalProbe
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.search.application import build_lexical_search_query
from investment_research.modules.search.contracts import (
    DenseQualificationRequest,
    DenseRetrievalHit,
)
from investment_research.modules.search.domain import RetrievalFilters

CONTEXT = WorkspaceContext(user_id=uuid4(), workspace_id=uuid4())
CHUNK = uuid4()
INDEX = DenseQualificationRequest(
    provider_hits=(DenseRetrievalHit(chunk_id=CHUNK, raw_score=0.5),),
    filters=RetrievalFilters(),
    lexical_config_version="lexical-v1",
    embedding_config_version="embedding-v1",
    dense_index_config_version="index-v1",
)
QUERY = build_lexical_search_query(
    query_text="revenue",
    filters=RetrievalFilters(),
    lexical_config_version="lexical-v1",
    candidate_limit=20,
)


@pytest.mark.parametrize(
    "read",
    [
        "vector hits",
        "vector hits with filings",
        "titles for Luna",
        "pages",
        "passages beside a page hit",
        "headings of a table",
        "next pages of a table",
        "quarterly reports",
    ],
)
def test_archive_reads_fix_the_join_order_first(read: str) -> None:
    session = MagicMock(spec=Session)
    session.scalar.return_value = ["revenu"]
    lexical = PostgresLexicalSearch(session)
    match read:
        case "vector hits":
            PostgresDenseCandidateQualifier(session).qualify(CONTEXT, INDEX)
        case "vector hits with filings":
            MixedRetrievalProbe(session).qualify(CONTEXT, INDEX)
        case "titles for Luna":
            lexical.passage_labels(CONTEXT, QUERY, (CHUNK,))
        case "pages":
            lexical.search_pages(CONTEXT, QUERY, INDEX)
        case "passages beside a page hit":
            lexical.pdf_neighbors(CONTEXT, QUERY, INDEX, (CHUNK,))
        case "headings of a table":
            lexical.earlier_pdf_chunks(CONTEXT, QUERY, INDEX, (CHUNK,))
        case "next pages of a table":
            lexical.later_pdf_chunks(CONTEXT, QUERY, INDEX, (CHUNK,))
        case _:
            lexical.quarter_reports(CONTEXT, QUERY, INDEX)
    issued = [str(call.args[0]) for call in session.execute.call_args_list]
    assert issued[0] == "SET LOCAL join_collapse_limit = 1"
    assert len(issued) == 2
    session.begin_nested.return_value.__enter__.return_value.rollback.assert_called_once_with()
