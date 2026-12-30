"""Resolve company mentions against workspace-scoped canonical metadata."""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Sequence, Set
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.session import SessionFactory
from investment_research.modules.companies.domain import alias_is_written, company_name_key
from investment_research.modules.companies.persistence import CompanyAliasRow, CompanyRow
from investment_research.modules.documents.persistence import DocumentCompanyRow, DocumentRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.research.company_priority import (
    CompanyPriorityMatch,
    company_lookup_terms,
    name_phrases,
)
from investment_research.modules.research.company_search import MAX_COMPANIES, short_name_keys
from investment_research.modules.research.follow_up import KNOWN_COMPANY_LIMIT, KnownCompany

# "Halden's margins" names Halden; the lookup terms keep the possessive as part of the word.
_POSSESSIVE = re.compile(r"(?<=\w)['\u2019]s(?!\w)", re.IGNORECASE)


# A cut-off list could make an ambiguous short name look unique.
_MAX_SHORT_NAME_ROWS = 100
_NAME_ENDS = (" ", ",", ".")


def _phrases(text: str) -> set[str]:
    text = unicodedata.normalize("NFC", text)
    return name_phrases(text) | name_phrases(_POSSESSIVE.sub("", text))


def _aliases_in(
    session: Session, context: WorkspaceContext, phrases: Set[str], *, any_case: bool = False
) -> dict[UUID, tuple[str, ...]]:
    """Return the further names from the company details that the phrases contain."""

    written: dict[str, list[str]] = defaultdict(list)
    for phrase in phrases:
        written[company_name_key(phrase)].append(phrase)
    if not written:
        return {}
    found: dict[UUID, tuple[str, ...]] = {}
    for company, name, key in session.execute(
        select(CompanyAliasRow.company_id, CompanyAliasRow.name, CompanyAliasRow.normalized_name)
        .where(
            CompanyAliasRow.workspace_id == context.workspace_id,
            CompanyAliasRow.normalized_name.in_(list(written)),
        )
        .order_by(CompanyAliasRow.normalized_name)
    ).tuples():
        if any_case or any(alias_is_written(name, phrase) for phrase in written[key]):
            found[company] = (*found.get(company, ()), name)
    return found


