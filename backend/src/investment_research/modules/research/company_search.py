"""Search the documents of companies named in the question in addition to the whole archive."""

import re
import unicodedata
from collections.abc import Sequence
from itertools import zip_longest
from typing import Protocol
from uuid import UUID

from investment_research.modules.companies.domain import company_name_key
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.search.contracts import (
    LexicalSearchHit,
    LexicalSearchQuery,
    QualifiedDenseHit,
)
from investment_research.modules.search.domain import RetrievalFilters

# A question that names more companies is about the whole archive.
MAX_COMPANIES = 5
MIN_SHORT_NAME = 4
_MAX_SHORT_NAME_WORDS = 3
_WORD = re.compile(r"(?<!\w)\w[\w.&-]*")


class CompanySearchReader(Protocol):
    def companies_to_search(self, context: WorkspaceContext, question: str) -> tuple[UUID, ...]:
        """Return the workspace companies named in the question, or none if there are too many.

        The result only adds candidates. It never limits the search of the archive.
        """


def short_name_keys(question: str) -> frozenset[str]:
    """Return capitalized phrases that could be the first words of a registered name."""
    words = tuple(_WORD.finditer(unicodedata.normalize("NFC", question)))
    keys: set[str] = set()
    for start, word in enumerate(words):
        if not word[0][0].isupper():
            continue
        phrase = ""
        for following in words[start : start + _MAX_SHORT_NAME_WORDS]:
            phrase = f"{phrase} {following[0]}".strip().rstrip(".")
            if len(phrase) >= MIN_SHORT_NAME:
                keys.add(company_name_key(phrase))
    return frozenset(keys)


def company_queries(
    query: LexicalSearchQuery, companies: Sequence[UUID], limit: int
) -> tuple[LexicalSearchQuery, ...]:
    """Narrow the same question to each company. All other filters stay in force."""
    return tuple(
        query.model_copy(
            update={
                "filters": RetrievalFilters.model_validate(
                    {**query.filters.model_dump(), "company_id": company}
                ),
                "candidate_limit": limit,
                "report_question": None,
            }
        )
        for company in companies
    )


def allows_company_search(filters: RetrievalFilters) -> bool:
    """The user's own choice of companies, authors or focus documents takes precedence.

    A company filter and an author filter widen each other, so they cannot be combined here.
    """
    return not (filters.selected_companies or filters.has_attribution or filters.focus_versions)


def merge_company_hits[Hit: LexicalSearchHit | QualifiedDenseHit](
    archive: tuple[Hit, ...], companies: Sequence[tuple[Hit, ...]], additions: int
) -> tuple[Hit, ...]:
    """Take the best hit of each search in turn. Every hit from the archive is kept."""
    known = {hit.chunk_id: hit for hit in archive}
    merged: dict[UUID, Hit] = {}
    for group in zip_longest(archive, *companies):
        for hit in group:
            if hit is None or hit.chunk_id in merged:
                continue
            if hit.chunk_id not in known:
                if additions == 0:
                    continue
                additions -= 1
            # Scores of different scopes are not comparable, so a shared hit keeps the archive's.
            merged[hit.chunk_id] = known.get(hit.chunk_id, hit)
    return tuple(merged.values())
