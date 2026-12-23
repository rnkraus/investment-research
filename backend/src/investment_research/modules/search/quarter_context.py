"""Fill missing evidence for explicitly requested reporting quarters."""

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from investment_research.modules.documents.domain import DocumentCategory
from investment_research.modules.search.application import normalize_search_unicode
from investment_research.modules.search.contracts import (
    LexicalSearchHit,
    SelectedRetrievalCandidate,
)
from investment_research.modules.search.domain import RetrievalOrigin
from investment_research.modules.search.observation_dates import requested_observation_date
from investment_research.modules.search.page_context import (
    STRUCTURED_CONTEXT_LIMIT,
    contains_reported_quantity,
    content_phrases,
    term_weights,
    weighted_overlap,
)

QUARTER_REPORT_LIMIT = 256
QUARTER_COMPARISON_DOCUMENT_LIMIT = 8
QUARTER_PASSAGE_LIMIT = 2048
_PROTECTED_SELECTIONS = 4
_QUARTER = re.compile(
    r"\b(?:q(?P<leading>[1-4])\b(?:[\s-]*(?P<fiscal>fy[\s-]*)?"
    r"(?P<year>20\d{2}|(?<=fy)\d{2})(?!\d))?|"
    r"(?P<trailing>[1-4])q(?P<compact>20\d{2}|\d{2})?\b)",
    re.IGNORECASE,
)
_ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4}
_ORDINAL_WORD = rf"\b(?:{'|'.join(_ORDINALS)})\b"
_WORD_QUARTER = re.compile(rf"({_ORDINAL_WORD})[ -]quarter\b", re.IGNORECASE)
_WORD_QUARTER_LIST = re.compile(
    rf"({_ORDINAL_WORD}(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+){_ORDINAL_WORD})+)"
    r"\s+quarters\b",
    re.IGNORECASE,
)
_YEAR = re.compile(r"(?<!\d)(20\d{2})(?!\d)")
_FISCAL_YEAR = re.compile(r"\b(?:fy[\s-]*|fiscal(?:[\s-]+year)?[\s-]+)(20\d{2}|\d{2})\b", re.I)
_FISCAL_QUARTER = re.compile(r"\bfiscal(?:[ -]+year)?[ -]+q[1-4]\b", re.IGNORECASE)
_CALENDAR = re.compile(r"\bcalendar\b", re.IGNORECASE)
_OUTLOOK = re.compile(r"\b(?:outlook|guidance|forecast\w*|expect\w*)\b", re.IGNORECASE)
_CAPITAL_SPENDING = re.compile(r"\b(?:capital[\s-]+expenditures?|capex)\b", re.IGNORECASE)
_RELEASE_LABEL = r"(?:earnings|(?:financial[\s-]+)?results|quarterly|press)[\s-]+release"
_RELEASE_TITLE = re.compile(rf"\b{_RELEASE_LABEL}\b", re.IGNORECASE)
_REQUESTED_RELEASES = re.compile(
    rf"\b(?:{_RELEASE_LABEL}|q[1-4]\b(?:[\s-]+(?:fy\s*)?20\d{{2}})?[\s-]+release)s?\b"
    r"|\brespective releases\b",
    re.IGNORECASE,
)
_OTHER_REPORT_FORMATS = re.compile(r"\b(?:transcripts?|presentations?|slides?)\b", re.IGNORECASE)
_QUANTITY_QUESTION = re.compile(
    r"\b(?:how (?:much|many)|what (?:level|amount|rates?|percentage)|growth rates?)\b",
    re.IGNORECASE,
)
_REQUESTED_CALL = re.compile(
    r"\b(?:earnings[\s-]+call|q[1-4](?:\s+(?:fy\s*)?20\d{2})?\s+call|transcripts?)\b",
    re.IGNORECASE,
)
_TRANSCRIPT_DESCRIPTION = re.compile(
    r"^\s*how did\b[^?]*\b(?:describe|discuss|explain|characterize)\b",
    re.IGNORECASE,
)
_CALL_TITLE = re.compile(r"\b(?:earnings[\s-]+call|transcripts?)\b", re.IGNORECASE)
_MEASURE_LABEL = re.compile(r"\b\d+(?:\.\d+)?\s*[-\u2013]\s*[a-z][a-z-]+\b", re.I)
_SEQUENTIAL = re.compile(
    r"\b(?:sequential(?:ly)?|(?:prior|previous|preceding) quarter|quarter[- ]over[- ]quarter)\b",
    re.IGNORECASE,
)
_AMOUNT_PATTERN = r"[$€£]\s*\d[\d.,]*\s*(?:billion|million)\b"
_AMOUNT = re.compile(_AMOUNT_PATTERN, re.IGNORECASE)
_AMOUNT_WITH_CHANGE = re.compile(
    rf"(?P<amount>{_AMOUNT_PATTERN})\s*[,;\u2013-]?\s*(?:up|down|increased|decreased)"
    r"\s+(?:by\s+)?\d+(?:\.\d+)?\s*%\s*(?:sequentially|"
    r"(?:from|versus|vs\.?|over)\s+(?:the\s+)?(?:prior|previous|preceding) quarter)",
    re.IGNORECASE,
)
_REVENUE_CLAUSE_BOUNDARY = re.compile(r"(?:\?\s+|,?\s+and\s+)(?=what\b)", re.IGNORECASE)
_ANNUAL_REVENUE_REQUEST = re.compile(
    r"\b(?:full[- ]year|annual)\s+(?:(?P<year>20\d{2})\s+)?revenue\b",
    re.IGNORECASE,
)
_FORECAST_REQUEST = re.compile(r"\b(?:guid\w*|outlook|forecast\w*|project\w*)\b", re.IGNORECASE)
_REPORTED_REVENUE_REQUEST = re.compile(
    r"^what\s+(?:was\s+)?(?:q[1-4](?:\s+(?:fy\s*)?20\d{2})?\s+)?"
    r"(?:(?:total|net)\s+)?revenue\b",
    re.IGNORECASE,
)
_REPORTED_REQUEST = re.compile(r"\b(?:report\w*|record\w*|post\w*|recogniz\w*)\b", re.IGNORECASE)
_REVENUE_GUIDANCE_RANGE = re.compile(
    r"\b(?:full[- ]year|annual)\s+(?:(?P<year>20\d{2})\s+)?"
    r"revenue\s+(?:guidance|outlook|forecast)\b[^.!?]{0,40}?"
    r"[$€£]\s*\d[\d.,]*\s*(?:million|billion)?\s*(?:[-\u2013\u2014]|to)\s*"
    r"[$€£]?\s*\d[\d.,]*\s*(?:million|billion)\b",
)
_REVENUE_TABLE_UNITS = re.compile(r"(?:\b(?:dollars|usd)\s+|\$\s*)in\s+(?:millions|billions)\b")
_TABLE_CURRENCY_PAIR = r"[$€£]\s*\d[\d,.]*\s*[$€£]\s*\d[\d,.]*"
_REVENUE_TABLE_ROW = re.compile(
    rf"{_TABLE_CURRENCY_PAIR}\s*(?:(?:total|net)\s+)?revenue\b"
    rf"|(?<![a-z])(?:(?:total|net)\s+)?revenue\s+{_TABLE_CURRENCY_PAIR}"
)
_US_DOLLAR = r"(?:\bu\.?\s*s\.?[\s-]*dollars?\b|\busd\b|\bus\$)"
_REVENUE = re.compile(r"\brevenue\b")
_YEAR_OVER_YEAR = r"\b(?:year[- ]over[- ]year|yoy|from (?:a year earlier|the prior year))\b"
_ANNUAL_GROWTH_REQUEST = re.compile(rf"\bannual growth\b|{_YEAR_OVER_YEAR}")
_US_REVENUE_GROWTH = re.compile(
    rf"{_US_DOLLAR}.{{0,70}}?\brevenue\b\s+(?:(?:was|were|of|reached|totaled|stood at)\s+)?"
    r"(?:\bus\$|(?<!\w)\$)"
    r"\s*\d[\d.,]*\s*(?:million|billion)\b\s*,?\s*(?:which\s+)?"
    r"(?:up|down|increased|decreased|grew|rose|fell|declined)\s+(?:by\s+)?"
    rf"\d+(?:\.\d+)?\s*%\s*{_YEAR_OVER_YEAR}"
)
_DILUTED_EPS = r"\bdiluted\s+(?:eps|earnings\s+per\s+share)\b"
_EPS_PAIR_REQUEST = re.compile(
    rf"\b(?:reported and adjusted|adjusted and reported)\s+{_DILUTED_EPS}"
)
_EPS_LABEL = re.compile(rf"(?P<adjusted>\b(?:adjusted|non[- ]gaap)\s+)?{_DILUTED_EPS}")
_EPS_AMOUNT = re.compile(
    r"\s*(?:(?:\(\d+\)|\[\d+\])\s*)?(?:(?:was|were|of|at)\s+|"
    r"(?:grew|rose|fell|increased|decreased|declined)\s+(?:by\s+)?"
    r"\d+(?:\.\d+)?\s*%\s+to\s+)?\$\s*\d+(?:\.\d+)?"
)
_ADJUSTED_BASIS = re.compile(r"\b(?:non\s*-?\s*gaap|adjusted)\s*(?:\(\*+\))?\s+basis\b")
_REPORTED_CLAUSE_BOUNDARY = re.compile(r"(?<!u\.s\.)(?<=[.!?])\s+|[;\u2022\uf0b7]")
_NET_SALES = r"\bnet sales\b"
_GROSS_MARGIN = r"\bgross margins?\b"
_ADJUSTED_METRIC = r"\b(?:adjusted|non\s*[-\u2013]?\s*gaap)\b"
_MARGIN_PAIR_REQUEST = re.compile(
    rf"(?:\b(?:reported|gaap) and {_ADJUSTED_METRIC}"
    rf"|{_ADJUSTED_METRIC} and (?:reported|gaap))\s+{_GROSS_MARGIN}",
    re.IGNORECASE,
)
_GAAP_MARGIN_REQUEST = re.compile(rf"\bgaap\s+{_GROSS_MARGIN}")
_NET_SALES_AMOUNT = re.compile(
    rf"{_NET_SALES}\s+(?:(?:of|was|were|reached|totaled)\s+)?{_AMOUNT_PATTERN}"
)
_GROSS_MARGIN_PERCENT = re.compile(
    rf"(?:(?P<adjusted>{_ADJUSTED_METRIC})\s+)?(?P<gaap>\bgaap\s+)?{_GROSS_MARGIN}"
    r"\s+(?:(?:of|was|were|reached|%)\s+)?[-\u2212]?\d+(?:\.\d+)?\s*%"
)
_MARGIN_ADJUSTMENT_SUFFIX = re.compile(rf"\s*(?:\(\s*|on\s+(?:an?\s+)?){_ADJUSTED_METRIC}")
_PROFITABILITY = r"\bprofitability\b"
_CAUSE_QUESTION = re.compile(r"\b(?:what (?:drove|caused|explains?)|why did)\b")
_LEVEL_QUESTION = re.compile(r"\bwhat (?:level|rate|percentage)\b")
_PROFITABILITY_WITH_CAUSE = re.compile(
    rf"{_PROFITABILITY}\s+(?:(?:of|was|reached|stood at)\s+|"
    r"(?:improved|increased|decreased|fell|rose|declined)"
    r"(?:\s+(?:sequentially|year[- ]over[- ]year))?\s+to\s+)?"
    r"\d+(?:\.\d+)?\s*%\s*,?\s*(?:driven by|due to|because of|reflecting)\s+\w"
)
_QUERY_NOISE = frozenset(
    {
        "chang",
        "compar",
        "expect",
        "includ",
        "measur",
        "move",
        "pres",
        "quarter",
        "releas",
        "report",
        "result",
        "revis",
        "sequenti",
        "year",
    }
)


