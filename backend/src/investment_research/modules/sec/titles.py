"""Short titles for SEC documents, from the filing data and the first lines of the text.

The rules need no model call. A title never contains the name of the company at its start, so a
list below the company can show it alone. Every other place puts the company in front of it. A
document without a clear sign gets no title and keeps the name of its form and month. Titles are
labels for reading. They never serve as evidence.
"""

import re
from collections.abc import Iterable, Sequence
from datetime import date

from investment_research.modules.documents.domain import DocumentCategory

from .categories import is_classified_by_text, sec_document_category

SEC_TITLE_RULES = "sec-titles-v1"
MAX_TITLE_CHARACTERS = 250

# Titles that name their period. Every other title needs the filing date next to the company.
# PostgreSQL and Python both read this pattern, without regard to case.
TITLE_PERIOD = (
    r"(^|[^a-z0-9])(q[1-4]|(first|second|third|fourth)[ -]quarter)"
    r"( of)?( fiscal( year)?)? (fy)?20[0-9][0-9]"
    r"| ended [a-z]+ [0-9]+, 20[0-9][0-9]$"
    r"| · (january|february|march|april|may|june|july|august|september|october|november|december)"
    r" 20[0-9][0-9]$"
)

_PERIODIC = {
    "10-Q": "Quarterly Report · quarter ended",
    "10-K": "Annual Report · fiscal year ended",
    "20-F": "Annual Report · fiscal year ended",
}
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

# Item numbers of Form 8-K.
_ITEMS = {
    "1.01": "Material Agreement",
    "1.02": "Agreement Terminated",
    "1.03": "Bankruptcy",
    "1.04": "Mine Safety",
    "1.05": "Cybersecurity Incident",
    "2.01": "Acquisition or Disposition",
    "2.02": "Results",
    "2.03": "New Financial Obligation",
    "2.04": "Accelerated Obligation",
    "2.05": "Exit Costs",
    "2.06": "Impairment",
    "3.01": "Listing Notice",
    "3.02": "Unregistered Share Sale",
    "3.03": "Shareholder Rights Change",
    "4.01": "Auditor Change",
    "4.02": "Withdrawn Financial Statements",
    "5.01": "Change in Control",
    "5.02": "Board or Management Change",
    "5.03": "Bylaws or Fiscal Year Change",
    "5.05": "Code of Ethics Change",
    "5.07": "Shareholder Vote",
    "5.08": "Director Nominations",
    "7.01": "Company Update",
    "8.01": "Other Event",
    "9.01": "Financial Statements and Exhibits",
}
_EXHIBIT_LIST = "9.01"
_MAX_ITEMS = 3
_ITEM = re.compile(r"items?\s+(\d\.\d\d)\b", re.IGNORECASE)

# The opening of an exhibit ends where its first paragraph starts.
_OPENING_BLOCKS = 15
_PARAGRAPH_CHARACTERS = 250
_SLIDE_CHARACTERS = 300

_QUARTERS = {"first": 1, "second": 2, "third": 3, "fourth": 4}
_QUARTER = (
    r"(?:(?P<word>first|second|third|fourth)[ -]quarter|q(?P<after>[1-4])|(?P<before>[1-4])q)\b"
)
# Two digits are a year only after "FY" or an apostrophe.
_YEAR = (
    r"(?P<fiscal>fy\s?|fiscal(?: year)?\s)?['\u2019]?"
    r"(?P<year>20\d\d|(?<=fy)\d\d|(?<=fy )\d\d|(?<=['\u2019])\d\d)\b"
)
_QUARTER_YEAR = re.compile(
    rf"\b{_QUARTER}(?: of)?(?: and(?: full[ -]year| full(?= fiscal))?)?\s?{_YEAR}",
    re.IGNORECASE,
)
_YEAR_QUARTER = re.compile(rf"\b{_YEAR},?\s{_QUARTER}", re.IGNORECASE)
_ANY_QUARTER = re.compile(rf"\b{_QUARTER}", re.IGNORECASE)
_QUARTER_END = re.compile(
    r"(?P<word>first|second|third|fourth)[ -]quarter,?\s(?:which\s)?ended\s"
    r"(?P<month>[a-z]+)\s\d{1,2},?\s(?P<year>20\d\d)\b",
    re.IGNORECASE,
)
_RESULTS = re.compile(r"\b(?:results|earnings)\b", re.IGNORECASE)
_BUSINESS_UPDATE = re.compile(r"\bbusiness update\b", re.IGNORECASE)
_PRELIMINARY = re.compile(r"\bpreliminary\b", re.IGNORECASE)
_MONTH_YEAR = re.compile(
    r"\b(January|February|March|April|May|June|July|August|September|October|November|December)"
    r"(?: \d{1,2},)? (20\d\d)\b"
)