class PostgresCompanyPriorityReader:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def resolve(
        self,
        context: WorkspaceContext,
        question: str,
        document_ids: Set[UUID],
        *,
        explicit_mention: bool = False,
    ) -> CompanyPriorityMatch:
        if not document_ids:
            return CompanyPriorityMatch(frozenset(), "no_candidate_documents")
        names, tickers = company_lookup_terms(question, explicit_mention=explicit_mention)
        phrases = {question.strip()} if explicit_mention else _phrases(question)
        with self._session_factory() as session:
            aliases = _aliases_in(session, context, phrases, any_case=explicit_mention)
            company_scope = select(
                CompanyRow.id, CompanyRow.normalized_name, CompanyRow.ticker
            ).where(CompanyRow.workspace_id == context.workspace_id)
            matches = (
                session.execute(
                    company_scope.where(
                        or_(CompanyRow.normalized_name.in_(names), CompanyRow.ticker.in_(tickers))
                    ).limit(21)
                )
                .tuples()
                .all()
            )
            if (
                explicit_mention
                and not matches
                and not aliases
                and len(prefix := next(iter(names), "")) >= 4
            ):
                matches = (
                    session.execute(
                        company_scope.where(
                            CompanyRow.normalized_name.startswith(f"{prefix} ", autoescape=True)
                        ).limit(2)
                    )
                    .tuples()
                    .all()
                )
            if len(matches) > 20:
                return CompanyPriorityMatch(frozenset(), "match_limit_exceeded")
            # A retired manual short name can hide a reviewed full company name.
            # Only replace an empty, tickerless exact match. Check the entire
            # workspace, since an active document may be outside the result set.
            if len(matches) == 1:
                old_id, short, symbol = matches[0]
                if (
                    symbol is None
                    and short in names
                    and len(short) >= 4
                    and short.isascii()
                    and short.isalpha()
                ):
                    linked = session.scalar(
                        select(DocumentCompanyRow.document_id)
                        .join(
                            DocumentRow,
                            (DocumentRow.workspace_id == DocumentCompanyRow.workspace_id)
                            & (DocumentRow.id == DocumentCompanyRow.document_id),
                        )
                        .where(
                            DocumentCompanyRow.workspace_id == context.workspace_id,
                            DocumentCompanyRow.company_id == old_id,
                            DocumentRow.lifecycle_state == "ACTIVE",
                        )
                        .limit(1)
                    )
                    if linked is None:
                        alternatives = (
                            session.execute(
                                company_scope.where(CompanyRow.ticker == short.upper()).limit(2)
                            )
                            .tuples()
                            .all()
                        )
                        if len(alternatives) == 1 and alternatives[0][1].startswith(short + " "):
                            matches = alternatives
            ticker_matches = {ticker.casefold() for _, _, ticker in matches if ticker in tickers}
            company_ids = {
                company_id
                for company_id, name, ticker in matches
                if explicit_mention or ticker in tickers or name not in ticker_matches
            } | aliases.keys()
            if not company_ids:
                return CompanyPriorityMatch(frozenset(), "no_company_match", 0)
            if len(company_ids) > 1:
                return CompanyPriorityMatch(
                    frozenset(), "ambiguous_company_mention", len(company_ids)
                )
            preferred_documents = frozenset(
                session.scalars(
                    select(DocumentCompanyRow.document_id).where(
                        DocumentCompanyRow.workspace_id == context.workspace_id,
                        DocumentCompanyRow.company_id == next(iter(company_ids)),
                        DocumentCompanyRow.document_id.in_(document_ids),
                        DocumentCompanyRow.review_status == "REVIEWED",
                    )
                )
            )
            return CompanyPriorityMatch(
                preferred_documents,
                "preferred_documents_found"
                if preferred_documents
                else "no_reviewed_candidate_documents",
                1,
            )

    def mentioned_companies(
        self, context: WorkspaceContext, texts: Sequence[str]
    ) -> tuple[KnownCompany, ...]:
        """Match exact names, tickers and further names in the trusted workspace.

        Too many matches return none.
        """

        names: set[str] = set()
        tickers: set[str] = set()
        phrases: set[str] = set()
        for text in texts:
            phrases |= _phrases(text)
            for variant in {text, _POSSESSIVE.sub("", text)}:
                found_names, found_tickers = company_lookup_terms(variant)
                names |= found_names
                tickers |= found_tickers
        if not names and not tickers:
            return ()
        with self._session_factory() as session:
            aliases = _aliases_in(session, context, phrases)
            rows = (
                session.execute(
                    select(CompanyRow.id, CompanyRow.name, CompanyRow.ticker)
                    .where(
                        CompanyRow.workspace_id == context.workspace_id,
                        or_(
                            CompanyRow.normalized_name.in_(names),
                            CompanyRow.ticker.in_(tickers),
                            CompanyRow.id.in_(list(aliases)),
                        ),
                    )
                    .order_by(CompanyRow.normalized_name.asc(), CompanyRow.id.asc())
                    .limit(KNOWN_COMPANY_LIMIT + 1)
                )
                .tuples()
                .all()
            )
        if len(rows) > KNOWN_COMPANY_LIMIT:
            # Too many candidates to tell which is meant: no name is copied.
            return ()
        return tuple(
            KnownCompany(company_id, name, ticker, aliases.get(company_id, ()))
            for company_id, name, ticker in rows
        )

    def companies_to_search(self, context: WorkspaceContext, question: str) -> tuple[UUID, ...]:
        """Match names, tickers and unambiguous short names such as Acme for Acme Holdings."""

        named = {company.company_id for company in self.mentioned_companies(context, (question,))}
        short_names = short_name_keys(_POSSESSIVE.sub("", question))
        if short_names:
            with self._session_factory() as session:
                rows = (
                    session.execute(
                        select(CompanyRow.id, CompanyRow.normalized_name)
                        .where(
                            CompanyRow.workspace_id == context.workspace_id,
                            or_(
                                *(
                                    CompanyRow.normalized_name.startswith(
                                        key + end, autoescape=True
                                    )
                                    for key in sorted(short_names)
                                    for end in _NAME_ENDS
                                )
                            ),
                        )
                        .limit(_MAX_SHORT_NAME_ROWS + 1)
                    )
                    .tuples()
                    .all()
                )
            if len(rows) <= _MAX_SHORT_NAME_ROWS:
                for key in short_names:
                    ends = tuple(key + end for end in _NAME_ENDS)
                    matches = [company for company, name in rows if name.startswith(ends)]
                    if len(matches) == 1:
                        named.add(matches[0])
        return tuple(sorted(named)) if len(named) <= MAX_COMPANIES else ()
