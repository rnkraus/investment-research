"""Time each step of an archive search. It only reads and calls no provider.

Pipe it into the running API container, which has the database connection. The vector search is
replaced by the keyword hits, so nothing leaves the computer. The output has times, row counts
and plan steps, but no text of a document. Other questions can follow as arguments.
"""

import re
import sys
from collections.abc import Callable, Sequence
from functools import partial
from time import perf_counter
from typing import Any

from sqlalchemy import Connection, Engine, event

from investment_research.infrastructure.database.session import (
    create_database_engine,
    create_session_factory,
)
from investment_research.infrastructure.database.unit_of_work import (
    create_research_retrieval_unit_of_work_factory,
)
from investment_research.infrastructure.search.company_priority import (
    PostgresCompanyPriorityReader,
)
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.identity.application import FixedLocalIdentityContextProvider
from investment_research.modules.processing.application import M1_PROCESSING_PROFILE
from investment_research.modules.processing.pdf_table_pairs import (
    ends_with_open_table,
    has_table_row,
)
from investment_research.modules.research.company_search import company_queries
from investment_research.modules.research.context_selection import ResearchContextSelector
from investment_research.modules.search.application import build_lexical_search_query
from investment_research.modules.search.contracts import (
    DenseQualificationRequest,
    DenseRetrievalHit,
    LexicalSearchHit,
    LexicalSearchQuery,
)
from investment_research.modules.search.domain import RetrievalFilters
from investment_research.modules.search.fusion_contracts import RrfSelectionProfile
from investment_research.settings import load_database_settings

# A company, a comparison of quarters and a question without a company take different paths.
QUESTIONS = (
    "Which data center locations does Iren have?",
    "How did Nvidia's revenue change from Q2 to Q3 fiscal 2027?",
    "Who is building new data centers?",
)
ARCHIVE_LIMIT, COMPANY_LIMIT = 20, 40
# An answer uses up to eight passages, and each of them can be a table.
TABLE_LIMIT = 8
SLOW_MS = 300
VARIANTS = (
    ("default settings", ()),
    ("without JIT", ("jit = off",)),
    ("with fixed join order", ("join_collapse_limit = 1",)),
)


class Recorder:
    """Keep the time of each statement together with the reader method that sent it."""

    def __init__(self, engine: Engine) -> None:
        self.calls: list[tuple[str, float, str, Any]] = []
        event.listen(engine, "begin", self.read_only)
        event.listen(engine, "before_cursor_execute", self.before)
        event.listen(engine, "after_cursor_execute", self.after)

    @staticmethod
    def read_only(connection: Connection) -> None:
        connection.exec_driver_sql("SET TRANSACTION READ ONLY")

    def before(self, _c: Any, _cursor: Any, _sql: str, _values: Any, run: Any, _m: bool) -> None:
        run.started = perf_counter()

    def after(self, _c: Any, _cursor: Any, sql: str, values: Any, run: Any, _m: bool) -> None:
        took = (perf_counter() - run.started) * 1000
        frame, name = sys._getframe(), "other"
        while (caller := frame.f_back) is not None:
            frame = caller
            if "/infrastructure/search/" in frame.f_code.co_filename:
                name = frame.f_code.co_name
                break
        self.calls.append((name, took, sql, values))


def plan(engine: Engine, sql: str, values: Any, settings: tuple[str, ...]) -> list[str]:
    """Explain one statement. Conditions are left out, because they contain the search words."""
    with engine.connect() as connection:
        for setting in settings:
            connection.exec_driver_sql(f"SET LOCAL {setting}")
        rows = connection.exec_driver_sql(f"EXPLAIN (ANALYZE, BUFFERS) {sql}", values)
        lines = [str(row[0]) for row in rows]
        connection.rollback()
    kept = re.compile(r"actual time|Time:|JIT|Timing:|Rows Removed|Functions:|Sort Method")
    return [line.rstrip() for line in lines if kept.search(line)]


