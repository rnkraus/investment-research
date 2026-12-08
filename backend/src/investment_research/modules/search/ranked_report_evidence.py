"""Preserve a qualifying report passage from the existing fused candidate pool."""

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from uuid import UUID

from investment_research.modules.search.contracts import (
    LexicalSearchHit,
    QualifiedDenseHit,
    SelectedRetrievalCandidate,
)
from investment_research.modules.search.observation_dates import requested_observation_date
from investment_research.modules.search.quarter_context import (
    ReportingQuarter,
    report_quarter,
    requested_paired_eps_evidence,
)

_FUSED_CANDIDATE_LIMIT = 20
_FINANCING = re.compile(r"\b(?:financing|facilit(?:y|ies)|loans?|credit agreement)\b", re.I)
_MATURITY = re.compile(r"\b(?:maturit(?:y|ies)|tenor)\b", re.I)
_INTEREST = re.compile(r"\b(?:interest|spreads?)\b", re.I)
_FINANCING_AMOUNT = re.compile(r"[$€£]\s*\d[\d,.]*\s*(?:million|billion|mn|bn)\b", re.I)
_MATURITY_TERM = re.compile(
    r"\b\d+\s*[- ]\s*(?:day|month|year)s?\s+(?:maturity|tenor)\b"
    r"|\b(?:maturity|tenor)\s+(?:of\s+|is\s+)?\d+\s+(?:days?|months?|years?)\b",
    re.I,
)
_INTEREST_TERM = re.compile(
    r"\b(?:interest|spread)\b.{0,80}?\d+(?:\.\d+)?\s*(?:%|bps\b|basis points\b)", re.I
)
_CASH_DIVIDEND_REQUEST = re.compile(r"\bcash dividend\b.+\bper common share\b")
_CASH_DIVIDEND = re.compile(
    r"\bcash dividend(?:\s+(?:of|was))?\s+[$€£]\s*\d+(?:\.\d+)?\s+per\s+"
    r"(?:(?:common|ordinary)\s+share\b|share\s+on\s+"
    r"(?:(?:its|our|the)\s+)?(?:common\b|class\s+[abc]\b))"
)
_SEQUENTIAL_REQUEST = re.compile(
    r"\bwhat\s+(?P<basis>non\s*-?\s*gaap|gaap|adjusted)\s+"
    r"(?P<metric>[a-z]+(?:[ -][a-z]+){0,4})\s+did\b.*\bsequentially\b"
)
_DIRECTIONAL_PERCENT = r"(?:up\s+\d+(?:\.\d+)?%|down\s+\d+(?:\.\d+)?%|flat)"
_AMOUNT = r"[$€£]\s*\d[\d,.]*"
_TABLE_HEADER = re.compile(
    r"\b(?P<basis>non\s*-?\s*gaap|gaap|adjusted)\s*(?:\(\*+\))?"
    r"\s+quarterly financial results\b"
)
_TABLE_COLUMNS = re.compile(
    r"\bq[1-4]\s*['\u2019]?(?:20)?\d{2}\s+y/y\s+q[1-4]\s*['\u2019]?(?:20)?\d{2}\s+q/q\b"
)
_FULL_CAPACITY = re.compile(r"\bfull capacity\b")
_PRESENTATION = re.compile(r"\bpresentation\b")
_TECHNICAL_ID = re.compile(r"\b(?=[a-z0-9]*\d)[a-z][a-z0-9]{2,}\b")
_FISCAL_LABEL = re.compile(r"(?:fy(?:20)?\d{2}|q[1-4])")
_MILESTONE_DATE = re.compile(
    r"\b(?:by|from|in|during|through)\s+"
    r"(?:(?:the\s+)?(?:end|start)\s*(?:of\s*|[-\u2013])?|(?:early|late|mid)[ -]?)?"
    r"(?:20\d{2}|q[1-4]|h[12]|january|february|march|april|may|june|july|august|"
    r"september|october|november|december)\b"
)


@dataclass(frozen=True, slots=True)
class RankedReportRequest:
    quarter: ReportingQuarter
    supports: Callable[[str], bool]
    presentation_required: bool = False


