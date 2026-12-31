"""One read-only binding capture, followed by local diagnostics of A.13.4 recordings."""

import argparse
import json
import os
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from pydantic import TypeAdapter

from investment_research.modules.search.contracts import (
    M1_CONTEXT_CHARACTER_LIMIT,
    M1_CONTEXT_CHUNK_LIMIT,
)
from investment_research.modules.search.report_source_context import requested_citation_report
from scripts import compare_pdf_packed as prior
from scripts import compare_pdf_recheck as replay
from scripts import pdf_hybrid_replay as ranks
from scripts import pdf_packed_probe as packed
from scripts import pdf_product_probe as product
from scripts.compare_pdf_answers import prepare
from scripts.compare_pdf_hybrid import check_destination, check_snapshot
from scripts.pdf_comparison_corpus import Question, cohort
from scripts.score_portfolio_retrieval import matches_target, normalized

BINDINGS = replay.REPORT.with_name("bindings-a135.json")
REPORT = replay.REPORT.with_name("diagnostics-a135.html")
POOLS = TypeAdapter(dict[str, list[product.Hit]])
type Row = dict[str, Any]


def publish(path: Path, payload: bytes) -> None:
    """Private, complete and exclusive, including on concurrent runs."""
    check_destination(path)
    with NamedTemporaryFile(dir=path.parent) as tmp:
        tmp.write(payload)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, path)


def read(path: Path) -> bytes:
    if path.resolve() != path or path.stat().st_size > 32_000_000:
        raise ValueError("invalid input")
    return path.read_bytes()


def ranking_index() -> dict[tuple[str, str], Row]:
    original = [json.loads(line) for line in read(prior.REPORT).splitlines()]
    records = [r for r in original if r["status"] == "ranking"]
    if sha256(json.dumps(records, sort_keys=True).encode()).hexdigest() != replay.RANK_DIGEST:
        raise ValueError("changed rankings")
    return {(r["key"], r["layout"]): r for r in records}


def capture() -> None:
    check_destination(BINDINGS)
    index = ranking_index()
    fingerprint = sha256(read(ranks.PDF_CACHE)).hexdigest()
    # prepare verifies the corpus, question set and both layouts in one read-only snapshot.
    trial = prepare(pointwise=True, pdf_only=True)
    pools = {
        f"{arm.key}-{layout}": [
            packed.hit(p, g)
            for p, g in zip(arm.pool, index[arm.key, layout]["grades"], strict=True)
        ]
        for arm, layout in packed.ordered(trial)
    }
    payload = POOLS.dump_json(pools)
    publish(
        BINDINGS,
        json.dumps(
            dict(ranks=fingerprint, digest=sha256(payload).hexdigest(), pools=json.loads(payload))
        ).encode(),
    )


@dataclass(frozen=True)
class Candidate:
    chunk: int
    position: int
    grade: int
    selected: int | None
    context: int | None
    reason: str
    markers: tuple[int, ...]
    page: int | None
    expected_version: bool


@dataclass(frozen=True)
class Diagnostic:
    result: Row
    ranking: ranks.CaseRanks
    candidates: list[Candidate]
    stages: list[str]
    quotes: int
    markers: int

    @property
    def outcome(self) -> str:
        r = self.result
        if not r["used"]:
            return "Empty context"
        if not r["proposal"]["statements"]:
            return "No proposal"
        if not r["accepted"]:
            return "Validation rejected"
        if len(r["accepted"]) != len(r["proposal"]["statements"]):
            return "Partial validation"
        return "Validated"


def selection(grades: list[int], lengths: list[int], kept: list[int]) -> dict[int, str]:
    """Explain exclusions only when the entire reconstructed selection agrees."""
    if len(grades) != len(lengths) or any(type(g) is not int or not 0 <= g <= 3 for g in grades):
        raise ValueError("invalid grades")
    slots: list[int] = []
    remaining = M1_CONTEXT_CHARACTER_LIMIT
    reasons = {}
    for i in sorted(range(len(grades)), key=lambda i: -grades[i]):
        if grades[i] < 1:
            reasons[i] = "Below score 1"
        elif len(slots) == M1_CONTEXT_CHUNK_LIMIT:
            reasons[i] = "Chunk limit"
        elif lengths[i] > remaining:
            reasons[i] = "Character limit"
        else:
            slots.append(i)
            remaining -= lengths[i]
    if slots != kept:
        raise ValueError("selection drift")
    return reasons


