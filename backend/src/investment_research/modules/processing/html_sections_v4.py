"""SEC layout v4. Classify complete paragraphs without changing the source text."""

import re
from collections.abc import Sequence

from .html_sections import (
    _CONTACT,
    _DESCRIPTION,
    _EMAIL,
    _INLINE_NOTICE,
    _LEGAL,
    _NOTICE,
    _OUTLOOK,
    _PROJECTION,
    Section,
    SectionBlock,
)

# Only mask individual glossary terms and conventional legal phrases while
# testing a corroborated notice. Never mask a forecast in the rest of the block.
_GLOSSARY = re.compile(
    r"""["“\u2018'](?:outlook|will|guidance|anticipate|expect|expected|predict)[,.;:]?["”\u2019']"""
)
_LEGAL_PHRASES = re.compile(r"\banticipated (?:future events|use of (?:the )?(?:net )?proceeds)\b")
_FORECAST = re.compile(
    r"\b(?:expects?|predicts?|targeting|intends? to|believes? (?:that )?(?:it|we)|"
    r"forecasts? (?:a|an|higher|lower|growth|revenue))\b"
)
_HEADING = re.compile(
    r"(?:(?:cautionary|special) (?:notes?|statements?|language) "
    r"(?:on|about|regarding|concerning|with respect to) )?"
    r"forward[- \u2010\u2011\u2013]looking (?:statements?|information)"
    r"|safe harbou?r(?: statements?)?|cautionary statements?"
)
_CONTACT_LABEL = re.compile(
    r"(?:investor relations|media relations|investors?|media|press|ir|public relations)"
    r"(?: (?:contacts?|inquiries|enquiries))?"
)
_RIGHTS = re.compile(
    r"(?:copyright ?(?:©|\(c\))?|©) ?(?:19|20)[0-9]{2} [\w &.,'-]{1,90}all rights reserved\.?"
)
_PAGE = re.compile(r"(?:page )?[0-9]{1,3}(?: of [0-9]{1,3})?")
_INLINE_ABOUT = re.compile(
    r"^about (?P<name>[\w&.,'\u2019()-][\w&.,'\u2019() -]{0,92}?)"
    r"(?: *[:\u2013\u2014] *| )(?P=name)(?:,| )"
)


def _about(label: str) -> bool:
    return label.startswith("about ") and not label.startswith(
        ("about the ", "about this ", "about our ")
    )


def _notice(label: str) -> bool:
    return bool(_NOTICE.fullmatch(label) or _HEADING.fullmatch(label))


def _contact(label: str) -> bool:
    return bool(_CONTACT.fullmatch(label) or _CONTACT_LABEL.fullmatch(label))


def _protected(text: str, legal: bool) -> bool:
    if legal:
        text = _LEGAL_PHRASES.sub("", _GLOSSARY.sub("", text))
    return bool(_OUTLOOK.search(text) or _PROJECTION.search(text) or _FORECAST.search(text))


def classify_sections(blocks: Sequence[SectionBlock]) -> dict[int, Section]:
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
        before = previous if n == last + 1 else ""
        previous = ""
        last = blocks[j - 1].ordinal
        if block.kind == "TABLE" or block.continuation:
            continue
        label = text.rstrip(" :.")
        category: Section | None = None
        prefix, _, address = text.partition(":")
        page_break = bool(_PAGE.fullmatch(before) and result.get(n - 2) == "disclaimer")
        legal = bool(_LEGAL.search(text)) and (
            _notice(before)
            or bool(_INLINE_NOTICE.search(text))
            or page_break
            or (result.get(n - 1) == "disclaimer" and "forward-looking" in text)
            or any(
                _notice(text[: m.start()].strip())
                for m in re.finditer(r"[:.\u2013\u2014]", text[:110])
            )
        )
        if _protected(text, legal):
            continue
        if legal:
            if _notice(before) or page_break:
                result[n - 1] = "disclaimer"
            category = "disclaimer"
        elif _contact(prefix) and _EMAIL.fullmatch(address.strip()):
            category = "contact"
        elif _contact(before) and _EMAIL.fullmatch(text):
            result[n - 1] = category = "contact"
        elif _RIGHTS.fullmatch(text) or (
            _PAGE.fullmatch(text)
            and result.get(n - 1) in ("contact", "footer")
            and (i == len(blocks) or text.startswith("page ") or " of " in text)
        ):
            category = "footer"
        elif block.kind == "PARAGRAPH":
            if (
                _about(before)
                and len(before) > 6
                and text.startswith((before[6:] + " ", before[6:] + ",", "the company ", "we are "))
                and _DESCRIPTION.search(text[:180])
            ):
                result[n - 1] = category = "about"
            elif (
                _about(label)
                and (match := _INLINE_ABOUT.match(text))
                and _DESCRIPTION.match(text[match.end() :].lstrip())
            ):
                category = "about"
        if category:
            for ordinal in range(n, last + 1):
                result[ordinal] = category
        previous = label if n == last and len(label) <= 100 else ""
    return result