_RELEASE_MARK = re.compile(
    r"(?:for\s+immediate\s+release|(?:\w+\s+)?(?:news|press)\s+(?:release|post))\W*", re.IGNORECASE
)
_CONTACT = re.compile(r"\S@\S+\.\w|\bcontacts?\b|\b\d{3}[-. )]+\d{3}[-. ]\d{4}\b", re.IGNORECASE)
_NO_HEADLINE = re.compile(
    r"exhibit\s+[\d.]+|table\s+of\s+contents|[\W\d]*|page\s+\d+|f-\d+"
    r"|(?:[a-z]+\s)?[a-z]+\.?\s\d{1,2},\s20\d\d",
    re.IGNORECASE,
)
_DATELINE = re.compile(r"\b[A-Z][a-z]+\.? \d{1,2}, 20\d\d\s*(?:\([^)]*\)\s*)?(?:--?|\u2013|—)")
_BULLET = re.compile(r"[^\w\s“\"'\u2018$€£(]")
_HANGING = re.compile(
    r"\b(?:a|an|and|at|by|due|for|from|in|its|of|on|or|the|to|with)$", re.IGNORECASE
)
_LEGAL_TITLE = re.compile(
    r"(?:[\w&.,'\u2019()-]+\s){0,9}(?:indenture|agreement|amendment|bylaws|by-laws|incorporation"
    r"|warrant|lease|plan|deed|guarantee|guaranty)",
    re.IGNORECASE,
)

_WORD = re.compile(r"[^\W_]+")
_COMPANY_SUFFIXES = frozenset(
    {
        "ag",
        "co",
        "com",
        "company",
        "corp",
        "corporation",
        "group",
        "holding",
        "holdings",
        "inc",
        "incorporated",
        "limited",
        "llc",
        "ltd",
        "nv",
        "n",
        "v",
        "plc",
        "sa",
        "se",
    }
)
_LOWER = frozenset(
    {
        "a",
        "an",
        "and",
        "as",
        "at",
        "by",
        "for",
        "from",
        "in",
        "into",
        "of",
        "on",
        "or",
        "the",
        "to",
        "with",
    }
)
_CAPITALS = frozenset(
    {
        "AI",
        "CEO",
        "CFO",
        "COO",
        "CPU",
        "EBITDA",
        "ESG",
        "EU",
        "GAAP",
        "GPU",
        "GW",
        "HPC",
        "II",
        "III",
        "IPO",
        "IV",
        "LLC",
        "MW",
        "REIT",
        "SEC",
        "UK",
        "US",
        "USA",
        "USD",
    }
)


def sec_document_title(
    document_type: str,
    *,
    report_date: date | None = None,
    texts: Sequence[str] = (),
    cell_texts: Sequence[str] = (),
    company_names: Sequence[str] = (),
) -> str | None:
    """Name one document without its company, or return None when no rule fits.

    `texts` are the blocks outside of tables, in reading order. `cell_texts` are the others. Form
    8-K often prints its item numbers in a table.
    """

    if document_type in _PERIODIC:
        if report_date is None:
            return None
        day = f"{_MONTHS[report_date.month - 1]} {report_date.day}, {report_date.year}"
        return f"{_PERIODIC[document_type]} {day}"
    if document_type == "8-K":
        return _items_title((*texts, *cell_texts))
    if not document_type.startswith("EX-"):
        return None
    opening = [" ".join(text.split()) for text in texts[:_OPENING_BLOCKS]]
    if not is_classified_by_text(document_type):
        return _legal_title(opening)
    category = sec_document_category(document_type, texts)
    title = None
    if category is DocumentCategory.INVESTOR_PRESENTATION:
        title = _presentation_title(opening)
    elif category is DocumentCategory.EARNINGS_BRIEF:
        title = _results_title(opening)
    return title or _headline(opening, company_names)


def _items_title(texts: Iterable[str]) -> str | None:
    found = dict.fromkeys(match[1] for text in texts if (match := _ITEM.match(text.lstrip())))
    numbers = [number for number in found if number in _ITEMS]
    if len(numbers) > 1:
        numbers = [number for number in numbers if number != _EXHIBIT_LIST]
    labels = [_ITEMS[number] for number in sorted(numbers)]
    if not labels:
        return None
    if len(labels) > _MAX_ITEMS:
        labels = [*labels[: _MAX_ITEMS - 1], "Other Topics"]
    return " and ".join(filter(None, (", ".join(labels[:-1]), labels[-1])))


def _quarter_number(match: re.Match[str]) -> int:
    values = match.groupdict()
    if values["word"]:
        return _QUARTERS[values["word"].lower()]
    return int(values.get("after") or values["before"])


def _quarter(text: str) -> str | None:
    """Read "Q3 2026" or "Q1 FY2027". The year must stand next to the quarter."""

    matches = [m for p in (_QUARTER_YEAR, _YEAR_QUARTER) if (m := p.search(text))]
    if not matches:
        return None
    match = min(matches, key=lambda m: m.start())
    fiscal = "FY" if match["fiscal"] else ""
    return f"Q{_quarter_number(match)} {fiscal}20{match['year'][-2:]}"