def context_order(row: Row, pool: list[product.Hit], kept: list[int]) -> dict[int, int]:
    """Bind each packed passage to its actual ordered members, version, page and text."""
    if row["blocks"] != len(kept):
        raise ValueError("selection size")
    by_block = {str(pool[i].blocks[0]): i for i in kept}
    if len(by_block) != len(kept):
        raise ValueError("ambiguous block")
    used: dict[int, int] = {}
    for n, (loc, source) in enumerate(
        zip(row["locators"], row["context"]["sources"], strict=True), 1
    ):
        i = by_block.pop(loc["block"])
        hit = pool[i]
        members = row["members"][loc["block"]]
        text = "".join(u["before"] + u["text"] for u in source["units"]) + source["after"]
        if (
            loc["version"] != str(hit.version)
            or loc["page"] != hit.page
            or source.get("page") != hit.page
            or [m["block"] for m in members] != list(map(str, hit.blocks))
            or sha256(text.encode()).hexdigest() != hit.digest
        ):
            raise ValueError("context drift")
        used[i] = n
    if len(used) != row["used"] or list(used) != [i for i in kept if i in used]:
        raise ValueError("context order")
    return used


def context_reasons(question: str, kept: list[int], used: dict[int, int]) -> dict[int, str]:
    # This replay had no pinned documents. Budget fitting can only remove a suffix
    # and always leaves at least one source. Report eligibility can remove any hit.
    report = requested_citation_report(question) is not None
    reasons: dict[int, str] = {}
    for i in kept:
        if i in used:
            reasons[i] = "In context"
        elif not report and used and list(used) == kept[: len(used)]:
            reasons[i] = "Input budget (inferred)"
        elif report and (not used or kept.index(i) < kept.index(next(reversed(used)))):
            reasons[i] = "Report filter (inferred)"
        else:
            reasons[i] = "Context preparation"
    return reasons


def diagnose(
    q: Question, row: Row, rank: Row, layout: ranks.Layout, pool: list[product.Hit]
) -> Diagnostic:
    case = next(c for c in layout.cases if c.key == q.key)
    order = ranks.merge(case, ranks.VARIANTS["postgres+dense"], ranks.DEPTH)
    grades, kept = rank["grades"], rank["kept"]
    if (
        len(pool) != len(order)
        or [p.grade for p in pool] != grades
        or len(case.matches) != len(q.case.context_targets)
    ):
        raise ValueError("pool drift")
    reasons = selection(grades, [layout.sizes[idx].characters for idx in order], kept)
    quotes, matches = prior.audit_targets(row, q)
    used = context_order(row, pool, kept)
    reasons.update(context_reasons(q.case.question, kept, used))
    versions = {q.aliases[p.source] for t in q.case.context_targets for p in t.passages}
    candidates = [
        Candidate(
            idx,
            i + 1,
            grades[i],
            kept.index(i) + 1 if i in kept else None,
            used.get(i),
            reasons[i],
            tuple(j for j, ids in enumerate(case.matches, 1) if idx in ids),
            pool[i].page,
            pool[i].version in versions,
        )
        for i, idx in enumerate(order)
    ]
    stages = []
    for j, target in enumerate(q.case.context_targets, 1):
        hits = [c for c in candidates if j in c.markers]
        if bool(target.id in matches) != any(c.context for c in hits):
            raise ValueError("target drift")
        if not hits:
            pages = [(q.aliases[p.source], p.pages) for p in target.passages]
            if not any(hit.version == v for hit in pool for v, _ in pages):
                stage = "Version outside pool"
            elif not any(
                hit.version == v and (not pp or hit.page in pp) for hit in pool for v, pp in pages
            ):
                stage = "Page outside pool"
            else:
                stage = "Page found, marker absent"
        elif not any(c.grade for c in hits):
            stage = "Below score 1"
        elif not any(c.selected for c in hits):
            stage = "Selection limit"
        elif target.id not in matches:
            stage = "Context preparation"
        else:
            stage = "In context"
        stages.append(stage)
    return Diagnostic(row, case, candidates, stages, quotes, len(matches))


def bound_pools() -> dict[str, list[product.Hit]]:
    binding = json.loads(read(BINDINGS))
    pools = POOLS.validate_json(json.dumps(binding["pools"]))
    if (
        binding["ranks"] != sha256(read(ranks.PDF_CACHE)).hexdigest()
        or binding["digest"] != sha256(POOLS.dump_json(pools)).hexdigest()
    ):
        raise ValueError("changed binding")
    return pools


def reviewed_references(row: Row) -> Iterator[tuple[Row, bool]]:
    # Acceptance is recorded by text. Partial acceptance of identical wording
    # cannot identify which proposed references survived validation.
    statements = row["proposal"]["statements"]
    proposed = Counter(statement["text"] for statement in statements)
    accepted: Counter[str] = Counter(row["accepted"])
    if any(proposed[text] != count for text, count in accepted.items()):
        raise ValueError("ambiguous acceptance")
    for statement in statements:
        for ref in statement["evidence"]:
            yield ref, statement["text"] in accepted


