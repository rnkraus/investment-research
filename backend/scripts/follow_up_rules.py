"""Experimental, provider-free follow-up rules for the offline comparison only."""

import re
from dataclasses import replace

from investment_research.modules.research.follow_up import (
    FOLLOW_UP_QUESTION_LIMIT,
    ClarificationReason,
    FollowUpDecision,
    FollowUpInput,
    FollowUpResolution,
    ResearchScope,
    resolve_follow_up,
)

# Synthetic directory, independent of the labels. Never infer a company from capitalization.
_ISSUERS = frozenset({"Halden", "Corvane", "Brightwater", "Osric"})
_YEAR = r"(?:FY|fiscal year )?20[0-9]{2}"
_REFERENCE = re.compile(
    r"(?:what was it|how much was it|what about the same metric|and the same metric|"
    r"the same question|what was the same metric|what about it|and it) "
    rf"(?:in|for) (?P<period>(?:Q[1-4](?: {_YEAR})?|{_YEAR}))[?]?",
    re.I | re.ASCII,
)
_HALF = re.compile(r"(?:and |what about |and in )?(H[12])(?: (20[0-9]{2}))?[?]?", re.I)
_OLD_HALF = re.compile(r"\bH[12](?: 20[0-9]{2})?\b", re.I)
_OTHER_PERIOD = re.compile(r"\b(?:Q[1-4]|H[12]|(?:FY)?20[0-9]{2})\b", re.I)
_MULTIPLE = re.compile(r"\b(?:and|or|versus|vs|compare|between)\b|[,;/&\n]|\?.+", re.I)
_SWITCH = re.compile(r"(?:What about|How about|And) ([A-Z][a-z]+)\??")
_SUBJECT = re.compile(r"(?:What|How) (?:does|did|will) ([A-Z][a-z]+) ")


def _half_year(previous: str, match: re.Match[str]) -> str | None:
    old = _OLD_HALF.search(previous)
    if old is None or _OTHER_PERIOD.search(previous[: old.start()] + previous[old.end() :]):
        return None
    # A bare H2 retains the year. An explicit year replaces the entire previous half.
    replacement = match[1] + (" " + match[2] if match[2] else old[0][2:])
    return previous[: old.start()] + replacement + previous[old.end() :]


def _switch(previous: str, new_name: str, scope: ResearchScope) -> str | None:
    old = _SUBJECT.match(previous)
    if not old or new_name not in _ISSUERS or old[1] not in _ISSUERS:
        return None
    if (
        scope.company_id
        or scope.document_ids
        or scope.focus_document_ids
        or scope.source_attribution
    ):
        return None
    mentions = [word for word in re.findall(r"[A-Za-z]+", previous) if word in _ISSUERS]
    if mentions != [old[1]] or old[1] == new_name:
        return None
    return previous[: old.start(1)] + new_name + previous[old.end(1) :]


def extended_question(request: FollowUpInput, baseline: FollowUpResolution) -> str | None:
    """Offer a substitution only after D1.2 has established an eligible, unchanged scope."""
    if (
        baseline.clarification
        not in {ClarificationReason.AMBIGUOUS_REFERENCE, ClarificationReason.AMBIGUOUS_PERIOD}
        or baseline.scope is None
        or request.reset_context
        or not request.prior_turns
    ):
        return None
    prior = request.prior_turns[-1]
    previous = prior.search_question or prior.question
    if not previous or len(previous) > FOLLOW_UP_QUESTION_LIMIT or _MULTIPLE.search(previous):
        return None
    if resolve_follow_up(FollowUpInput(previous)).decision is not FollowUpDecision.STANDALONE:
        return None
    question = request.question.strip()
    if reference := _REFERENCE.fullmatch(question):
        candidate = resolve_follow_up(replace(request, question=f"And in {reference['period']}?"))
        if candidate.decision is FollowUpDecision.RESOLVED and candidate.scope == baseline.scope:
            return candidate.search_question
        return None
    if half := _HALF.fullmatch(question):
        text = _half_year(previous, half)
    elif switch := _SWITCH.fullmatch(question):
        text = _switch(previous, switch[1], baseline.scope)
    else:
        return None
    return text if text and len(text) <= FOLLOW_UP_QUESTION_LIMIT else None
