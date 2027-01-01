"""Resolve explicit report references separately from the facts they discuss."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from investment_research.modules.documents.domain import DocumentCategory
from investment_research.modules.search.contracts import LexicalSearchHit
from investment_research.modules.search.observation_dates import requested_observation_date
from investment_research.modules.search.page_context import (
    contains_reported_quantity,
    term_weights,
    weighted_overlap,
)
from investment_research.modules.search.quarter_context import (
    QuarterPassage,
    ReportingQuarter,
    comparison_quarters,
    report_quarter,
)

_REPORT_REFERENCE = re.compile(
    r"\b(?:in|from|based on|between|according to)\s+(?:the|its)\s+"
    r"(?P<period>q[1-4](?:\s+and\s+q[1-4])?(?:\s+(?:fy\s*)?20\d{2})?)\s+"
    r"(?P<format>(?:earnings |results |financial results )?(?:release|call|video))s?\b",
    re.IGNORECASE,
)
_REMARKS_REFERENCE = r"(?:earnings\s+call\s+)?(?:prepared\s+)?remarks"
_CITATION_REPORT_REFERENCE = re.compile(
    r"\b(?:in|from|based on|according to)\s+(?:the|its|(?P<issuer>[\w.-]+)['\u2019]s)\s+"
    r"(?P<period>q[1-4]\s+(?:fy\s*)?20\d{2}|"
    r"(?P<ordinal_period>fy\s*20\d{2}\s+(?:first|second|third|fourth)[ -]quarter))\s+"
    rf"(?P<format>{_REMARKS_REFERENCE}|"
    r"(?:earnings |results |financial results |press )?(?:release|call|video|presentation))\b",
    re.IGNORECASE,
)
_REPORT_MENTION = re.compile(
    rf"\b(?:{_REMARKS_REFERENCE}|"
    r"releases?|calls?(?:\s+transcripts?)?|videos?|presentations?|transcripts?)\b",
    re.IGNORECASE,
)
_REPORT_FORMAT = {
    "release": re.compile(r"\b(?:release|financial results)\b"),
    "call": re.compile(r"\b(?:earnings call|transcript)\b"),
    "video": re.compile(
        r"\b(?:(?:results|transcript) video|transcript.*financial results"
        r"|financial results.*transcript)\b"
    ),
    "presentation": re.compile(r"\bpresentation\b"),
    "remarks": re.compile(r"\bprepared\s+remarks\b"),
}
_COMPACT_REPORT_PERIOD = re.compile(r"\b[1-4]q(?:20)?\d{2}\b")
_SHORT_FISCAL_TITLE = re.compile(r"\bfy\s*(?:20)?\d{2}\s*/?\s*q[1-4]\s*$")
# A new upload starts as "other", so a short title has to work before the owner sorts it.
_SHORT_TITLE_CATEGORIES = (DocumentCategory.EARNINGS_BRIEF, DocumentCategory.OTHER)
_FORECAST = re.compile(r"\b(?:outlook|guidance|forecast\w*|expect\w*|project\w*)\b", re.I)
_ADJUSTED_BASIS = r"(?:adjusted|non\s*[-\u2013]?\s*gaap)"
_PAIRED_BASIS_QUESTION = re.compile(
    rf"\b(?:gaap and {_ADJUSTED_BASIS}|{_ADJUSTED_BASIS} and gaap)\s+"
    r"(?P<metric>[a-z]+(?:[ -][a-z]+){0,4}?)(?:\s+(?:levels?|amounts?|values?))?\s+"
    r"(?:did|does|will)\b",
    re.I,
)
_FISCAL_YEAR = re.compile(r"\b(?:fy\s*|fiscal\s+(?:year\s+)?)(20\d{2})\b", re.I)
_SEQUENTIAL = re.compile(r"\b(?:sequential\w*|quarter[- ]over[- ]quarter)\b", re.I)
_OUTLOOK_INTRO = re.compile(
    r"\b(?:turning|moving) to (?:our |the )?(?P<period>[^.!?]{1,60}?)\s+(?:outlook|guidance)\b",
    re.I,
)
_QUARTER_LABELS = ("first", "second", "third", "fourth")
_QUERY_NOISE = frozenset(
    {
        "chang",
        "come",
        "expect",
        "forecast",
        "level",
        "manag",
        "move",
        "report",
        "updat",
    }
)


@dataclass(frozen=True, slots=True)
class ReportSourceRequest:
    quarters: tuple[ReportingQuarter, ...]
    format: str
    content_query: str
    forecast_quarter: ReportingQuarter | None
    forecast_fiscal_year: str | None
    issuer: str | None = None
    ordinal_release: bool = False


def requested_citation_report(question: str) -> ReportSourceRequest | None:
    """Recognize a single explicitly cited, dated quarterly source."""

    reference = _CITATION_REPORT_REFERENCE.search(question)
    if reference is None or sum(1 for _ in _REPORT_MENTION.finditer(question)) != 1:
        return None
    quarter = report_quarter(reference["period"])
    if quarter is None:
        return None
    format_name = reference["format"].lower().split()[-1]
    return ReportSourceRequest(
        (quarter,),
        format_name,
        question,
        None,
        None,
        issuer=reference["issuer"],
        ordinal_release=reference["ordinal_period"] is not None and format_name == "release",
    )


def requested_report_source(question: str) -> ReportSourceRequest | None:
    """Keep the source period apart from a separate forecast period in the question."""
    references = tuple(_REPORT_REFERENCE.finditer(question))
    if len(references) != 1 or requested_observation_date(question) is not None:
        return None
    reference = references[0]
    format_name = reference["format"].lower().split()[-1]
    content = " ".join((question[: reference.start()] + " " + question[reference.end() :]).split())
    forecast_quarter = report_quarter(content)
    forecast_year = _FISCAL_YEAR.search(content)
    source_period = reference["period"]
    quarters = comparison_quarters(source_period)
    if not quarters:
        quarter = report_quarter(source_period)
        if quarter is None and forecast_quarter is not None:
            year_prefix = "FY" if forecast_quarter.fiscal else ""
            quarter = report_quarter(f"{source_period} {year_prefix}{forecast_quarter.year}")
            if quarter is not None and quarter.number >= forecast_quarter.number:
                return None
        if quarter is None:
            return None
        quarters = (quarter,)
    if format_name != "video" and (
        not _FORECAST.search(content)
        or (
            (forecast_quarter is None or forecast_quarter in quarters)
            and (forecast_year is None or any(q.year == int(forecast_year[1]) for q in quarters))
        )
    ):
        return None
    return ReportSourceRequest(
        quarters=quarters,
        format=format_name,
        content_query=content,
        forecast_quarter=forecast_quarter,
        forecast_fiscal_year=forecast_year[1] if forecast_year else None,
    )


def requested_report_period(
    title: str, request: ReportSourceRequest, *, category: DocumentCategory | None = None
) -> ReportingQuarter | None:
    normalized = re.sub(r"[-_]+", " ", title).casefold()
    period = report_quarter(normalized)
    short_release = (
        request.ordinal_release
        and category in _SHORT_TITLE_CATEGORIES
        and _SHORT_FISCAL_TITLE.search(normalized) is not None
    )
    if period is None or not (_REPORT_FORMAT[request.format].search(normalized) or short_release):
        return None
    if request.format == "release" and re.search(
        r"\b(?:call|transcript|presentation|video)\b", normalized
    ):
        return None
    return next(
        (
            quarter
            for quarter in request.quarters
            if quarter.matches(period)
            or (
                quarter.fiscal is True
                and period.fiscal is None
                and (quarter.number, quarter.year) == (period.number, period.year)
                and _COMPACT_REPORT_PERIOD.search(normalized)
            )
        ),
        None,
    )


def report_source_passages(
    request: ReportSourceRequest,
    reports: Mapping[UUID, ReportingQuarter],
    passages: Sequence[QuarterPassage],
    query_lexemes: frozenset[str],
) -> tuple[LexicalSearchHit, ...]:
    """Return one qualifying passage per requested source period."""
    terms = query_lexemes - _QUERY_NOISE
    if not terms:
        return ()
    paired_amounts = _paired_forecast_amounts(request.content_query)
    nominees: list[LexicalSearchHit] = []
    for quarter in request.quarters:
        scoped = [p for p in passages if reports.get(p.hit.document_id) == quarter]
        weights = term_weights(terms, (p.lexemes for p in scoped))
        best = min(
            (
                p
                for p in scoped
                if p.lexemes & terms
                and contains_reported_quantity(p.hit.text)
                and _has_forecast_evidence(request, p.hit.text)
                and (
                    paired_amounts is None or _has_both_forecast_amounts(paired_amounts, p.hit.text)
                )
            ),
            key=lambda p: (
                _forecast_intro(request, p.hit.text) is None,
                -weighted_overlap(p.lexemes, weights),
                len(p.hit.text),
                p.hit.chunk_id,
            ),
            default=None,
        )
        if best is None:
            return ()
        nominees.append(_forecast_continuation(request, best, scoped, terms).hit)
    return tuple(nominees)


def _paired_forecast_amounts(question: str) -> re.Pattern[str] | None:
    """Tie both accounting bases to the requested metric and nearby currency amounts."""
    request = _PAIRED_BASIS_QUESTION.search(question)
    if request is None:
        return None
    words = request["metric"].split()
    last = words.pop()
    metric = r"\s+".join([*map(re.escape, words), rf"{re.escape(last.removesuffix('s'))}s?"])
    return re.compile(
        rf"\b(?P<basis>{_ADJUSTED_BASIS}|gaap)\s+{metric}\b"
        r"\s*(?:(?:is|are)\s+(?:expected|forecast|projected)\s+to\s+(?:be|reach)\s+|:\s*)?"
        r"(?:approximately\s+|about\s+|~\s*)?[$€£]\s*\d",
        re.I,
    )


def _has_both_forecast_amounts(pattern: re.Pattern[str], body: str) -> bool:
    bases = {match["basis"].lower() == "gaap" for match in pattern.finditer(body)}
    return len(bases) == 2


def _quarter_label(quarter: ReportingQuarter) -> str:
    return rf"(?:q{quarter.number}|{_QUARTER_LABELS[quarter.number - 1]}[ -]+quarter)"


def _has_forecast_evidence(request: ReportSourceRequest, body: str) -> bool:
    if request.format == "video":
        return True
    if not _FORECAST.search(body):
        return False
    if request.forecast_quarter is not None:
        quarter = request.forecast_quarter
        return any(
            period["year"] in {None, str(quarter.year)}
            for period in re.finditer(
                rf"\b{_quarter_label(quarter)}\b(?:[\s-]+(?:of\s+)?(?:fy|fiscal(?: year)?)?"
                r"\s*(?P<year>20\d{2})\b)?",
                body,
                re.I,
            )
        )
    return bool(
        request.forecast_fiscal_year and request.forecast_fiscal_year in _FISCAL_YEAR.findall(body)
    )


def _forecast_intro(request: ReportSourceRequest, body: str) -> re.Match[str] | None:
    if request.format != "call" or not _SEQUENTIAL.search(request.content_query):
        return None
    quarter = request.forecast_quarter
    if quarter is None:
        return None
    return next(
        (
            intro
            for intro in _OUTLOOK_INTRO.finditer(body)
            if re.search(rf"\b{_quarter_label(quarter)}\b", intro["period"], re.I)
        ),
        None,
    )


def _forecast_continuation(
    request: ReportSourceRequest,
    anchor: QuarterPassage,
    scoped: Sequence[QuarterPassage],
    terms: frozenset[str],
) -> QuarterPassage:
    page = anchor.hit.page_number
    intro = _forecast_intro(request, anchor.hit.text)
    if page is None or intro is None or _SEQUENTIAL.search(anchor.hit.text, intro.end()):
        return anchor
    return max(
        (
            candidate
            for candidate in scoped
            if candidate.hit.document_version_id == anchor.hit.document_version_id
            and candidate.hit.page_number == page + 1
            and candidate.lexemes & terms
            and _SEQUENTIAL.search(candidate.hit.text)
            and _FORECAST.search(candidate.hit.text)
            and contains_reported_quantity(candidate.hit.text)
        ),
        key=lambda p: (len(p.lexemes & terms), -len(p.hit.text), p.hit.chunk_id),
        default=anchor,
    )