@dataclass(frozen=True, slots=True)
class ReportingQuarter:
    """A reported period whose year is independent of the publication year."""

    number: int
    year: int
    fiscal: bool | None

    def matches(self, reported: ReportingQuarter) -> bool:
        return (self.number, self.year) == (reported.number, reported.year) and (
            self.fiscal is None or self.fiscal == reported.fiscal
        )


@dataclass(frozen=True, slots=True)
class QuarterReport:
    """Canonical catalog metadata for one eligible quarterly document."""

    title: str
    category: DocumentCategory
    published_at: datetime | None


@dataclass(frozen=True, slots=True)
class SingleQuarterRequest:
    """A quantity or transcript description requested from one reporting quarter."""

    quarter: ReportingQuarter
    require_quantity: bool


@dataclass(frozen=True, slots=True)
class QuarterPassage:
    """An eligible original passage with PostgreSQL's English search lexemes."""

    hit: LexicalSearchHit
    lexemes: frozenset[str]


def _normalized(text: str) -> str:
    return " ".join(normalize_search_unicode(text).casefold().split())


def _year(value: str) -> int:
    year = int(value)
    return year + 2000 if year < 100 else year


def _periods(text: str) -> tuple[ReportingQuarter, ...]:
    text = _WORD_QUARTER_LIST.sub(
        lambda match: " and ".join(
            f"Q{_ORDINALS[ordinal.lower()]}"
            for ordinal in re.findall(_ORDINAL_WORD, match[1], re.IGNORECASE)
        ),
        text,
    )
    text = _WORD_QUARTER.sub(lambda match: f"Q{_ORDINALS[match[1].lower()]}", text)
    fiscal_years = {_year(match[1]) for match in _FISCAL_YEAR.finditer(text)}
    years = {_year(match[1]) for match in _YEAR.finditer(text)} | fiscal_years
    default_year = next(iter(years)) if len(years) == 1 else None
    calendar = bool(_CALENDAR.search(text))
    has_fiscal_label = bool(_FISCAL_QUARTER.search(text))
    if calendar and (fiscal_years or has_fiscal_label):
        return ()

    periods: list[ReportingQuarter] = []
    for match in _QUARTER.finditer(text):
        year_text = match["year"] or match["compact"]
        year = _year(year_text) if year_text else default_year
        if year is None:
            # A repeated label can refer to one previously resolved quarter.
            prior = {
                period
                for period in periods
                if period.number == int(match["leading"] or match["trailing"])
            }
            if len(prior) != 1:
                return ()
            continue
        is_fiscal = (
            match["fiscal"] or year in fiscal_years or (has_fiscal_label and year == default_year)
        )
        fiscal = True if is_fiscal else False if calendar else None
        period = ReportingQuarter(int(match["leading"] or match["trailing"]), year, fiscal)
        if period not in periods:
            periods.append(period)
    return tuple(periods)