def requested_ranked_report(question: str) -> RankedReportRequest | None:
    """Admit requests with a single period and a concrete evidence requirement."""
    quarter = report_quarter(question)
    if quarter is None or requested_observation_date(question) is not None:
        return None
    query = " ".join(question.casefold().split())
    if _CASH_DIVIDEND_REQUEST.search(query):
        return RankedReportRequest(quarter, lambda body: bool(_CASH_DIVIDEND.search(body)))
    if paired_eps := requested_paired_eps_evidence(query):
        return RankedReportRequest(quarter, paired_eps)
    if sequential := _SEQUENTIAL_REQUEST.search(query):
        return RankedReportRequest(
            quarter, _sequential_evidence(sequential["metric"], sequential["basis"] != "gaap")
        )
    if query.startswith("when ") and _FULL_CAPACITY.search(query) and _PRESENTATION.search(query):
        anchors = {
            term for term in _TECHNICAL_ID.findall(query) if not _FISCAL_LABEL.fullmatch(term)
        }
        if len(anchors) == 1:
            anchor = re.escape(next(iter(anchors)))
            milestone = re.compile(rf"\b{anchor}\b[^.!?]{{0,100}}\bfull capacity\b")
            return RankedReportRequest(
                quarter,
                lambda body: any(
                    _MILESTONE_DATE.search(body, match.end(), match.end() + 115)
                    for match in milestone.finditer(body)
                ),
                presentation_required=True,
            )
    return None


def _sequential_evidence(metric: str, adjusted: bool) -> Callable[[str], bool]:
    row = re.compile(
        rf"\b{re.escape(metric)}\s*(?:\([$€£][mb]\))?\s+{_AMOUNT}\s+{_AMOUNT}\s+"
        rf"{_DIRECTIONAL_PERCENT}\s+{_AMOUNT}\s+{_DIRECTIONAL_PERCENT}(?=\s|$)"
    )

    def supports(body: str) -> bool:
        for match in row.finditer(body):
            headings = list(
                _TABLE_HEADER.finditer(body, max(0, match.start() - 1200), match.start())
            )
            if not headings:
                continue
            header = headings[-1]
            if (header["basis"] != "gaap") == adjusted and _TABLE_COLUMNS.search(
                body, header.end(), match.start()
            ):
                return True
        return False

    return supports


def ranked_report_passage(
    request: RankedReportRequest,
    titles: Mapping[UUID, str],
    hits: Iterable[LexicalSearchHit | QualifiedDenseHit],
    ranks: Mapping[UUID, int],
    selected: tuple[SelectedRetrievalCandidate, ...],
) -> LexicalSearchHit | None:
    """Nominate one qualified hit, allowing a current selection to satisfy the request."""
    reports = set()
    for doc_id, title in titles.items():
        normalized = re.sub(r"[-_]+", " ", title).casefold()
        reported = report_quarter(normalized)
        if (
            reported is not None
            and request.quarter.matches(reported)
            and (not request.presentation_required or _PRESENTATION.search(normalized))
        ):
            reports.add(doc_id)

    def supports(hit: LexicalSearchHit | QualifiedDenseHit | SelectedRetrievalCandidate) -> bool:
        return hit.document_id in reports and request.supports(
            " ".join(hit.text.casefold().split())
        )

    if not reports or any(supports(hit) for hit in selected):
        return None
    hit = min(
        (
            candidate
            for candidate in hits
            if (rank := ranks.get(candidate.chunk_id)) is not None
            and rank <= _FUSED_CANDIDATE_LIMIT
            and supports(candidate)
        ),
        key=lambda candidate: ranks[candidate.chunk_id],
        default=None,
    )
    if hit is None:
        return None
    return LexicalSearchHit(**hit.model_dump(exclude={"raw_score"}), raw_score=1.0)


def ranked_financing_terms(
    question: str,
    hits: Iterable[LexicalSearchHit],
    ranks: Mapping[UUID, int],
    selected: tuple[SelectedRetrievalCandidate, ...],
) -> LexicalSearchHit | None:
    """Find both requested financing terms in the top financing disclosure's version."""
    if not (
        selected
        and _FINANCING.search(question)
        and _MATURITY.search(question)
        and _INTEREST.search(question)
        and requested_observation_date(question) is None
    ):
        return None
    anchor = selected[0]
    if not (
        anchor.chunk_id in ranks
        and _FINANCING.search(anchor.text)
        and _FINANCING_AMOUNT.search(anchor.text)
    ):
        return None

    def supports(hit: LexicalSearchHit | SelectedRetrievalCandidate) -> bool:
        if (
            hit.document_id != anchor.document_id
            or hit.document_version_id != anchor.document_version_id
        ):
            return False
        text = " ".join(hit.text.split())
        return bool(_MATURITY_TERM.search(text) and _INTEREST_TERM.search(text))

    if any(supports(hit) for hit in selected):
        return None
    return min(
        (
            hit
            for hit in hits
            if ranks.get(hit.chunk_id, _FUSED_CANDIDATE_LIMIT + 1) <= _FUSED_CANDIDATE_LIMIT
            and supports(hit)
        ),
        key=lambda hit: ranks[hit.chunk_id],
        default=None,
    )
