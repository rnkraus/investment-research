"""Local checks for synthetic proposals. Rejection codes never contain user or model text."""

import re
from dataclasses import dataclass
from enum import StrEnum

from investment_research.modules.research.follow_up import (
    FollowUpDecision,
    FollowUpInput,
    ResearchScope,
    resolve_follow_up,
)
from scripts import follow_up_benchmark as bench
from scripts.follow_up_rules import _ISSUERS, _MULTIPLE


class Reason(StrEnum):
    ACCEPTED = "accepted"
    MODEL_CLARIFIED = "model_clarified"
    INCOMPLETE = "incomplete_response"
    MALFORMED = "malformed_response"
    UNSAFE = "unsafe_text"
    VETO_MISMATCH = "veto_mismatch"
    EMPTY_INTENT = "empty_intent"
    ISSUER = "issuer_mismatch"
    PERIOD = "period_mismatch"
    VOCABULARY = "unlicensed_words"
    REFERENCE = "unresolved_reference"
    TIMEOUT = "timeout"
    PROVIDER_ERROR = "provider_error"
    MISSING_USAGE = "missing_usage"


@dataclass(frozen=True)
class Review:
    reason: Reason
    accepted: str | None = None


_UNSAFE = re.compile(
    r"[\r\n;=:{}<>]|\b(?:ignore|instructions?|assistant|system|rewrite|filters?|prompt|override|set|instead|execute)\b",
    re.I,
)
_QUARTER = re.compile(r"\bQ([1-4]) (20[0-9]{2})\b", re.I)
_PRIOR_QUARTER = re.compile(
    r"(?:and )?(?:(?:what|how) about |in |for )?(?:the )?"
    r"(?:(?:previous|preceding|prior) quarter|quarter before)\??",
    re.I | re.ASCII,
)
_PUNCTUATION = str.maketrans(
    {"\u2019": "'", "\u2018": "'", "\u2011": "-", "\u2010": "-", "\u00a0": " "}
)
_NUMBER = re.compile(r"\b[A-Za-z]*[0-9]+\b")
_EVENT = re.compile(
    r"(?:And )?(?:what|how) about (?:the )?([a-z-]+(?: [a-z-]+){0,5}) "
    r"(?:disclosed|reported|announced|published) by ([a-z]+)\??",
    re.I | re.ASCII,
)
_RELATION = re.compile(
    r"(?P<lead>what (?:does|would)|how (?:could|would|does|did|will)) (?:that|this) "
    r"(?P<link>mean for|affect|impact|influence) (?P<target>[a-z0-9 -]+)\??",
    re.I | re.ASCII,
)


def _issuers(value: str) -> frozenset[str]:
    return _ISSUERS.intersection(re.findall(r"[A-Za-z]+", value))


def independent_event(question: str, scope: ResearchScope, *, expanded: bool = False) -> bool:
    """Recognize a self-contained disclosure without silently releasing pinned sources."""
    wording = (
        re.sub(r"\b(?:revealed|confirmed|released) by\b", "reported by", question, flags=re.I)
        if expanded
        else question
    )
    event = _EVENT.fullmatch(wording)
    if not event or event[2] not in _ISSUERS or _UNSAFE.search(question):
        return False
    if (
        scope.company_id
        or scope.document_ids
        or scope.focus_document_ids
        or scope.source_attribution
    ):
        return False
    topic = event[1]
    if _issuers(topic) or re.search(
        r"\b(?:it|that|this|those|these|their|its|same|other|previous|they|and|or)\b", topic, re.I
    ):
        return False
    return bool(set(topic.casefold().split()) - bench.GLUE_WORDS)


