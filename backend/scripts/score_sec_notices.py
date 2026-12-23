"""Offline-only layout replay. No provider, original, database or document text output."""

import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.processing.domain import StructureBlock, StructureBlockType
from investment_research.modules.processing.html_chunking import build_html_chunks
from investment_research.modules.processing.html_notice_review import (
    Ranking,
    Window,
    guarded_sections,
)
from investment_research.modules.processing.html_publication import (
    HtmlProcessingInput,
    PublishedHtmlBlock,
)
from investment_research.modules.processing.html_sections import (
    REVIEW_KEY,
    SectionBlock,
    excludes_section,
)

DIRECTORY = Path(__file__).resolve().parents[2] / "local-docs" / "sec-9-2-review"


def score(record: dict[str, Any]) -> Counter[str]:
    counts: Counter[str] = Counter(documents=1)
    if not record["layout"]:
        if not record["review"] or record["rows"] or "answer" in record:
            raise ValueError("Invalid review-only result")
        counts["review"] = 1
        return counts
    segments: list[list[PublishedHtmlBlock]] = []
    scope = UUID(int=1)
    now = datetime.now(UTC)
    old: dict[int, str] = {}
    texts = {r["case"]: r["text"] for r in record["rows"]}
    if len(texts) != len(record["rows"]):
        raise ValueError("Repeated block")
    blocks: list[SectionBlock] = []
    words: dict[int, int] = {}
    # The packer only reads text lengths. Reconstruct non-window blocks without content.
    for n, width, units, kind, cell, cont, label in record["layout"]:
        if (
            not 1 <= units <= width <= 4000
            or not 0 <= n <= 2000000
            or (blocks and n <= blocks[-1].ordinal)
        ):
            raise ValueError("Invalid layout")
        if not blocks or n != blocks[-1].ordinal + 1:
            segments.append([])
        text = texts.get(n, "x" * width)
        if len(text) != width or (n in texts and len(text.split()) != units):
            raise ValueError("Invalid window")
        blocks.append(SectionBlock(n, text, kind, bool(cont)))
        words[n] = units
        if label:
            old[n] = label
        block = StructureBlock(
            id=UUID(int=n + 2),
            workspace_id=scope,
            processing_run_id=scope,
            document_version_id=scope,
            source_locator_kind=SourceLocatorKind.HTML_BLOCK,
            page_number=None,
            block_type=StructureBlockType(kind),
            ordinal=n,
            text=text,
            start_character=0,
            end_character=width,
            created_at=now,
        )
        segments[-1].append(PublishedHtmlBlock(block, tuple(cell) if cell else None, bool(cont)))
    window = Window(tuple(b for b in blocks if b.ordinal in texts), record["missing"])
    if len(window.blocks) != len(texts):
        raise ValueError("Foreign window")
    labels = record.get("answer", {}).get("labels", {})
    if set(labels) != {str(n) for n in texts}:
        raise ValueError("Incomplete answers")
    answer = (
        Ranking.model_validate(
            {"choices": [{"case": int(n), "rule": v} for n, v in labels.items()]}
        )
        if labels
        else None
    )
    footer = frozenset(n for n, v in old.items() if v == "footer")
    classified = guarded_sections(blocks, window, answer, footer)
    guarded = {i: v for i, v in classified.items() if excludes_section(REVIEW_KEY, v)}
    raw = {int(n) for n, v in labels.items() if v != "keep"}
    for label in ("about", "contact", "disclaimer"):
        previous = {i for i, v in old.items() if v == label}
        proposed = {int(i) for i, v in labels.items() if v == label}
        accepted = {i for i, v in guarded.items() if v == label}
        counts[label + "_v4"] = len(previous)
        counts[label + "_raw"] = len(proposed)
        counts[label + "_guarded"] = len(accepted)
        counts[label + "_new"] = len(accepted - previous)
        counts[label + "_restored"] = len(previous - accepted)
    if answer:
        counts["calls"] = 1
        counts["micro_usd"] = record["answer"].get("micro_usd", 0)
    counts["guarded_kept"] = len(raw - guarded.keys())
    counts["omitted_hits"] = window.omitted_hits
    for name, excluded in (("v4", set(old)), ("raw", raw | footer), ("guarded", set(guarded))):
        source = HtmlProcessingInput(tuple(map(tuple, segments)), (), 0, frozenset(excluded))
        chunks = build_html_chunks(source)
        counts[name + "_chunks"] = len(chunks)
        counts[name + "_characters"] = sum(len(chunk.text) for chunk in chunks)
        counts[name + "_word_units"] = sum(v for k, v in words.items() if k not in excluded)
        counts[name + "_empty"] = int(not chunks)
    return counts


def main() -> None:
    totals: Counter[str] = Counter()
    seen = set()
    for i in range(1, 70):
        record = json.loads((DIRECTORY / f"{i:02}.json").read_bytes())
        if record["digest"] in seen:
            raise ValueError("Duplicate original")
        seen.add(record["digest"])
        totals.update(score(record))
    print(json.dumps(totals, sort_keys=True))
    if totals["guarded_empty"] or totals["omitted_hits"]:
        raise SystemExit("Incomplete coverage")


if __name__ == "__main__":
    main()
