"""Archive categories for SEC documents, from the document type and the heading text.

The rules need no model call. An exhibit without a clear sign stays a regulatory filing, and the
owner can change every category in the document details.
"""

import re
from collections.abc import Sequence

from investment_research.modules.documents.domain import DocumentCategory

_FORM_CATEGORIES = {
    "10-K": DocumentCategory.ANNUAL_REPORT,
    "20-F": DocumentCategory.ANNUAL_REPORT,
    "10-Q": DocumentCategory.QUARTERLY_REPORT,
}
# An exhibit names its title after contact lines and an exhibit number.
_HEADING_BLOCKS = 12
_HEADING_CHARACTERS = 200

_PERIOD = (
    r"\b(?:(?:first|second|third|fourth)[ -]quarter|q[1-4]|full[ -]year|half[ -]year|fiscal)\b"
)
_RESULTS = r"\b(?:results|earnings|business update)\b"
_EARNINGS_TITLE = re.compile(
    rf"\b(?:reports?|announces?|provides?)\b"
    rf"(?:.{{0,60}}?{_PERIOD}.{{0,40}}?{_RESULTS}|.{{0,40}}?{_RESULTS}.{{0,30}}?{_PERIOD})",
    re.IGNORECASE,
)
# The announcement of a date or a call is not the release itself.
_SCHEDULE = re.compile(r"\b(?:dates?|schedules?|timing|conference call|webcast)\b", re.IGNORECASE)
_SCHEDULE_AFTER = re.compile(
    r"\s+(?:release\s+)?(?:dates?|conference call|webcast|call)\b", re.IGNORECASE
)
_FUTURE = re.compile(r"\bto\s+$", re.IGNORECASE)
_EARNINGS_LEAD = re.compile(
    r"\b(?:reported|announced)\s+(?:its\s+)?(?:unaudited\s+)?(?:financial\s+)?results\s+for\b",
    re.IGNORECASE,
)
# Releases also use "this presentation" for the way they show non-GAAP figures.
_PRESENTATION = re.compile(
    r"(\bbelieves?\s+(?:that\s+)?)?\bthis\s+(?:investor\s+|corporate\s+)?presentation\b"
    r"(?!\s+(?:of|provides|allows|enhances|assists|facilitates|is\s+(?:useful|helpful|meaningful))\b)",
    re.IGNORECASE,
)
_PRESS_RELEASE = re.compile(
    r"\bpress\s+release\b|\btoday\s+(?:announced|reported)\b"
    r"|\((?:globe\s+newswire|business\s+wire|pr\s?newswire)\)",
    re.IGNORECASE,
)


def is_classified_by_text(document_type: str) -> bool:
    """Only EX-99 exhibits hold different kinds of documents under one SEC type."""

    return re.fullmatch(r"EX-99(?:\.\d+)*", document_type) is not None


def sec_document_category(document_type: str, texts: Sequence[str] = ()) -> DocumentCategory:
    """Read one category from the SEC type and the text blocks outside of tables."""

    if not is_classified_by_text(document_type):
        return _FORM_CATEGORIES.get(document_type, DocumentCategory.REGULATORY_FILING)
    headings = [" ".join(text.split())[:_HEADING_CHARACTERS] for text in texts[:_HEADING_BLOCKS]]
    if any(map(_is_earnings_title, headings)):
        return DocumentCategory.EARNINGS_BRIEF
    if any(match[1] is None for text in texts for match in _PRESENTATION.finditer(text)):
        return DocumentCategory.INVESTOR_PRESENTATION
    if any(map(_EARNINGS_LEAD.search, texts[:_HEADING_BLOCKS])):
        return DocumentCategory.EARNINGS_BRIEF
    if any(map(_PRESS_RELEASE.search, texts)):
        return DocumentCategory.PRESS_RELEASE
    return DocumentCategory.REGULATORY_FILING


def _is_earnings_title(heading: str) -> bool:
    match = _EARNINGS_TITLE.search(heading)
    return (
        match is not None
        and _SCHEDULE.search(match[0]) is None
        and _SCHEDULE_AFTER.match(heading, match.end()) is None
        and _FUTURE.search(heading, 0, match.start()) is None
    )