def comparison_quarters(question: str) -> tuple[ReportingQuarter, ...]:
    """Resolve exactly two labeled quarters and keep exact observations on their own path."""
    if requested_observation_date(question) is not None:
        return ()
    periods = _periods(question)
    return periods if len(periods) == 2 and periods[0].fiscal == periods[1].fiscal else ()


def report_quarter(title: str) -> ReportingQuarter | None:
    """Derive a period only from a title that identifies one quarter and year."""
    periods = _periods(title)
    return periods[0] if len(periods) == 1 else None


def requested_single_quarter(question: str) -> SingleQuarterRequest | None:
    """Recognize a bounded quantitative or descriptive follow-up for one quarter."""
    quantitative = bool(
        _QUANTITY_QUESTION.search(question)
        or (
            _MARGIN_PAIR_REQUEST.search(question)
            and not (_OUTLOOK.search(question) or _FORECAST_REQUEST.search(question))
        )
    )
    descriptive = bool(
        _REQUESTED_CALL.search(question) and _TRANSCRIPT_DESCRIPTION.search(question)
    )
    if not (quantitative or descriptive) or requested_observation_date(question) is not None:
        return None
    quarter = report_quarter(question)
    return SingleQuarterRequest(quarter, require_quantity=quantitative) if quarter else None