def _calendar_quarter(opening: Sequence[str], number: int) -> str | None:
    """Use the end date of the quarter only where it ends with a quarter of the calendar."""

    for text in opening:
        for match in _QUARTER_END.finditer(text):
            month = match["month"][:3].title()
            if _quarter_number(match) == number and month == _MONTHS[number * 3 - 1]:
                return f"Q{number} {match['year']}"
    return None


def _results_title(opening: Sequence[str]) -> str | None:
    for position, text in enumerate(opening):
        text = _joined(opening, position)[:_SLIDE_CHARACTERS]
        update = _BUSINESS_UPDATE.search(text)
        named = _ANY_QUARTER.search(text)
        if named is None or not (update or _RESULTS.search(text)):
            continue
        quarter = _quarter(text) or _calendar_quarter(opening, _quarter_number(named))
        if quarter is None:
            return None
        kind = "Results" if _RESULTS.search(text) else "Business Update"
        return f"{'Preliminary ' if _PRELIMINARY.search(text) else ''}{quarter} {kind}"
    return None


def _presentation_title(opening: Sequence[str]) -> str:
    cover = " ".join(opening[:2])[:_SLIDE_CHARACTERS]
    if quarter := _quarter(cover):
        return f"{quarter} Investor Presentation"
    if month := _MONTH_YEAR.search(cover):
        return f"Investor Presentation · {month[1]} {month[2]}"
    return "Investor Presentation"


def _legal_title(opening: Sequence[str]) -> str | None:
    return next((_readable(text) for text in opening if _LEGAL_TITLE.fullmatch(text)), None)


def _joined(opening: Sequence[str], position: int) -> str:
    """Add the next lines while a headline cannot end here."""

    text = opening[position]
    for following in opening[position + 1 : position + 3]:
        if _HANGING.search(text) is None or len(text) + len(following) >= MAX_TITLE_CHARACTERS:
            break
        text = f"{text} {following}"
    return text


def _headline(opening: Sequence[str], company_names: Sequence[str]) -> str | None:
    """Take the first line that can be a headline. Doubt about it means no title."""

    end = next(
        (
            i
            for i, text in enumerate(opening)
            if len(text) > _PARAGRAPH_CHARACTERS or _DATELINE.search(text)
        ),
        len(opening),
    )
    head = opening[:end]
    start = 1 + max(
        (i for i, t in enumerate(head) if _RELEASE_MARK.fullmatch(t) or _CONTACT.search(t)),
        default=-1,
    )
    for position in range(start, end):
        text = head[position]
        if _NO_HEADLINE.fullmatch(text) or _without_company(text, company_names) == "":
            continue
        text = _joined(head, position)
        if _BULLET.match(text) or text[-1] in ".,:;" or _HANGING.search(text) or " " not in text:
            return None
        title = _readable(_without_company(text, company_names))
        title = re.sub(r"^index to ", "", title, flags=re.IGNORECASE)
        return title[0].upper() + title[1:]
    return None


def _without_company(text: str, company_names: Sequence[str]) -> str:
    """Remove the company from the start of a line. Return "" when nothing else stands there."""

    words = list(_WORD.finditer(text))
    first = 1 if words and words[0][0].lower() == "the" else 0
    length = 0
    for name in company_names:
        core = [word.lower() for word in _WORD.findall(name)]
        core = core[1:] if core[:1] == ["the"] else core
        while len(core) > 1 and core[-1] in _COMPANY_SUFFIXES:
            core.pop()
        if core and [m[0].lower() for m in words[first : first + len(core)]] == core:
            length = max(length, first + len(core))
    if length == 0:
        return text
    while length < len(words) and words[length][0].lower() in _COMPANY_SUFFIXES:
        length += 1
    if length == len(words):
        return ""
    # "Cedar's plan" and "Cedar and Birch agree" need the name.
    between = text[words[length - 1].end() : words[length].start()]
    if re.fullmatch(r"[.,®™)]*\s+", between) is None or words[length][0].lower() == "and":
        return text
    return text[words[length].start() :]


def _readable(text: str) -> str:
    """Write a line of capitals in title case and leave every other line as it is."""

    if any(character.islower() for character in text):
        return text
    words = []
    for position, word in enumerate(text.split(" ")):
        plain = word.strip(".,;:()'\"“”\u2018\u2019")
        if plain in _CAPITALS or "." in plain or any(c.isdigit() for c in plain):
            words.append(word)
        elif position and word.lower() in _LOWER:
            words.append(word.lower())
        else:
            words.append(
                re.sub(
                    r"[^\W\d_]+(?:['\u2019][^\W\d_]+)?", lambda m: m[0].capitalize(), word.lower()
                )
            )
    return " ".join(words)
