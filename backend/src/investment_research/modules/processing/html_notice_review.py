"""Bounded SEC notice classification. Model proposals never establish evidence eligibility."""

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .html_sections import _LEGAL, Section, SectionBlock
from .html_sections_v4 import classify_sections

PROFILE = "sec-notice-meta-v3"
MODEL = "gpt-6-luna"
MAX_BLOCKS = 96
MAX_BYTES = 48_000
NOTICE = re.compile(
    r"\b(?:forward[-\s\u2010\u2011\u2013\u2014]+looking|safe harbou?r|cautionary statements?|"
    r"private securities litigation reform act|undue reliance)\b",
    re.I,
)
CONTACT = re.compile(
    r"\b(?:investor relations|(?:investor|media|press) contacts?|media relations|"
    r"public relations|for (?:further|more) information|contact information)\b|"
    r"[\w.+-]+@[\w.-]+\.[a-z]{2,}",
    re.I,
)
# Candidate signals are intentionally broader than evidence for removal.
_CONTACT_LINE = re.compile(
    r"(?:(?:investors?|investor relations|media|press|media relations|public relations|"
    r"contact information|contacts?)(?: contacts?)?[: ]*)?"
    r"(?:(?:e-?mail[: ]+)?[\w.+-]+@[\w.-]+\.[a-z]{2,}|"
    r"(?:(?:tel|phone)[: ]+\+?|\+)\d[\d ().-]{5,24}\d)",
    re.I,
)
_CONTACT_HEADING = re.compile(
    r"(?:(?:investors?|investor relations|media|press|media relations|public relations)"
    r"(?: contacts?)?|contacts?|contact information):?",
    re.I,
)
ABOUT = re.compile(r"^(?:about\s+\w|company (?:overview|profile)\b)", re.I)
FINANCIAL = re.compile(
    r"\b(?:non[-\s]?gaap|ebitda|free cash flow|guidance|reconciliation|"
    r"changed (?:its|our|the) definition)\b",
    re.I,
)
FORECAST = re.compile(
    r"[$€£%]|\b\d[\d,.]*\s*(?:million|billion|trillion|MW|GW)\b|"
    r"\b(?:we|management|the company) (?:currently )?(?:expect|anticipate|project|"
    r"forecast|target)s?\b|\b(?:guidance|outlook) (?:for|is|of)\b",
    re.I,
)


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    case: int = Field(ge=0, le=2_000_000)
    rule: Literal["keep", "disclaimer", "about", "contact"]