def restrict_requested_quarter_call(
    question: str,
    reports: dict[UUID, ReportingQuarter],
    titles: Mapping[UUID, str],
) -> dict[UUID, ReportingQuarter]:
    """Keep title-identified calls and transcripts when the question requests one."""
    if not _REQUESTED_CALL.search(question):
        return reports
    return {
        document_id: period
        for document_id, period in reports.items()
        if _CALL_TITLE.search(titles[document_id])
    }


def prefer_quarter_releases(
    question: str,
    quarters: Sequence[ReportingQuarter],
    reports: dict[UUID, ReportingQuarter],
    titles: Mapping[UUID, str],
) -> dict[UUID, ReportingQuarter]:
    """Narrow explicit release comparisons only when every quarter has a matching release."""
    if not _REQUESTED_RELEASES.search(question) or _OTHER_REPORT_FORMATS.search(question):
        return reports
    releases = {
        document_id: period
        for document_id, period in reports.items()
        if _RELEASE_TITLE.search(titles[document_id])
        and not _OTHER_REPORT_FORMATS.search(titles[document_id])
    }
    return releases if set(releases.values()) == set(quarters) else reports


def _actual_revenue_row(body: str, quarter: ReportingQuarter) -> re.Match[str] | None:
    # PDF extraction can join adjacent column headers, such as Q3'25Q3'26.
    period = re.search(
        rf"(?<![a-z])q{quarter.number}\s*['\u2019]?\s*"
        rf"(?:{quarter.year}|{quarter.year % 100:02d})(?!\d)",
        body,
    )
    if period is None:
        return None
    units = _REVENUE_TABLE_UNITS.search(body, max(0, period.start() - 60), period.end() + 90)
    if units is None:
        return None
    header_end = max(period.end(), units.end())
    return _REVENUE_TABLE_ROW.search(body, header_end, header_end + 160)


