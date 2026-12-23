"""Verify grouping hints without changing the canonical blocks."""

import pytest

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.processing.preview_layout import (
    build_preview_layout,
    preview_config,
)
from tests.unit.test_chunk_layout import PDF, TEXT, item


def layout(*texts: str, transcript: bool = False, pages: tuple[int, ...] = ()) -> list[str]:
    blocks = tuple(item(i, pages[i] if pages else None, text).block for i, text in enumerate(texts))
    chunks = build_preview_layout(
        blocks,
        locator=PDF if pages else TEXT,
        document_type="transcript" if transcript else "earnings_brief",
    )
    pairs = [(m.block_id, c.text[m.start : m.end]) for c in chunks for m in c.members]
    assert pairs == [(b.id, b.text) for b in blocks]
    return [c.text for c in chunks]


def test_short_report_headings_start_a_section_without_breaking_sentences() -> None:
    assert layout(
        "Results", "Item 1A. Risk Factors", "Outlook improved.", "Guidance", "Up 3%."
    ) == ["Results", "Item 1A. Risk Factors\nOutlook improved.", "Guidance\nUp 3%."]


def test_separate_slide_pages_and_keep_numeric_rows_with_declared_scale() -> None:
    assert layout(
        "Slide 1",
        "(in millions)",
        "Revenue  12  10",
        "Costs  5  4",
        "Notes",
        "Slide 3",
        pages=(1, 2, 2, 2, 2, 3),
    ) == ["Slide 1", "(in millions)\nRevenue  12  10\nCosts  5  4", "Notes", "Slide 3"]


def test_explicit_qa_is_transcript_only_and_stops_before_next_question() -> None:
    parts = ("Opening", "Q: Capacity?", "A: 10 MW.", "Question: When?", "Answer: June.")
    assert layout(*parts, transcript=True) == [
        "Opening",
        "Q: Capacity?\nA: 10 MW.",
        "Question: When?\nAnswer: June.",
    ]
    assert layout(*parts) == ["\n".join(parts)]
    assert preview_config("transcript") != preview_config("earnings_brief")


def test_confirmed_analyst_and_first_reply_pack_together() -> None:
    parts = (
        "Operator: I will turn the call over to María Díaz.",
        "María Díaz: Thank you.",
        "Operator: Our next question comes from Riley Stone.",
        "Riley Stone: When?",
        "María Díaz: June.",
    )
    assert layout(*parts, transcript=True) == [*parts[:3], "\n".join(parts[3:])]


def test_mixed_turns_stay_intact_and_page_and_size_limits_override_pairing() -> None:
    mixed = "Q: When?\nA: June."
    assert layout("Intro", mixed, "Other", transcript=True) == ["Intro", mixed, "Other"]
    assert layout("Q: When?", "A: June.", transcript=True, pages=(1, 2)) == ["Q: When?", "A: June."]
    long = "A: " + "x" * 1997
    assert layout("Q: Why?", long, transcript=True) == ["Q: Why?", long]


def test_preview_rejects_missing_blocks_and_html() -> None:
    with pytest.raises(ValueError):
        build_preview_layout((item(1).block,), locator=TEXT, document_type="transcript")
    with pytest.raises(ValueError):
        build_preview_layout(
            (), locator=SourceLocatorKind.HTML_BLOCK, document_type="earnings_brief"
        )