class Ranking(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    choices: list[Choice] = Field(min_length=1, max_length=MAX_BLOCKS)


@dataclass(frozen=True, slots=True)
class Window:
    blocks: tuple[SectionBlock, ...] = field(repr=False)
    omitted_hits: int

    def payload(self) -> str:
        return json.dumps([_row(b) for b in self.blocks], ensure_ascii=False)


@dataclass(frozen=True, slots=True)
class NoticeMetadata:
    filing_type: str
    document_type: str
    published_block_count: int
    ticker: str | None = None
    company_aliases: tuple[str, ...] = ()

    def serialize(self, blocks: Sequence[SectionBlock]) -> str:
        return json.dumps(
            dict(
                ticker=self.ticker,
                company_aliases=self.company_aliases,
                filing_type=self.filing_type,
                document_type=self.document_type,
                published_block_count=self.published_block_count,
                blocks=[_typed_row(b) for b in blocks],
            ),
            ensure_ascii=False,
        )

    def payload(self, window: Window) -> str:
        data = self.serialize(window.blocks)
        if not 1 <= len(window.blocks) <= MAX_BLOCKS or len(data.encode()) > MAX_BYTES:
            raise ValueError("Invalid notice window")
        return data


def _row(block: SectionBlock) -> dict[str, int | str]:
    return {"case": block.ordinal, "text": block.text}


def _typed_row(block: SectionBlock) -> dict[str, int | str]:
    return dict(case=block.ordinal, type=block.kind, text=block.text)


def candidates(
    blocks: Sequence[SectionBlock], names: Sequence[str], *, metadata: NoticeMetadata | None = None
) -> Window:
    """Prioritize direct matches. Never step across a withheld source interval."""
    aliases = "|".join(re.escape(s.strip()) for s in (*names, "us", "the company") if s.strip())
    about = re.compile(r"\b(?:about\s+(?:" + aliases + r")|company (?:overview|profile))\b", re.I)
    by_id = {b.ordinal: b for b in blocks}
    if len(by_id) != len(blocks) or list(by_id) != sorted(by_id):
        raise ValueError("Invalid source order")
    seeds = [i for i, b in by_id.items() if any(p.search(b.text) for p in (NOTICE, CONTACT, about))]
    chosen: set[int] = set()
    size = len(metadata.serialize(()).encode()) if metadata else 2
    for offset in (0, 1, -1, 2, 3, 4):
        for i in seeds:
            if len(chosen) == MAX_BLOCKS:
                break
            n = i + offset
            if n in chosen or any(j not in by_id for j in range(min(i, n), max(i, n) + 1)):
                continue
            row = _typed_row(by_id[n]) if metadata else _row(by_id[n])
            length = len(json.dumps(row, ensure_ascii=False).encode()) + (2 if chosen else 0)
            if size + length <= MAX_BYTES:
                chosen.add(n)
                size += length
    return Window(tuple(by_id[i] for i in sorted(chosen)), len(set(seeds) - chosen))


def proposals(window: Window, answer: Ranking | None) -> dict[int, Section]:
    """Keep text on missing, foreign or repeated IDs."""
    if answer is None:
        return {}
    ids = {b.ordinal for b in window.blocks}
    choices = {c.case: c.rule for c in answer.choices}
    if len(choices) != len(answer.choices) or choices.keys() != ids:
        return {}
    result: dict[int, Section] = {}
    by_id = {b.ordinal: b for b in window.blocks}
    for b in window.blocks:
        label = choices[b.ordinal]
        if (
            label == "keep"
            or b.kind == "TABLE"
            or FORECAST.search(b.text)
            or FINANCIAL.search(b.text)
            or b.text.lstrip().startswith(("•", "▪"))
        ):
            continue
        # Context helps classification but is not itself a reason to suppress a block.
        if label == "contact":
            line = b.text.strip()
            if not (_CONTACT_HEADING.fullmatch(line) or _CONTACT_LINE.fullmatch(line)):
                continue
        if label == "disclaimer" and not (
            NOTICE.search(b.text) or _LEGAL.search(b.text.casefold())
        ):
            continue
        if label == "about" and not ABOUT.match(b.text):
            before = by_id.get(b.ordinal - 1)
            if (
                not before
                or result.get(before.ordinal) != "about"
                or len(before.text) > 100
                or not ABOUT.match(before.text)
            ):
                continue
        result[b.ordinal] = label
    return result


def guarded_sections(
    blocks: Sequence[SectionBlock], window: Window, answer: Ranking | None, footer: frozenset[int]
) -> dict[int, Section]:
    """Keep unreviewed content searchable. Preserve v4 rights and page markers."""
    if (
        answer
        and len(answer.choices) == len(blocks)
        and all(c.rule != "keep" for c in answer.choices)
    ):
        return {}
    sections = proposals(window, answer)
    for b in blocks:
        if b.continuation:
            sections.pop(b.ordinal, None)
            sections.pop(b.ordinal - 1, None)
    sections.update({n: "footer" for n in footer})
    return sections if len(sections) < len(blocks) else {}


def review_sections(
    blocks: Sequence[SectionBlock],
    names: Sequence[str],
    review: Callable[[Window], Ranking | None] | None,
    *,
    metadata: NoticeMetadata | None = None,
) -> dict[int, Section]:
    """One bounded optional call before staging. No inference during replay."""
    footer = frozenset(i for i, v in classify_sections(blocks).items() if v == "footer")
    window = candidates(blocks, names, metadata=metadata)
    answer = None
    if review and window.blocks:
        try:
            answer = review(window)
            if answer is not None:
                answer = Ranking.model_validate_json(answer.model_dump_json())
        except Exception:
            answer = None
    return guarded_sections(blocks, window, answer, footer)