_ADJUSTED = r"\b(?:adjusted|non\s*(?:[-\u2010-\u2013]\s*)?gaap)\b"
_ADJUSTED_MARGIN = re.compile(
    rf"(?:{_ADJUSTED}\s+gross margin\b|\bgross margin\s*\(\s*{_ADJUSTED}\s*\)\*?)"
    r"\s*(?:(?:of|was|at)\s+)?([\u2212+-]?\d+(?:\.\d+)?)\s*%"
)


def reported_margin_review(question: str, row: Row) -> dict[str, int] | None:
    """Flag explicit substitutions for offline review, never override evidence decisions."""
    request = normalized(question)
    if re.search(_ADJUSTED, request) or not re.search(
        r"\breported (?:net sales and )?gross margins?\b", request
    ):
        return None

    def adjusted(text: str) -> set[str]:
        return set(_ADJUSTED_MARGIN.findall(normalized(text)))

    flagged = matched = 0
    for statement in row["proposal"]["statements"]:
        if statement["text"] not in row["accepted"]:
            continue
        values = adjusted(statement["text"])
        if values:
            flagged += 1
            if any(values & adjusted(ref["exact_text"]) for ref in statement["evidence"]):
                matched += 1
    return dict(accepted_with_adjusted=flagged, also_in_quote=matched)


def citation_trace(q: Question, d: Diagnostic) -> Row:
    """Trace already verified quotes. Marker overlap alone cannot verify a chart."""
    locations = {loc["candidate"]: loc for loc in d.result["locators"]}
    sources: dict[str, int] = {}
    quotes: list[Row] = []
    for ref, accepted in reviewed_references(d.result):
        loc = locations[ref["retrieval_candidate_id"]]
        text = normalized(ref["exact_text"])
        targets = [
            i
            for i, target in enumerate(q.case.context_targets, 1)
            if any(
                str(q.aliases[p.source]) == loc["version"] and matches_target(p, loc["page"], text)
                for p in target.passages
            )
        ]
        source = sources.setdefault(loc["version"], len(sources) + 1)
        quotes.append(dict(source=source, page=loc["page"], accepted=accepted, targets=targets))
    trace: Row = dict(
        outcome=d.outcome,
        targets=[
            dict(
                stage=stage,
                proposed_quotes=sum(i in ref["targets"] for ref in quotes),
                accepted_quotes=sum(i in ref["targets"] and ref["accepted"] for ref in quotes),
            )
            for i, stage in enumerate(d.stages, 1)
        ],
        quotes=quotes,
    )
    review = reported_margin_review(q.case.question, d.result)
    if review is not None:
        trace["reported_margin_review"] = review
    return trace


def compare(*, case: str | None = None) -> list[tuple[Question, Diagnostic, Diagnostic]]:
    snapshot = ranks.load(ranks.PDF_CACHE)
    check_snapshot(snapshot, pdf_only=True)
    pools = bound_pools()
    rows = [json.loads(line) for line in read(replay.REPORT).splitlines()]
    replay.summary(rows)
    index = ranking_index()
    questions = {q.key: q for q in cohort()[1]}
    results = {}
    for entry in rows[1:-1]:
        r = entry["result"]
        key, label = r["key"], r["layout"]
        pool = pools.pop(f"{key}-{label}")
        if case is not None and key != case:
            continue
        layout = snapshot.baseline if label == "baseline" else snapshot.preview
        results[key, label] = diagnose(questions[key], r, index[key, label], layout, pool)
    if pools:
        raise ValueError("extra pools")
    keys = [case] if case is not None else product.KEYS
    return [(questions[k], results[k, "baseline"], results[k, "preview"]) for k in keys]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--capture-local", action="store_true", help="Read the approved local archive once"
    )
    mode.add_argument("--case", choices=product.KEYS, help="Trace saved quotes without text or IDs")
    args = parser.parse_args()
    if os.environ.get("CI"):
        parser.error("local only")
    if args.capture_local:
        capture()
        print("Saved local candidate bindings without document text.")
        return
    if args.case:
        ((q, baseline, preview),) = compare(case=args.case)
        print(
            json.dumps(
                {
                    arm: citation_trace(q, d)
                    for arm, d in (("baseline", baseline), ("preview", preview))
                },
                indent=2,
            )
        )
        return
    from scripts.pdf_diagnostics_html import render

    pairs = compare()
    publish(REPORT, render(pairs).encode())
    for name, arm in (
        ("existing", [a for _, a, _ in pairs]),
        ("replacement", [b for _, _, b in pairs]),
    ):
        print(json.dumps({name: Counter(stage for d in arm for stage in d.stages)}))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit(
            f"Diagnostic stopped ({type(error).__name__}). No automatic retry."
        ) from None