def revenue_forecast_actual_request(
    question: str,
    quarters: Sequence[ReportingQuarter],
) -> tuple[ReportingQuarter, ReportingQuarter, str | None] | None:
    """Identify the two reporting periods and the optional outlook year."""

    parts = _REVENUE_CLAUSE_BOUNDARY.split(question)
    if len(parts) != 2 or len(quarters) != 2:
        return None
    forecast, actual = parts
    annual = _ANNUAL_REVENUE_REQUEST.search(forecast)
    if (
        annual is None
        or not _FORECAST_REQUEST.search(forecast)
        or not _REPORTED_REVENUE_REQUEST.match(actual)
        or not _REPORTED_REQUEST.search(actual)
        or _FORECAST_REQUEST.search(actual)
    ):
        return None
    for part, quarter in zip(parts, quarters, strict=True):
        labels = {int(match["leading"] or match["trailing"]) for match in _QUARTER.finditer(part)}
        if labels != {quarter.number}:
            return None
    return quarters[0], quarters[1], annual["year"]


def revenue_forecast_actual_passages(
    question: str,
    quarters: Sequence[ReportingQuarter],
    reports: Mapping[UUID, ReportingQuarter],
    passages: Sequence[QuarterPassage],
) -> tuple[LexicalSearchHit, ...]:
    """Find a revenue outlook range and a reported revenue table for distinct quarters."""

    request = revenue_forecast_actual_request(question, quarters)
    if request is None:
        return ()
    outlook_quarter, actual_quarter, outlook_year = request
    outlooks: list[tuple[int, int, UUID, LexicalSearchHit]] = []
    actuals: list[tuple[int, int, UUID, LexicalSearchHit]] = []
    for item in passages:
        hit = item.hit
        period = reports.get(hit.document_id)
        body = _normalized(hit.text)
        if period == outlook_quarter:
            for match in _REVENUE_GUIDANCE_RANGE.finditer(body):
                if outlook_year is None or outlook_year == match["year"]:
                    outlooks.append((match.start(), len(body), hit.chunk_id, hit))
                    break
        elif period == actual_quarter and (row := _actual_revenue_row(body, actual_quarter)):
            actuals.append((row.start(), len(body), hit.chunk_id, hit))
    if not outlooks or not actuals:
        return ()
    return min(outlooks, key=lambda item: item[:3])[3], min(actuals, key=lambda item: item[:3])[3]


