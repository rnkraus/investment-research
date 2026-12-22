"""Conservative SEC footer classification over immutable, published text only."""

import re
from collections.abc import Sequence
from typing import Literal, NamedTuple

TAIL_BLOCKS = 64
type Section = Literal["about", "disclaimer", "contact"]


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
