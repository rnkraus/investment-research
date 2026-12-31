"""Derive bounded company lookup terms from the question."""

import re
import unicodedata
from collections.abc import Sequence, Set
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from investment_research.modules.companies.domain import (
    COMPANY_NAME_MAX_LENGTH,
    COMPANY_TICKER_MAX_LENGTH,
    company_name_key,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.research.follow_up import KnownCompany

_NAME_WORD = re.compile(r"(?<!\w)[\w][\w.'\u2019&-]*")
_TICKER = re.compile(r"(?<![\w.-])\$?([A-Z0-9]+(?:[.-][A-Z0-9]+)*)(?!\w)")
_MAX_NAME_WORDS = 8


def name_phrases(question: str) -> set[str]:
    """Return every run of words that could name a company, as written in the question."""

    phrases: set[str] = set()
    words = tuple(_NAME_WORD.finditer(question))
    for start, word in enumerate(words):
        end = word.start()
        for following in words[start : start + _MAX_NAME_WORDS]:
            if end != word.start() and not question[end : following.start()].isspace():
                break
            end = following.end()
            phrase = " ".join(question[word.start() : end].split()).rstrip(".")
            if 0 < len(phrase) <= COMPANY_NAME_MAX_LENGTH:
                phrases.add(phrase)
    return phrases


def company_lookup_terms(
    question: str, *, explicit_mention: bool = False
) -> tuple[set[str], set[str]]:
    """Build exact name keys and uppercase ticker candidates without loading companies."""

    question = unicodedata.normalize("NFC", question)
    if explicit_mention:
        name = question.strip()
        ticker_match = _TICKER.fullmatch(name.upper())
        return {company_name_key(name)}, (
            {ticker_match[1]}
            if ticker_match and len(ticker_match[1]) <= COMPANY_TICKER_MAX_LENGTH
            else set()
        )
    names = {company_name_key(phrase) for phrase in name_phrases(question)}
    tickers = {
        ticker
        for match in _TICKER.finditer(question)
        if (ticker := match[1])
        and len(ticker) <= COMPANY_TICKER_MAX_LENGTH
        and (match[0].startswith("$") or (len(ticker) >= 3 and any(c.isalpha() for c in ticker)))
    }
    return names, tickers


@dataclass(frozen=True, slots=True)
class CompanyPriorityMatch:
    document_ids: frozenset[UUID]
    reason: Literal[
        "preferred_documents_found",
        "no_candidate_documents",
        "match_limit_exceeded",
        "no_company_match",
        "ambiguous_company_mention",
        "no_reviewed_candidate_documents",
    ]
    matched_company_count: int | None = None


class CompanyPriorityReader(Protocol):
    def resolve(
        self,
        context: WorkspaceContext,
        question: str,
        document_ids: Set[UUID],
        *,
        explicit_mention: bool = False,
    ) -> CompanyPriorityMatch:
        """Resolve an unambiguous company mention and report why it can be prioritized."""


class CompanyMentionReader(Protocol):
    def mentioned_companies(
        self, context: WorkspaceContext, texts: Sequence[str]
    ) -> tuple[KnownCompany, ...]:
        """Return workspace companies named in the texts, or none when there are too many.

        The result only lets follow-up rules recognize names; it never becomes a filter.
        """