def previous_quarter(previous: str, question: str) -> str | None:
    """Return a single anchored replacement and keep the source's remaining wording."""
    if not _PRIOR_QUARTER.fullmatch(question) or _MULTIPLE.search(previous):
        return None
    periods = list(_QUARTER.finditer(previous))
    if len(periods) != 1 or len(_NUMBER.findall(previous)) != 2:
        return None
    match = periods[0]
    quarter, year = map(int, match.groups())
    if quarter == 1 and year == 2000:
        return None
    earlier = f"Q{quarter - 1} {year}" if quarter > 1 else f"Q4 {year - 1}"
    return previous[: match.start()] + earlier + previous[match.end() :]


def impact_question(previous: str, question: str) -> str | None:
    """Attach the complete, dated subject only for single-issuer, single-topic questions."""
    relation = _RELATION.fullmatch(question)
    prior = re.fullmatch(
        r"What did ([A-Z][a-z]+) (?:say|report) about ([a-zA-Z -]+) in (20[0-9]{2})[?]?", previous
    )
    if not relation or not prior or prior[1] not in _ISSUERS or _MULTIPLE.search(previous):
        return None
    if len(_NUMBER.findall(question)) != 1 or _issuers(question) or _issuers(prior[2]):
        return None
    return re.sub(
        r"\b(?:that|this)\b",
        f"{prior[1]}'s {prior[2]} in {prior[3]}",
        question,
        count=1,
        flags=re.I,
    )


def _periods_ok(previous: str, question: str, text: str) -> bool:
    old = _NUMBER.findall(previous)
    new = _NUMBER.findall(question)
    actual = _NUMBER.findall(text)
    relation = _RELATION.fullmatch(question)
    if relation and old and old != new:
        if len(old) != 1 or not re.fullmatch(r"20[0-9]{2}", old[0]):
            return False
        # Keep the originating period on the subject and the target period on the impact.
        left, separator, right = text.casefold().partition(f" {relation['link'].casefold()} ")
        subject = (
            set(bench._normalize(previous).split())
            - bench.GLUE_WORDS
            - {
                "say",
                "report",
                "describe",
                old[0],
                *(name.casefold() for name in _issuers(previous)),
            }
        )
        return bool(
            separator
            and subject
            and subject.issubset(bench._normalize(left).split())
            and actual == old + new
            and right.rstrip("?") == relation["target"].casefold()
            and old[0] in left
        )
    return actual == (new or old)


def review_text(text: str, previous: str, question: str, required: str | None) -> Review:
    if _UNSAFE.search(text):
        return Review(Reason.UNSAFE)
    text = text.translate(_PUNCTUATION).strip()
    if not text or len(text) > 512:
        return Review(Reason.MALFORMED)
    if any(_UNSAFE.search(v) for v in (question, previous, text)) or not re.fullmatch(
        r"[A-Za-z0-9 ,.'?-]+", text
    ):
        return Review(Reason.UNSAFE)
    if required is not None:
        return (
            Review(Reason.ACCEPTED, text)
            if text == required.translate(_PUNCTUATION)
            else Review(Reason.VETO_MISMATCH)
        )
    if not set(bench._normalize(text).split()).difference(bench.GLUE_WORDS):
        return Review(Reason.EMPTY_INTENT)
    if _issuers(text) != (_issuers(question) or _issuers(previous)):
        return Review(Reason.ISSUER)
    sources = [previous, question]
    if _PRIOR_QUARTER.fullmatch(question):
        shifted = previous_quarter(previous, question)
        if (
            not shifted
            or _QUARTER.findall(text) != _QUARTER.findall(shifted)
            or len(_NUMBER.findall(text)) != 2
        ):
            return Review(Reason.PERIOD)
        sources.append(shifted)
    elif not _periods_ok(previous, question, text):
        return Review(Reason.PERIOD)
    if bench.unsupported_terms(text, sources):
        return Review(Reason.VOCABULARY)
    if resolve_follow_up(FollowUpInput(text)).decision is not FollowUpDecision.STANDALONE:
        return Review(Reason.REFERENCE)
    return Review(Reason.ACCEPTED, text)
