"""PostgreSQL search in the text of PDF images. Research retrieval must never import it."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Select, String, and_, column, func, select, true, tuple_
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.document_titles import display_title
from investment_research.infrastructure.database.image_text import (
    current_document,
    current_reading,
)
from investment_research.infrastructure.database.session import SessionFactory
from investment_research.modules.documents.persistence import DocumentRow, DocumentVersionRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.image_text_persistence import (
    ImageTextPageRow,
    ImageTextRunRow,
)
from investment_research.modules.processing.image_text_runs import ImageTextPageState
from investment_research.modules.search.domain import RetrievalFilters
from investment_research.modules.search.image_text import (
    ImageTextHit,
    make_excerpt,
    rank_pages,
)
from investment_research.modules.search.page_context import term_weights

from .postgresql import term_query, within_filters

type PageKey = tuple[UUID, int]


@dataclass(frozen=True, slots=True)
class PostgresImageTextSearch:
    sessions: SessionFactory

    def search(
        self,
        context: WorkspaceContext,
        *,
        normalized_query: str,
        filters: RetrievalFilters,
        limit: int,
    ) -> tuple[ImageTextHit, ...]:
        with self.sessions.begin() as db:
            terms = tuple(
                db.scalar(
                    select(func.tsvector_to_array(func.to_tsvector("english", normalized_query)))
                )
                or ()
            )
            if not terms:
                return ()
            pages: dict[PageKey, frozenset[str]] = {
                (run_id, page): frozenset(
                    term for term, found in zip(terms, matches, strict=True) if found
                )
                for run_id, page, matches in db.execute(matches_statement(context, filters, terms))
            }
            weights = term_weights(frozenset(terms), pages.values())
            best = rank_pages(pages, weights, limit)
            return _load(db, context, filters, best, weights) if best else ()


def matches_statement(
    context: WorkspaceContext, filters: RetrievalFilters, terms: Sequence[str]
) -> Select[Any]:
    """Tell for every eligible page which words it holds. No page text leaves the database."""
    page = ImageTextPageRow
    found = array([page.search_vector.bool_op("@@")(term_query(term)) for term in terms])
    return _eligible(select(page.run_id, page.page_number, found), context, filters)


def hits_statement(
    context: WorkspaceContext, filters: RetrievalFilters, keys: Sequence[PageKey]
) -> Select[Any]:
    """Check the eligibility again while loading the few pages of the result."""
    page = ImageTextPageRow
    return _eligible(
        select(
            page.run_id,
            page.page_number,
            DocumentRow.id,
            DocumentVersionRow.id,
            display_title(),
            DocumentVersionRow.published_at,
        ),
        context,
        filters,
    ).where(tuple_(page.run_id, page.page_number).in_(keys))


def lines_statement(context: WorkspaceContext, keys: Sequence[PageKey]) -> Select[Any]:
    """Return the lines of a page in reading order with the stemmed words of each line."""
    page = ImageTextPageRow
    lines = (
        func.unnest(func.string_to_array(page.text, "\n"))
        .table_valued(column("line", String), with_ordinality="ordinal")
        .render_derived()
    )
    return (
        select(
            page.run_id,
            page.page_number,
            lines.c.line,
            func.tsvector_to_array(func.to_tsvector("english", lines.c.line)),
        )
        .select_from(page)
        .join(lines, true())
        .where(
            page.workspace_id == context.workspace_id,
            tuple_(page.run_id, page.page_number).in_(keys),
        )
        .order_by(page.run_id, page.page_number, lines.c.ordinal)
    )


def _load(
    db: Session,
    context: WorkspaceContext,
    filters: RetrievalFilters,
    keys: Sequence[PageKey],
    weights: Mapping[str, float],
) -> tuple[ImageTextHit, ...]:
    found: dict[PageKey, tuple[UUID, UUID, str, datetime | None]] = {
        (run_id, page): (document, version, title, published_at)
        for run_id, page, document, version, title, published_at in db.execute(
            hits_statement(context, filters, keys)
        )
    }
    lines: dict[PageKey, list[tuple[str, frozenset[str]]]] = defaultdict(list)
    for run_id, page, line, words in db.execute(lines_statement(context, keys)):
        lines[run_id, page].append((line, frozenset(words)))
    return tuple(
        ImageTextHit(
            document_id=document,
            document_version_id=version,
            title=title,
            published_at=published_at,
            page_number=key[1],
            excerpt=make_excerpt(lines[key], weights),
        )
        for key in keys
        if key in found and key in lines
        for document, version, title, published_at in (found[key],)
    )


def _eligible(
    statement: Select[Any], context: WorkspaceContext, filters: RetrievalFilters
) -> Select[Any]:
    page, run, version = ImageTextPageRow, ImageTextRunRow, DocumentVersionRow
    return within_filters(
        statement.select_from(page)
        .join(run, and_(run.workspace_id == page.workspace_id, run.id == page.run_id))
        .join(DocumentRow, current_document())
        .join(
            version,
            and_(version.workspace_id == run.workspace_id, version.id == run.document_version_id),
        )
        .where(
            page.workspace_id == context.workspace_id,
            page.state == ImageTextPageState.READ,
            current_reading(),
        ),
        filters,
    )