def measure(question: str) -> None:
    print(f"\n=== {question}")
    engine = create_database_engine(load_database_settings())
    recorder = Recorder(engine)
    sessions = create_session_factory(engine)
    context = FixedLocalIdentityContextProvider().resolve()
    companies = PostgresCompanyPriorityReader(sessions)
    units = create_research_retrieval_unit_of_work_factory(
        sessions, lexical_strategy="weighted_or", include_sec_html=True
    )
    selector = ResearchContextSelector(
        company_priority=companies,
        expand_text_neighbors=True,
        expand_page_context=True,
        tracer=None,
        lane_limit=ARCHIVE_LIMIT + COMPANY_LIMIT,
        table_headings=True,
    )
    profile = M1_PROCESSING_PROFILE
    query = build_lexical_search_query(
        query_text=question,
        filters=RetrievalFilters(),
        lexical_config_version=profile.lexical_config_version,
        candidate_limit=ARCHIVE_LIMIT,
    ).model_copy(update={"report_question": question})

    def step[Result](label: str, action: Callable[[], Result]) -> Result:
        first, start = len(recorder.calls), perf_counter()
        result = action()
        took = (perf_counter() - start) * 1000
        database = sum(each[1] for each in recorder.calls[first:])
        print(f"{label:<34}{took:>9.0f} ms   database {database:>7.0f} ms", flush=True)
        return result

    def index(
        hits: Sequence[LexicalSearchHit], scope: LexicalSearchQuery
    ) -> DenseQualificationRequest:
        return DenseQualificationRequest(
            provider_hits=tuple(
                DenseRetrievalHit(chunk_id=hit.chunk_id, raw_score=0.5) for hit in hits
            ),
            filters=scope.filters,
            lexical_config_version=profile.lexical_config_version,
            embedding_config_version=profile.embedding_config_version or "",
            dense_index_config_version=profile.dense_index_config_version or "",
        )

    try:
        with engine.connect():
            # Opening the connection is not part of the search.
            recorder.calls.clear()
        begun = perf_counter()
        named = step(
            "recognize companies", partial(companies.companies_to_search, context, question)
        )
        with units() as unit:
            reader, qualifier = unit.lexical_search, unit.dense_qualifier
            hits = tuple(step("keyword search, archive", partial(reader.search, context, query)))
            candidates = list(hits)
            for scope in company_queries(query, named, COMPANY_LIMIT):
                step(
                    "versions of the company",
                    partial(reader.eligible_versions, context, scope, 100),
                )
                found = step("keyword search, company", partial(reader.search, context, scope))
                candidates.extend(found)
                step(
                    "check vector hits, company",
                    partial(qualifier.qualify, context, index(found, scope)),
                )
            archive = index(hits, query)
            dense = tuple(
                step("check vector hits, archive", partial(qualifier.qualify, context, archive))
            )
            chosen = step(
                "choose passages",
                partial(
                    selector.select,
                    context,
                    query,
                    archive,
                    question,
                    RrfSelectionProfile(),
                    reader,
                    hits,
                    dense,
                ),
            )
            passages = tuple(each.chunk_id for each in chosen.candidates)
            step("titles for Luna", partial(reader.passage_labels, context, query, passages))
            # Grading decides which tables stay, so this takes the first ones of all keyword hits.
            pages = {
                hit.chunk_id: hit.text
                for hit in candidates
                if hit.source_locator_kind is SourceLocatorKind.PDF_PAGE
            }
            for label, is_wanted, read in (
                ("headings", has_table_row, reader.earlier_pdf_chunks),
                ("next pages", ends_with_open_table, reader.later_pdf_chunks),
            ):
                tables = tuple(key for key, body in pages.items() if is_wanted(body))[:TABLE_LIMIT]
                step(
                    f"{label} of {len(tables)} tables",
                    partial(read, context, query, archive, tables),
                )
        print(f"{'together':<34}{(perf_counter() - begun) * 1000:>9.0f} ms")
        slow = sorted((each for each in recorder.calls if each[1] > SLOW_MS), key=lambda c: -c[1])
        for name, took, _, _ in slow:
            print(f"  query above {SLOW_MS} ms: {name}, {took:.0f} ms")
        event.remove(engine, "before_cursor_execute", recorder.before)
        event.remove(engine, "after_cursor_execute", recorder.after)
        if slow:
            name, _, sql, values = slow[0]
            for label, settings in VARIANTS:
                lines = plan(engine, sql, values, settings)
                print(f"\n{name}, {label}: {lines[-1] if lines else 'no plan'}")
                if not settings:
                    print("\n".join(lines))
    finally:
        engine.dispose()


if __name__ == "__main__":
    try:
        for asked in sys.argv[1:] or QUESTIONS:
            measure(asked)
    except Exception as error:
        # Database errors may contain connection details.
        sys.exit(f"Speed check stopped ({type(error).__name__}).")
