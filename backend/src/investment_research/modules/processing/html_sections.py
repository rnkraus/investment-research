"""Conservative SEC section classification over immutable, published text only."""

import re
from collections.abc import Sequence
from typing import Literal, NamedTuple

TAIL_BLOCKS = 64
type Section = Literal["about", "disclaimer", "contact", "footer"]


class SectionBlock(NamedTuple):
    ordinal: int
    text: str
    kind: str
    continuation: bool


_NOTICE = re.compile(
    r"(?:(?:cautionary|special) (?:note|statement) (?:about|regarding|concerning) )?"
    r"forward[- \u2010\u2011\u2013]looking (?:statements?|information)|safe harbor(?: statement)?"
)
_LEGAL = re.compile(
    r"within the meaning of|safe harbor|securities litigation reform act|"
    r"risks and uncertainties|actual results (?:may|could|might) differ|"
    r"(?:no|any) (?:duty|obligation) to (?:publicly )?update|undue reliance"
)
_CONTACT = re.compile(
    r"(?:investors?|investor relations|media|press|contacts?|ir|public relations)"
    r"(?: contacts?)?"
)
_EMAIL = re.compile(r"(?:[\w .'-]{1,60} )?[\w.+-]+@[\w.-]+\.[a-z]{2,}")
_OUTLOOK = re.compile(
    r"\b(?:we|the company|management) (?:currently )?"
    r"(?:expect|anticipate|project|forecast|target)s?\b"
    r"|\b(?:expects|anticipates|forecasts|projects|targets) (?:to |a |an |[0-9$])"
    r"|\b(?:guidance|outlook) (?:for|is|of)\b"
)


def standard_sections(blocks: Sequence[SectionBlock]) -> dict[int, Section]:
    """Require local evidence for each exclusion. Never skip to the next heading."""
    tail = blocks[-TAIL_BLOCKS:]
    result: dict[int, Section] = {}
    notice = False
    for i, block in enumerate(tail):
        n = block.ordinal
        text = block.text.casefold()
        label = text.rstrip(" :.")
        prev = tail[i - 1] if i and tail[i - 1].ordinal == n - 1 else None
        if not prev or prev.kind == "TABLE":
            notice = False
        if block.kind == "TABLE":
            continue
        if block.continuation:
            if n - 1 in result:
                result[n] = result[n - 1]
            continue
        if notice and re.fullmatch(r"[0-9]{1,3}", text):
            continue
        if (
            notice
            and prev
            and result.get(n - 1) == "disclaimer"
            and _LEGAL.search(text)
            and not _OUTLOOK.search(text)
        ):
            result[n] = "disclaimer"
            continue
        # A page number can interrupt a legal sentence in an EDGAR exhibit.
        if (
            notice
            and prev
            and prev.text.isdecimal()
            and i >= 2
            and result.get(n - 2) == "disclaimer"
            and (
                _LEGAL.search(text)
                or (
                    not tail[i - 2].text.endswith((".", "!", "?"))
                    and block.text[0].islower()
                    and re.search(r"\([0-9]+\)", text)
                )
            )
            and not _OUTLOOK.search(text)
        ):
            result[n - 1] = result[n] = "disclaimer"
            continue
        notice = False
        if _NOTICE.fullmatch(label):
            notice = True
            continue
        before = (
            prev.text.casefold().rstrip(" :.")
            if prev and prev.kind != "TABLE" and not prev.continuation
            else ""
        )
        if (
            _LEGAL.search(text)
            and not _OUTLOOK.search(text)
            and (
                _NOTICE.fullmatch(before)
                or (
                    text.startswith(("this press release", "this news release", "this release"))
                    and "forward-looking statements" in text
                )
            )
        ):
            if _NOTICE.fullmatch(before):
                result[n - 1] = "disclaimer"
            result[n] = "disclaimer"
            notice = True
        elif (
            before.startswith("about ")
            and 6 < len(before) <= 100
            and before[6:] not in {"the transaction", "this report", "the offering", "the merger"}
            and block.kind == "PARAGRAPH"
            and not _OUTLOOK.search(text)
            and text.startswith((before[6:] + " ", before[6:] + ",", "the company ", "we are "))
        ):
            result[n - 1] = result[n] = "about"
        elif _CONTACT.fullmatch(before) and _EMAIL.fullmatch(text):
            result[n - 1] = result[n] = "contact"
        prefix, _, address = text.partition(":")
        if _CONTACT.fullmatch(prefix) and _EMAIL.fullmatch(address.strip()):
            result[n] = "contact"
    return result