def _sequential_quarter(
    question: str, quarters: Sequence[ReportingQuarter]
) -> ReportingQuarter | None:
    if len(quarters) != 2:
        return None
    cue = _SEQUENTIAL.search(question)
    if cue is None:
        return None
    clause = re.split(r"[.;!?]", question[cue.start() :], maxsplit=1)[0]
    labels = {int(match["leading"] or match["trailing"]) for match in _QUARTER.finditer(clause)}
    matches = [quarter for quarter in quarters if quarter.number in labels]
    if len(matches) == 1:
        return matches[0]
    first, last = sorted(quarters, key=lambda quarter: (quarter.year, quarter.number))
    if not labels and last.year * 4 + last.number - (first.year * 4 + first.number) == 1:
        return last
    return None


def _metric_amounts(question: str, hits: Sequence[SelectedRetrievalCandidate]) -> set[str]:
    phrases = [
        " ".join(pair) for pair in content_phrases(question) if {"revenue", "sales"} & set(pair)
    ]
    amounts: set[str] = set()
    for hit in hits:
        text = _normalized(hit.text)
        for phrase in phrases:
            for marker in re.finditer(rf"\b{re.escape(phrase)}\b", text):
                amount = _AMOUNT.search(text, marker.end(), marker.end() + 120)
                if amount is not None:
                    amounts.add(_normalized(amount[0]))
    return amounts


def _reported_clauses(body: str) -> Iterator[str]:
    return (
        clause
        for clause in _REPORTED_CLAUSE_BOUNDARY.split(body)
        if not (_OUTLOOK.search(clause) or _FORECAST_REQUEST.search(clause))
    )


def _has_us_revenue_growth(body: str) -> bool:
    return any(_US_REVENUE_GROWTH.search(clause) for clause in _reported_clauses(body))


def _has_reported_and_adjusted_eps(body: str, *, allow_basis_clause: bool = False) -> bool:
    values = {
        label["adjusted"] is not None
        or (allow_basis_clause and _ADJUSTED_BASIS.search(clause, 0, label.start()) is not None)
        for clause in _reported_clauses(body)
        for label in _EPS_LABEL.finditer(clause)
        if _EPS_AMOUNT.match(clause, label.end())
    }
    return values == {False, True}


def requested_paired_eps_evidence(question: str) -> Callable[[str], bool] | None:
    """Recognize separately labelled EPS values, including an explicit adjusted basis clause."""
    if not _EPS_PAIR_REQUEST.search(question):
        return None
    return lambda body: _has_reported_and_adjusted_eps(body, allow_basis_clause=True)


def _has_profitability_with_cause(body: str) -> bool:
    return any(_PROFITABILITY_WITH_CAUSE.search(clause) for clause in _reported_clauses(body))


def _reported_margin_bases(body: str, *, explicit_gaap: bool = False) -> set[bool]:
    """Identify whether reported margin values are adjusted."""
    return {
        match["adjusted"] is not None
        or _ADJUSTED_BASIS.search(clause, 0, match.start()) is not None
        or _MARGIN_ADJUSTMENT_SUFFIX.match(clause, match.end()) is not None
        for clause in _reported_clauses(body)
        for match in _GROSS_MARGIN_PERCENT.finditer(clause)
        if not explicit_gaap or match["gaap"] is not None
    }


def _asks_for_reported_gaap_margin(question: str) -> bool:
    return bool(
        _GAAP_MARGIN_REQUEST.search(question)
        and not re.search(_ADJUSTED_METRIC, question)
        and not (_OUTLOOK.search(question) or _FORECAST_REQUEST.search(question))
    )


