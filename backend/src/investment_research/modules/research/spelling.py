"""Conservative, provider-free spelling suggestions for English research questions."""

import re
from functools import cache
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from investment_research.modules.companies.application import CompanyService
from investment_research.modules.companies.contracts import CompanyListPage, CompanyListQuery
from investment_research.modules.companies.domain import COMPANY_NAME_MAX_LENGTH, company_name_key
from investment_research.modules.identity.domain import WorkspaceContext

MAX_SPELLING_EDITS: Final = 8

_CORRECTIONS = {
    "acquistion": "acquisition",
    "annouced": "announced",
    "comapny": "company",
    "custmoers": "customers",
    "divident": "dividend",
    "earnigns": "earnings",
    "expneses": "expenses",
    "finanical": "financial",
    "forcast": "forecast",
    "guidnace": "guidance",
    "incom": "income",
    "investement": "investment",
    "margn": "margin",
    "opertaing": "operating",
    "quater": "quarter",
    "quaters": "quarters",
    "reprot": "report",
    "reveune": "revenue",
    "reveneu": "revenue",
    "revnue": "revenue",
}
_QUESTION_WORD = re.compile(
    r'(?i:https?://\S+|www\.\S+)|[\w.+-]+@[\w.-]+|"[^"\n]*"'
    r"|\u201c[^\u201d\n]*\u201d|\u2018[^\u2019\n]*\u2019"
    r"|(?<!\w)'[^'\n]*'(?!\w)"
    r"|(?<![\w@$#./&'%\u2019\-])(?P<word>[A-Za-z]+)(?!(?:[\w@$#/&'%\u2019\-]|\.\w))",
)
_CUSTOMER_QUESTION = re.compile(
    r"^\s*(?:which|what)\s+(?P<typo>costumers)\s+(?:does|did)\s+"
    r"(?P<company>[A-Za-z][\w.&-]*(?:[ \t]+[\w.&-]+){0,3}?)\s+have\b",
    re.IGNORECASE | re.ASCII,
)
_POSSESSIVE_QUESTION = re.compile(
    r"^\s*(?:how|why)\s+did\s+(?P<possessive>(?P<company>[a-z]+)s)\s+"
    r"(?:operating|opertaing|revenue|earnings|income|incom|gross margin)\b",
    re.IGNORECASE | re.ASCII,
)


class QuestionSpellingEdit(BaseModel):
    """One proposed replacement, using code-point offsets into the submitted question."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    start: int = Field(strict=True, ge=0)
    end: int = Field(strict=True, gt=0)
    replacement: str = Field(pattern=r"^[A-Za-z]+(?:'s)?$", max_length=128)


def _is_known_company(term: str, page: CompanyListPage) -> bool:
    """Admit an exact ticker or an unambiguous leading company name."""

    if page.next_cursor is not None or len(page.items) != 1:
        return False
    company = page.items[0]
    name = company_name_key(company.name)
    key = company_name_key(term)
    return (
        name == key
        or name.startswith((f"{key} ", f"{key}."))
        or (company.ticker is not None and company.ticker.casefold() == key)
    )


def suggest_question_spelling(
    question: str, *, context: WorkspaceContext, companies: CompanyService
) -> tuple[QuestionSpellingEdit, ...]:
    """Offer reviewed edits only, leaving literal and ambiguous text alone."""

    words = {
        (match.start("word"), match.end("word")): word
        for match in _QUESTION_WORD.finditer(question)
        if (word := match.group("word")) is not None
    }
    candidates: dict[tuple[int, int], tuple[str, str | None]] = {
        span: (correction, None)
        for span, word in words.items()
        if word.islower() and (correction := _CORRECTIONS.get(word)) is not None
    }
    customer = _CUSTOMER_QUESTION.match(question)
    if customer is not None and words.get(customer.span("typo")) == "costumers":
        candidates[customer.span("typo")] = ("customers", customer["company"])

    possessive = _POSSESSIVE_QUESTION.match(question)
    if possessive is not None:
        span = possessive.span("possessive")
        company = possessive["company"]
        if words.get(span) == possessive["possessive"] and company.istitle():
            candidates[span] = (f"{company}'s", company)

    if len(candidates) > MAX_SPELLING_EDITS:
        return ()

    @cache
    def lookup(term: str) -> CompanyListPage:
        return companies.list_companies(context, CompanyListQuery(q=term, page_size=2))

    return tuple(
        QuestionSpellingEdit(start=start, end=end, replacement=replacement)
        for (start, end), (replacement, company) in sorted(candidates.items())
        if not lookup(words[start, end].casefold()).items
        and (
            company is None
            or (
                len(company) <= COMPANY_NAME_MAX_LENGTH
                and _is_known_company(company, lookup(company.casefold()))
            )
        )
    )
