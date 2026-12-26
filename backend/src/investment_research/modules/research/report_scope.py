"""Resolve an explicit quarterly PDF reference from eligible reviewed company links."""

import re
from collections.abc import Hashable, Sequence
from dataclasses import dataclass, field
from uuid import UUID

from investment_research.modules.documents.domain import DocumentCategory
from investment_research.modules.research.company_priority import company_lookup_terms
from investment_research.modules.search.report_source_context import (
    requested_citation_report,
    requested_report_period,
)

PROTECTED = 4
LOCAL_LIMIT = 8
_FOLLOW_UP = re.compile(r"\bfollow[\s_\-\u2010-\u2015]*up\b", re.I)
_EARNINGS_CALL = re.compile(r"\bearnings\s+(?:conference\s+)?call\b", re.I)


@dataclass(frozen=True)
class Issuer:
    id: UUID
    name: str = field(repr=False)
    ticker: str | None = field(repr=False)


@dataclass(frozen=True)
class Report:
    version: UUID
    title: str = field(repr=False)
    category: DocumentCategory
    issuers: tuple[Issuer, ...] = field(repr=False)


def resolve(
    question: str, reports: Sequence[Report], *, distinguish_calls: bool
) -> tuple[str, UUID | None]:
    """Return a version only when both issuer and report are unambiguous."""
    request = requested_citation_report(question)
    if request is None:
        return "no_single_reference", None
    names, tickers = company_lookup_terms(re.sub(r"(?<=\w)['\u2019]s\b", "", question))
    companies = {c for report in reports for c in report.issuers}
    matches = {
        c
        for c in companies
        if c.name in names
        or c.ticker in tickers
        or (
            c.ticker
            and len(c.ticker) >= 4
            and c.ticker.casefold() in names
            and c.name.startswith(c.ticker.casefold() + " ")
        )
    }
    if request.issuer:
        explicit, symbols = company_lookup_terms(request.issuer, explicit_mention=True)
        owners = {c for c in companies if c.name in explicit or c.ticker in symbols}
        if len(owners) != 1 or matches - owners:
            return "ambiguous_issuer", None
        matches = owners
    if len(matches) != 1:
        return "ambiguous_issuer" if matches else "missing_issuer", None
    issuer = next(iter(matches))
    eligible = [
        r
        for r in reports
        if issuer in r.issuers
        and requested_report_period(r.title, request, category=r.category) is not None
    ]
    # The historical v1 control keeps follow-ups in the pool.
    if (
        distinguish_calls
        and request.format == "call"
        and re.search(r"\bearnings\s+call\b", question, re.I)
    ):
        if _FOLLOW_UP.search(question.replace("_", " ")):
            return "ambiguous_report", None
        eligible = [r for r in eligible if not _FOLLOW_UP.search(r.title.replace("_", " "))]
        # A transcript alone does not identify the event. Never use this
        # positive check to break a tie between remaining transcripts.
        if len(eligible) == 1:
            title = re.sub(r"[_\-\u2010-\u2015]+", " ", eligible[0].title)
            if not _EARNINGS_CALL.search(title):
                return "ambiguous_report", None
    if len(eligible) != 1 or len(eligible[0].issuers) != 1:
        return "ambiguous_report" if eligible else "missing_report", None
    return "resolved", eligible[0].version


def supplement[T: Hashable](global_ids: list[T], local: list[T]) -> list[T]:
    """Keep the leading global hits and reuse the existing lexical budget."""
    if not local:
        return global_ids
    merged = dict.fromkeys([*global_ids[:PROTECTED], *local[:LOCAL_LIMIT], *global_ids])
    return list(merged)[: len(global_ids)]