def _requested_metric_evidence(
    question: str, *, single_quarter: bool
) -> Callable[[str], bool] | None:
    if (
        single_quarter
        and re.search(_PROFITABILITY, question)
        and _CAUSE_QUESTION.search(question)
        and _LEVEL_QUESTION.search(question)
        and not (_OUTLOOK.search(question) or _FORECAST_REQUEST.search(question))
    ):
        return _has_profitability_with_cause
    if _EPS_PAIR_REQUEST.search(question):
        return _has_reported_and_adjusted_eps
    if _MARGIN_PAIR_REQUEST.search(question) and not (
        _OUTLOOK.search(question) or _FORECAST_REQUEST.search(question)
    ):
        return lambda body: _reported_margin_bases(body) == {False, True}
    if _asks_for_reported_gaap_margin(question):
        return lambda body: False in _reported_margin_bases(body)
    if (
        re.search(_US_DOLLAR, question)
        and _REVENUE.search(question)
        and _ANNUAL_GROWTH_REQUEST.search(question)
    ):
        return _has_us_revenue_growth
    return None


def _reported_sales_and_margin_passages(
    question: str,
    quarters: Sequence[ReportingQuarter],
    reports: Mapping[UUID, ReportingQuarter],
    ranked: Sequence[QuarterPassage],
) -> tuple[LexicalSearchHit, ...]:
    """Find both reported quantities for each requested quarter in existing rank order."""
    if not (
        len(quarters) == 2
        and re.search(r"\breported\b", question)
        and re.search(_NET_SALES, question)
        and re.search(_GROSS_MARGIN, question)
        and not (
            re.search(_ADJUSTED_METRIC, question)
            or _OUTLOOK.search(question)
            or _FORECAST_REQUEST.search(question)
            or _SEQUENTIAL.search(question)
        )
    ):
        return ()

    sales: dict[ReportingQuarter, LexicalSearchHit] = {}
    margins: dict[ReportingQuarter, LexicalSearchHit] = {}
    for item in ranked:
        hit = item.hit
        quarter = reports.get(hit.document_id)
        if quarter is None or quarter not in quarters or (quarter in sales and quarter in margins):
            continue
        clauses = tuple(_reported_clauses(_normalized(hit.text)))
        if quarter not in sales and any(_NET_SALES_AMOUNT.search(clause) for clause in clauses):
            sales[quarter] = hit
        if quarter not in margins and False in _reported_margin_bases(_normalized(hit.text)):
            margins[quarter] = hit

    if not all(quarter in sales and quarter in margins for quarter in quarters):
        return ()
    return tuple(hit for quarter in quarters for hit in (sales[quarter], margins[quarter]))