# v3 examines complete paragraphs before deciding whether their fragments may
# be hidden. Keep v2's bounded classifier above unchanged for historical runs.
_PROJECTION = re.compile(
    r"\b(?:expected|expecting|anticipate[ds]?|projected|forecasted|targeted|"
    r"guidance|outlook|will|plans? to|aims? to|on track)\b|[$€£%]|"
    r"\d[\d,.]*\s*(?:million|billion|trillion)\b"
)
_INLINE_NOTICE = re.compile(
    r"^(?:this (?:annual report|quarterly report|report|press release|news release|"
    r"release|document|communication|presentation)|certain statements|"
    r"statements (?:made )?in this |forward[- ]looking statements?\b)"
    r".{0,350}forward[- \u2010\u2011\u2013]looking (?:statements?|information)\b"
)
_DESCRIPTION = re.compile(
    r"\b(?:is|are|provides|offers|develops|owns|operates|designs|manufactures|"
    r"delivers|builds|creates|serves|specializes|focuses|has been)\b"
)
# Legal glossaries often list these words in quotes. Do not mask phrases,
# numbers or actual statements of management expectations.
_GLOSSARY = re.compile(r'["“](?:outlook|will|guidance|anticipate|expected)["”]')
SECTION_KEY = "section_v3"
V4_KEY = "section_v4"
V5_KEY = "section_v5"
REVIEW_KEY = "section_v6"
REVIEW_KEYS = (V5_KEY, REVIEW_KEY)


def excludes_section(key: str | None, label: object) -> bool:
    """Retain About in the experimental reader and search until P3.6."""
    return bool(label) and not (key in REVIEW_KEYS and label == "about")


def section_key(entry: dict[str, object]) -> str | None:
    keys = entry.keys() & {SECTION_KEY, V4_KEY, *REVIEW_KEYS}
    if len(keys) > 1:
        raise ValueError("mixed SEC section layouts")
    return next(iter(keys), None)


def document_sections(blocks: Sequence[SectionBlock]) -> dict[int, Section]:
    """Classify adjacent, corroborated SEC prose without crossing tables or gaps."""
    result: dict[int, Section] = {}
    previous = ""
    last = -2
    i = 0
    while i < len(blocks):
        block = blocks[i]
        n = block.ordinal
        j = i + 1
        while (
            j < len(blocks)
            and blocks[j].continuation
            and blocks[j].ordinal == blocks[j - 1].ordinal + 1
            and blocks[j].kind == block.kind
        ):
            j += 1
        text = " ".join(b.text for b in blocks[i:j]).casefold()
        i = j
        if n != last + 1:
            previous = ""
        last = blocks[j - 1].ordinal
        if (
            block.kind == "TABLE"
            or block.continuation
            or _OUTLOOK.search(text)
            or _PROJECTION.search(_GLOSSARY.sub("", text))
        ):
            previous = ""
            continue
        label = text.rstrip(" :.")
        category: Section | None = None
        prefix, _, address = text.partition(":")
        if _CONTACT.fullmatch(prefix) and _EMAIL.fullmatch(address.strip()):
            category = "contact"
        elif _CONTACT.fullmatch(previous) and _EMAIL.fullmatch(text):
            result[n - 1] = category = "contact"
        elif (
            block.kind == "PARAGRAPH"
            and previous.startswith("about ")
            and 6 < len(previous) <= 100
            and not previous.startswith(("about the ", "about this ", "about our "))
            and text.startswith((previous[6:] + " ", previous[6:] + ",", "the company ", "we are "))
            and _DESCRIPTION.search(text[:180])
        ):
            result[n - 1] = category = "about"
        elif _LEGAL.search(text):
            if _NOTICE.fullmatch(previous):
                result[n - 1] = category = "disclaimer"
            elif _INLINE_NOTICE.search(text) or (
                result.get(n - 1) == "disclaimer" and "forward-looking" in text
            ):
                category = "disclaimer"
            elif previous.isdecimal() and len(previous) <= 3 and result.get(n - 2) == "disclaimer":
                result[n - 1] = category = "disclaimer"
        if category:
            for ordinal in range(n, last + 1):
                result[ordinal] = category
        previous = label if n == last and len(label) <= 100 else ""
    return result
