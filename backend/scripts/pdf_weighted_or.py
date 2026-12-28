"""Run production lexical ranking SQL on a temporary, already scoped PDF benchmark layout."""

import json
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.dialects.postgresql.base import PGDialect

from investment_research.infrastructure.search.postgresql import (
    _EXPLICIT_WEBSEARCH_SYNTAX,
    WEIGHTED_OR_TERM_LIMIT,
    PostgresLexicalSearch,
)
from investment_research.modules.evidence.contracts import BoundCandidate
from investment_research.modules.identity.application import FixedLocalIdentityContextProvider
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.application import M1_PROCESSING_PROFILE
from investment_research.modules.processing.persistence import ChunkRow
from investment_research.modules.search.application import build_lexical_search_query
from investment_research.modules.search.contracts import (
    DenseQualificationRequest,
    LexicalSearchQuery,
)
from investment_research.modules.search.domain import RetrievalFilters
from scripts.pdf_comparison_corpus import Question, _execute


class _ScopedRanking(PostgresLexicalSearch):
    """The snapshot reader has checked all document and version joins before packing."""

    @classmethod
    def _eligible_chunks(
        cls, context: WorkspaceContext, query: LexicalSearchQuery | DenseQualificationRequest
    ) -> Select[Any]:
        return select(ChunkRow.id)


def _literal(value: object) -> str:
    # No raw user input or psql backslash commands in the generated statement.
    if isinstance(value, str):
        if value == "english":
            return "'english'"
        return f"convert_from(decode('{value.encode().hex()}','hex'),'UTF8')"
    if type(value) in (float, int):
        return str(value)
    raise ValueError("unexpected lexical bind type")


def ranking_sql(query: LexicalSearchQuery, terms: tuple[str, ...]) -> tuple[str, bool]:
    context = FixedLocalIdentityContextProvider().resolve()
    weighted = (
        not _EXPLICIT_WEBSEARCH_SYNTAX.search(query.normalized_query)
        and 0 < len(terms) <= WEIGHTED_OR_TERM_LIMIT
    )
    if weighted:
        statement = _ScopedRanking.build_weighted_or_statement(context, query, terms)
    else:
        statement = _ScopedRanking.build_statement(context, query)
    dialect = PGDialect(paramstyle="pyformat")  # type: ignore[no-untyped-call]
    compiled = statement.compile(dialect=dialect)
    sql = str(compiled) % {k: _literal(v) for k, v in compiled.params.items()}
    return sql, weighted


def prepare(questions: list[Question], limit: int = 10) -> tuple[list[str], list[str]]:
    queries = [
        build_lexical_search_query(
            query_text=q.case.question,
            filters=RetrievalFilters(),
            lexical_config_version=M1_PROCESSING_PROFILE.lexical_config_version,
            candidate_limit=limit,
            lexical_strategy="weighted_or",
        )
        for q in questions
    ]
    script = (
        "BEGIN READ ONLY;\n"
        + "\n".join(
            "SELECT array_to_json(tsvector_to_array(to_tsvector('english',"
            + _literal(q.normalized_query)
            + ")));"
            for q in queries
        )
        + "\nROLLBACK;"
    )
    rows = _execute(script).splitlines()
    statements = []
    fallback = []
    for case, query, row in zip(questions, queries, rows, strict=True):
        terms = json.loads(row)
        if not isinstance(terms, list) or not all(isinstance(t, str) for t in terms):
            raise ValueError("unexpected lexemes")
        sql, weighted = ranking_sql(query, tuple(terms))
        statements.append(sql)
        if not weighted:
            fallback.append(case.key)
    return statements, fallback


def temporary_layout_sql(chunks: list[BoundCandidate]) -> str:
    # COPY sends the text as hex data, separate from SQL. Ordinals give both engines
    # the same deterministic tie order without using random preview UUIDs.
    payload = "\n".join(f"{i}\t{c.source.text.encode().hex()}" for i, c in enumerate(chunks))
    return f"""BEGIN;
SET LOCAL search_path = pg_temp, pg_catalog;
SET LOCAL statement_timeout = '60s';
SET LOCAL join_collapse_limit = 1;
CREATE TEMP TABLE chunks (id integer PRIMARY KEY, encoded text, search_vector tsvector,
    context_vector tsvector NOT NULL DEFAULT '')
ON COMMIT DROP;
COPY pg_temp.chunks(id,encoded) FROM STDIN;
{payload}
\\.
UPDATE pg_temp.chunks SET search_vector =
    to_tsvector('english',convert_from(decode(encoded,'hex'),'UTF8')),encoded=NULL;
ANALYZE pg_temp.chunks;
"""


def batch_sql(chunks: list[BoundCandidate], statements: list[str]) -> str:
    header = temporary_layout_sql(chunks)
    probes = [
        f"""SELECT json_build_array({i},ARRAY(SELECT id FROM ({statement}) AS ranked
          ORDER BY raw_score DESC,id ASC),
          extract(epoch FROM clock_timestamp()-statement_timestamp())*1000);"""
        for i, statement in enumerate(statements)
    ]
    return header + "\n".join(probes) + "\nROLLBACK;\n"


def rankings(
    chunks: list[BoundCandidate], statements: list[str], limit: int = 10
) -> list[tuple[list[int], float]]:
    rows = _execute(batch_sql(chunks, statements)).splitlines()
    results = []
    for i, line in enumerate(rows):
        index, ids, elapsed = json.loads(line)
        if (
            index != i
            or not isinstance(ids, list)
            or len(ids) > limit
            or len(ids) != len(set(ids))
            or any(type(v) is not int or not 0 <= v < len(chunks) for v in ids)
            or not isinstance(elapsed, (float, int))
            or elapsed < 0
        ):
            raise ValueError("invalid PostgreSQL ranks")
        results.append((ids, float(elapsed)))
    if len(results) != len(statements):
        raise ValueError("incomplete PostgreSQL ranking")
    return results