def add_quarter_context(
    question: str,
    quarters: Sequence[ReportingQuarter],
    reports: Mapping[UUID, ReportingQuarter],
    passages: Sequence[QuarterPassage],
    query_lexemes: frozenset[str],
    selected: tuple[SelectedRetrievalCandidate, ...],
    *,
    chunk_limit: int,
    character_limit: int,
    require_quantity: bool = True,
) -> tuple[SelectedRetrievalCandidate, ...]:
    """Add bounded evidence for recognized requests about reporting quarters."""
    if not passages:
        return selected
    query_terms = frozenset(
        term for term in query_lexemes - _QUERY_NOISE if term.isalpha() and len(term) > 1
    )
    weights = term_weights(query_terms, (item.lexemes for item in passages))
    phrases = content_phrases(question)
    normalized_question = _normalized(question)
    measure_labels = set(_MEASURE_LABEL.findall(normalized_question))
    asks_capital_outlook = bool(_OUTLOOK.search(question) and _CAPITAL_SPENDING.search(question))
    prefer_explicit_gaap = _asks_for_reported_gaap_margin(normalized_question)
    requested_evidence = _requested_metric_evidence(
        normalized_question, single_quarter=len(quarters) == 1
    )

    def score(text: str, lexemes: frozenset[str]) -> float:
        normalized = _normalized(text)
        return (
            weighted_overlap(lexemes, weights)
            + 3 * len(phrases & content_phrases(normalized))
            + 8 * len(measure_labels.intersection(_MEASURE_LABEL.findall(normalized)))
            + 6
            * bool(
                asks_capital_outlook and _CAPITAL_SPENDING.search(text) and _OUTLOOK.search(text)
            )
        )

    by_id = {item.hit.chunk_id: item for item in passages}
    ranked = sorted(
        (
            item
            for item in passages
            if not require_quantity or contains_reported_quantity(item.hit.text)
        ),
        key=lambda item: (
            not (
                prefer_explicit_gaap
                and False in _reported_margin_bases(_normalized(item.hit.text), explicit_gaap=True)
            ),
            not (requested_evidence is not None and requested_evidence(_normalized(item.hit.text))),
            -score(item.hit.text, item.lexemes),
            len(item.hit.text),
            item.hit.chunk_id,
        ),
    )
    additions: list[LexicalSearchHit] = []
    for quarter in quarters:
        match = next((p for p in ranked if reports.get(p.hit.document_id) == quarter), None)
        if match is not None and score(match.hit.text, match.lexemes) > 0:
            additions.append(match.hit)

    change_quarter = _sequential_quarter(question, quarters)
    if change_quarter is not None:
        anchors = _metric_amounts(
            question, [hit for hit in selected if reports.get(hit.document_id) == change_quarter]
        )
        for passage in ranked:
            hit = passage.hit
            if reports.get(hit.document_id) == change_quarter and any(
                _normalized(match["amount"]) in anchors
                for match in _AMOUNT_WITH_CHANGE.finditer(_normalized(hit.text))
            ):
                additions.append(hit)
                break

    requested = _reported_sales_and_margin_passages(normalized_question, quarters, reports, ranked)
    bounds = {"chunk_limit": chunk_limit, "character_limit": character_limit}
    if requested:
        fitted = _fit_quarter_passages(requested, selected, reports, by_id, score, **bounds)
        if {hit.chunk_id for hit in requested} <= {hit.chunk_id for hit in fitted}:
            return fitted
    return _fit_quarter_passages(additions, selected, reports, by_id, score, **bounds)


def _fit_quarter_passages(
    additions: Sequence[LexicalSearchHit],
    selected: tuple[SelectedRetrievalCandidate, ...],
    reports: Mapping[UUID, ReportingQuarter],
    by_id: Mapping[UUID, QuarterPassage],
    score: Callable[[str, frozenset[str]], float],
    *,
    chunk_limit: int,
    character_limit: int,
) -> tuple[SelectedRetrievalCandidate, ...]:
    result = list(selected)
    protected = {hit.chunk_id for hit in additions} | {
        hit.chunk_id for hit in selected[:_PROTECTED_SELECTIONS]
    }
    for hit in additions:
        if any(item.chunk_id == hit.chunk_id for item in result):
            continue
        structured_full = sum(item.origin is RetrievalOrigin.STRUCTURED for item in result) >= (
            STRUCTURED_CONTEXT_LIMIT
        )
        removable = sorted(
            (
                (rank, item)
                for rank, item in enumerate(result)
                if item.chunk_id not in protected
                and (not structured_full or item.origin is RetrievalOrigin.STRUCTURED)
            ),
            key=lambda pair: (
                pair[1].document_id in reports,
                score(pair[1].text, by_id[pair[1].chunk_id].lexemes)
                if pair[1].chunk_id in by_id
                else 0.0,
                -pair[0],
            ),
        )
        removal_options: list[int | None] = [rank for rank, _ in removable]
        if len(result) < chunk_limit and not structured_full:
            removal_options.insert(0, None)
        for position in removal_options:
            kept = [item for rank, item in enumerate(result) if rank != position]
            if sum(len(item.text) for item in kept) + len(hit.text) <= character_limit:
                kept.insert(
                    _PROTECTED_SELECTIONS,
                    SelectedRetrievalCandidate(
                        **hit.model_dump(),
                        origin=RetrievalOrigin.STRUCTURED,
                        rank=1,
                        selection_rank=1,
                    ),
                )
                result = kept
                break
    return tuple(
        item.model_copy(update={"selection_rank": rank}) for rank, item in enumerate(result, 1)
    )
