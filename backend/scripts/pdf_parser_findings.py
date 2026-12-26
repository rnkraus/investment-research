"""Classify extraction disagreements without logging archive text."""

import json
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Callable
from typing import Any

from scripts import compare_pdf_parsers as trial
from scripts import pdf_comparison_corpus as corpus
from scripts.pdf_parser_audit import Record, load
from scripts.score_portfolio_retrieval import normalized


def compact(text: str) -> str:
    return "".join(normalized(text).split())


def compare_placeholders(left: str, right: str, counts: Counter[str]) -> None:
    """Compare PDFium noncharacters with unique surrounding text. Never infer a repair."""
    if "\ufffe" not in right:
        return
    counts["pages"] += 1
    a, b = compact(left), compact(right)
    for pos, char in enumerate(b):
        if char != "\ufffe":
            continue
        prefix, suffix = b[max(0, pos - 12) : pos], b[pos + 1 : pos + 13]
        if min(len(prefix), len(suffix)) < 12 or "\ufffe" in prefix + suffix:
            counts["insufficient_context"] += 1
            continue
        matches = re.findall(re.escape(prefix) + "(.{0,3}?)" + re.escape(suffix), a)
        if len(matches) != 1:
            counts["no_unique_match"] += 1
        else:
            counts[{"-": "hyphen", "\x00": "nul"}.get(matches[0], "other")] += 1


def differences(records: list[Record], questions: list[corpus.Question]) -> dict[str, Any]:
    groups: dict[str, Counter[str]] = defaultdict(Counter)
    numbers: Counter[str] = Counter()
    third: Counter[str] = Counter()
    placeholders: Counter[str] = Counter()
    page_labels: Counter[str] = Counter()
    arms: dict[str, list[corpus.Document]] = {key: [] for key in trial.ENGINES}
    for record in records:
        source = record.source()
        for key in trial.ENGINES:
            arms[key].append(
                trial.rebuild(source, record.outputs[key], key) if record.outputs else source
            )
        if not record.outputs:
            continue

        def blocks(d: corpus.Document) -> list[tuple[int | None, str]]:
            return [(b.page_number, b.text) for b in d.blocks]

        old, fresh = blocks(source), blocks(arms["pypdf"][-1])

        def by_page(
            pairs: list[tuple[int | None, str]], transform: Callable[[str], str]
        ) -> dict[int | None, str]:
            text: dict[int | None, list[str]] = defaultdict(list)
            for page, value in pairs:
                text[page].append(value)
            return {p: transform(" ".join(values)) for p, values in text.items()}

        if old == fresh:
            reason = "identical"
        elif by_page(old, lambda t: t) == by_page(fresh, lambda t: t):
            reason = "boundaries"
        elif by_page(old, lambda t: " ".join(t.split())) == by_page(
            fresh, lambda t: " ".join(t.split())
        ):
            reason = "folded_whitespace"
        elif by_page(old, lambda t: "".join(t.split())) == by_page(
            fresh, lambda t: "".join(t.split())
        ):
            reason = "spacing"
        elif by_page(old, compact) == by_page(fresh, compact):
            reason = "unicode_or_case"
        else:
            reason = "other_text"
        groups[record.parser][reason] += 1
        for a, b in zip(
            record.outputs["pypdf"].document.pages,
            record.outputs["pdfium"].document.pages,
            strict=True,
        ):
            compare_placeholders(a.text, b.text, placeholders)
            left, right = (
                Counter(trial.NUMBER.findall(a.text)),
                Counter(trial.NUMBER.findall(b.text)),
            )
            if left == right:
                continue
            label = str(a.page_number)
            if left - right == Counter([label * 2]) and right - left == Counter([label]):
                page_labels["doubled_in_pypdf"] += 1
            elif left - right == Counter([label]) and not right - left:
                page_labels["one_extra_in_pypdf"] += 1
            reference = Counter(record.reference[a.page_number])
            third[
                "pypdf" if reference == left else "pdfium" if reference == right else "neither"
            ] += 1
            if re.findall(r"\d", a.text) == re.findall(r"\d", b.text):
                key = "same_digit_sequence"
            elif Counter(re.findall(r"\d", a.text)) == Counter(re.findall(r"\d", b.text)):
                key = "same_digit_counts"
            else:
                key = "different_digit_counts"
            numbers[key] += 1
    old_hits, new_hits = (trial.available(arms[e], questions) for e in trial.ENGINES)
    by_version = {d.blocks[0].document_version_id: d for d in arms["pdfium"]}
    losses = {}
    for q in questions:
        for i, target in enumerate(q.case.context_targets, 1):
            ident = f"{q.key}.{i}"
            if ident not in old_hits - new_hits:
                continue
            outcomes = []
            for passage in target.passages:
                doc = by_version[q.aliases[passage.source]]
                for page in passage.pages:
                    values = [b.text for b in doc.blocks if b.page_number == page]
                    for priority, (kind, transform) in enumerate(
                        (
                            ("block_split", normalized),
                            ("spacing", compact),
                            ("punctuation", lambda t: re.sub(r"[^\w]+", "", compact(t))),
                        )
                    ):
                        whole = transform(" ".join(values))
                        if all(transform(m) and transform(m) in whole for m in passage.markers):
                            outcomes.append((priority, kind))
            losses[ident] = min(outcomes, default=(3, "other_text"))[1]
    return {
        "archive": groups,
        "page_differences": numbers,
        "page_number_patterns": page_labels,
        "pdfium_ufffe_vs_pypdf": placeholders,
        "third_engine": third,
        "available": [len(old_hits), len(new_hits)],
        "losses": losses,
        "gains": sorted(new_hits - old_hits),
    }


if __name__ == "__main__":
    try:
        print(json.dumps(differences(*load(sys.argv[1])), indent=2))
    except Exception as error:
        sys.exit(f"Review unavailable ({type(error).__name__})")
