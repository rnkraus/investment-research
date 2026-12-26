"""A.13.8. Measure a report-local Weighted OR supplement without changing the app."""

import argparse
import json
import os
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any
from uuid import UUID

from investment_research.modules.documents.domain import DocumentCategory, SourceLocatorKind
from investment_research.modules.evidence.contracts import BoundCandidate
from investment_research.modules.research.company_priority import company_lookup_terms
from investment_research.modules.search.report_source_context import (
    requested_citation_report,
    requested_report_period,
)
from scripts import pdf_comparison_corpus as corpus
from scripts import pdf_diagnostics as audit
from scripts import pdf_hybrid_replay as ranks
from scripts import pdf_weighted_or as pg
from scripts.compare_pdf_chunking import candidates, hit
from scripts.compare_pdf_hybrid import check_destination, check_snapshot, preview_candidates
from scripts.pdf_product_probe import Hit
from scripts.retrieval_benchmark import rank_summary

REPORT = audit.REPORT.with_name("report-scope-a138.json")
META_REPORT = REPORT.with_name("report-scope-a138-meta.json")
POLICY = "pdf-report-weighted-or-v1"
PROTECTED = 4
LOCAL_LIMIT = 8
WEIGHTS = ranks.VARIANTS["postgres+dense"]
_FOLLOW_UP = re.compile(r"\bfollow[\s_\-\u2010-\u2015]*up\b", re.I)
_EARNINGS_CALL = re.compile(r"\bearnings\s+(?:conference\s+)?call\b", re.I)


@dataclass(frozen=True)
class Issuer:
    id: UUID
    name: str = field(repr=False)
    ticker: str | None = field(repr=False)


@dataclass(frozen=True)
class Report:
    version: UUID
    title: str = field(repr=False)
    category: DocumentCategory
    issuers: tuple[Issuer, ...] = field(repr=False)


def read_snapshot(versions: dict[UUID, UUID]) -> tuple[list[corpus.Document], list[Report]]:
    raw = corpus._execute(corpus.query(versions, with_reports=True))
    *rows, blocks = raw.split(b"\n", len(versions))
    docs = corpus.decode(blocks, versions)
    reports = []
    for row, doc in zip(rows, docs, strict=True):
        version, title, links = json.loads(row)
        first = doc.blocks[0]
        if UUID(version) != first.document_version_id:
            raise ValueError("metadata drift")
        if first.source_locator_kind == SourceLocatorKind.PDF_PAGE:
            reports.append(
                Report(
                    UUID(version),
                    title,
                    DocumentCategory(doc.category),
                    tuple(Issuer(UUID(i), name, ticker) for i, name, ticker in links),
                )
            )
    return docs, reports


def resolve(
    question: str, reports: list[Report], *, distinguish_calls: bool = False
) -> tuple[str, UUID | None]:
    """Resolve solely from the question and reviewed links within the paired cohort."""
    request = requested_citation_report(question)
    if request is None:
        return "no_single_reference", None
    names, tickers = company_lookup_terms(re.sub(r"(?<=\w)['\u2019]s\b", "", question))
    companies = {c for report in reports for c in report.issuers}
    matches = {
        c
        for c in companies
        if c.name in names
        or c.ticker in tickers
        or (
            c.ticker
            and len(c.ticker) >= 4
            and c.ticker.casefold() in names
            and c.name.startswith(c.ticker.casefold() + " ")
        )
    }
    if request.issuer:
        explicit, symbols = company_lookup_terms(request.issuer, explicit_mention=True)
        owners = {c for c in companies if c.name in explicit or c.ticker in symbols}
        if len(owners) != 1 or matches - owners:
            return "ambiguous_issuer", None
        matches = owners
    if len(matches) != 1:
        return "ambiguous_issuer" if matches else "missing_issuer", None
    issuer = next(iter(matches))
    eligible = [
        r
        for r in reports
        if issuer in r.issuers
        and requested_report_period(r.title, request, category=r.category) is not None
    ]
    # Separate follow-up experiment. Keep v1 reproducible for the full comparison.
    if (
        distinguish_calls
        and request.format == "call"
        and re.search(r"\bearnings\s+call\b", question, re.I)
    ):
        if _FOLLOW_UP.search(question.replace("_", " ")):
            return "ambiguous_report", None
        eligible = [r for r in eligible if not _FOLLOW_UP.search(r.title.replace("_", " "))]
        # A transcript alone does not identify the event. Never use this
        # positive check to break a tie between remaining transcripts.
        if len(eligible) == 1:
            title = re.sub(r"[_\-\u2010-\u2015]+", " ", eligible[0].title)
            if not _EARNINGS_CALL.search(title):
                return "ambiguous_report", None
    if len(eligible) != 1 or len(eligible[0].issuers) != 1:
        return "ambiguous_report" if eligible else "missing_report", None
    return "resolved", eligible[0].version


def local_rankings(
    chunks: list[BoundCandidate], scopes: dict[str, UUID], questions: list[corpus.Question]
) -> dict[str, list[int]]:
    selected = [q for q in questions if q.key in scopes]
    if not selected:
        return {}
    statements, fallback = pg.prepare(selected, ranks.DEPTH)
    by_version: dict[UUID, list[tuple[str, str]]] = defaultdict(list)
    for q, stmt in zip(selected, statements, strict=True):
        if q.key not in fallback:
            by_version[scopes[q.key]].append((q.key, stmt))
    result: dict[str, list[int]] = {}
    for version, queries in by_version.items():
        # Restrict before scoring so document frequencies are report-local.
        indices = [i for i, c in enumerate(chunks) if c.source.document_version_id == version]
        if not indices:
            raise ValueError("missing report")
        rows = pg.rankings([chunks[i] for i in indices], [sql for _, sql in queries], ranks.DEPTH)
        for (key, _), (ids, _) in zip(queries, rows, strict=True):
            result[key] = [indices[i] for i in ids]
    return result


def supplement(global_ids: list[int], local: list[int]) -> list[int]:
    """Keep the leading global hits and reuse the existing lexical budget."""
    if not local:
        return global_ids
    merged = dict.fromkeys([*global_ids[:PROTECTED], *local[:LOCAL_LIMIT], *global_ids])
    return list(merged)[: len(global_ids)]


def positions(
    q: corpus.Question, chunks: list[BoundCandidate], order: list[int], *, offset: int = 0
) -> tuple[int | None, ...]:
    return tuple(
        next(
            (
                pos
                for pos, idx in enumerate(order, 1)
                if offset <= idx < offset + len(chunks) and hit(q, t, chunks[idx - offset])
            ),
            None,
        )
        for t in q.case.context_targets
    )


def recorded_positions(case: ranks.CaseRanks, order: list[int]) -> tuple[int | None, ...]:
    return tuple(
        next((n for n, i in enumerate(order, 1) if i in ids), None) for ids in case.matches
    )


def single_report(
    q: corpus.Question,
    chunks: list[BoundCandidate],
    case: ranks.CaseRanks,
    bindings: list[Hit],
) -> dict[str, Any]:
    """Reconstruct one contiguous report's ordinals from its frozen fusion hits."""
    version = chunks[0].source.document_version_id
    if q.key != case.key or any(c.source.document_version_id != version for c in chunks):
        raise ValueError("unexpected scope")
    original = ranks.merge(case, WEIGHTS, ranks.DEPTH)
    offsets = set()
    for idx, bound in zip(original, bindings, strict=True):
        if bound.version != version:
            continue
        (local,) = [
            i
            for i, c in enumerate(chunks)
            if c.source.document_id == bound.document
            and c.source.page_number == bound.page
            and [m.block.id for m in c.members] == bound.blocks
            and all(m.block.processing_run_id == bound.run for m in c.members)
            and sha256(c.source.text.encode()).hexdigest() == bound.digest
        ]
        offsets.add(idx - local)
    if len(offsets) != 1 or min(offsets) < 0:
        raise ValueError("missing or inconsistent ordinal anchor")
    offset = offsets.pop()
    if any(
        (offset <= i < offset + len(chunks)) != (b.version == version)
        for i, b in zip(original, bindings, strict=True)
    ):
        raise ValueError("inconsistent report boundary")
    extra = local_rankings(chunks, {q.key: version}, [q])[q.key]
    lexical = supplement(case.postgres, [offset + i for i in extra])
    revised = ranks.merge(case.model_copy(update={"postgres": lexical}), WEIGHTS, ranks.DEPTH)
    # This targeted diagnostic is valid only for a single-report ground truth.
    if any(q.aliases[p.source] != version for t in q.case.context_targets for p in t.passages):
        raise ValueError("mixed targets")

    before = positions(q, chunks, original, offset=offset)
    if before != recorded_positions(case, original):
        raise ValueError("target drift")
    return dict(
        local=positions(q, chunks, extra),
        before=before,
        after=positions(q, chunks, revised, offset=offset),
    )


def compare(
    layout: ranks.Layout,
    chunks: list[BoundCandidate],
    questions: list[corpus.Question],
    scopes: dict[str, UUID],
    *,
    observe: Callable[[str, list[BoundCandidate]], None] | None = None,
) -> dict[str, Any]:
    local = local_rankings(chunks, scopes, questions)
    before: ranks.Scores = {}
    after: ranks.Scores = {}
    details = {}
    outside_targets: list[str] = []
    for q, case in zip(questions, layout.cases, strict=True):
        if q.key != case.key:
            raise ValueError("question order")
        extra = local.get(q.key, [])
        lexical = supplement(case.postgres, extra)
        original = ranks.merge(case, WEIGHTS, ranks.DEPTH)
        revised = ranks.merge(case.model_copy(update={"postgres": lexical}), WEIGHTS, ranks.DEPTH)
        if observe and q.key in scopes:
            observe(q.key, [chunks[i] for i in revised])
        # Only the assessment below can see target labels and source aliases.
        old = recorded_positions(case, original)
        before[q.key] = old
        if q.key in scopes:
            if old != positions(q, chunks, original):
                raise ValueError("recording drift")
            after[q.key] = positions(q, chunks, revised)
            coverage = [
                any(q.aliases[p.source] == scopes[q.key] for p in t.passages)
                for t in q.case.context_targets
            ]
            if not any(coverage):
                outside_targets.append(q.key)
            details[q.key] = dict(
                targets_in_report=coverage,
                local=positions(q, chunks, extra),
                before=old,
                after=after[q.key],
                new_candidates=len(set(revised) - set(original)),
                displaced=len(set(original) - set(revised)),
            )
        else:
            after[q.key] = old

    def changes(cutoff: int) -> dict[str, Any]:
        gained: list[str] = []
        lost: list[str] = []
        for key, row in before.items():
            for n, (a, b) in enumerate(zip(row, after[key], strict=True), 1):
                was = a is not None and a <= cutoff
                now = b is not None and b <= cutoff
                if was != now:
                    (gained if now else lost).append(f"{key}.{n}")
        return dict(
            before=rank_summary(list(before.values()), cutoff),
            after=rank_summary(list(after.values()), cutoff),
            gained=gained,
            lost=lost,
        )

    return dict(
        cases=details,
        outside_targets=outside_targets,
        fallback=len(scopes) - len(local),
        at_5=changes(5),
        at_8=changes(8),
        at_10=changes(10),
        pool=changes(2 * ranks.DEPTH),
    )


def inputs() -> tuple[ranks.Snapshot, list[corpus.Question], list[corpus.Document], list[Report]]:
    snapshot = ranks.load(ranks.PDF_CACHE)
    check_snapshot(snapshot, pdf_only=True)
    versions, questions = corpus.cohort()
    if (
        sha256("".join(q.case.model_dump_json() for q in questions).encode()).hexdigest()
        != snapshot.questions
    ):
        raise ValueError("question drift")
    docs, reports = read_snapshot(corpus.paired_cohort(versions, questions))
    if corpus.fingerprint(docs) != snapshot.corpus:
        raise ValueError("archive drift")
    return snapshot, questions, docs, reports


def run() -> dict[str, Any]:
    check_destination(REPORT)
    snapshot, questions, docs, reports = inputs()
    decisions = {q.key: resolve(q.case.question, reports) for q in questions}
    scopes = {k: v for k, (_, v) in decisions.items() if v is not None}
    old = [c for doc in docs for c in candidates(doc, False)]
    new = preview_candidates(docs, pdf_only=True)
    if (len(old), len(new)) != (10957, 3080):
        raise ValueError("layout drift")
    return dict(
        policy=POLICY,
        questions=len(questions),
        versions=len(docs),
        resolution=Counter(reason for reason, _ in decisions.values()),
        meta_resolution=decisions["2A70"][0],
        baseline=compare(snapshot.baseline, old, questions, scopes),
        preview=compare(snapshot.preview, new, questions, scopes),
        provider_calls=0,
        activation="blocked",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--capture-local", action="store_true")
    args = parser.parse_args()
    if os.environ.get("CI"):
        parser.error("local only")
    if args.capture_local:
        audit.publish(REPORT, json.dumps(run(), indent=2).encode())
    data = json.loads(audit.read(REPORT))
    if data["policy"] != POLICY:
        raise ValueError("unexpected recording")
    for label in ("baseline", "preview"):
        cases = data[label].pop("cases")
        data[label]["2A70"] = cases.get("2A70")
    if not args.capture_local and META_REPORT.exists():
        data["separate_meta_follow_up"] = json.loads(audit.read(META_REPORT))
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        from traceback import extract_tb

        frame = extract_tb(error.__traceback__)[-1]
        raise SystemExit(
            f"Stopped ({type(error).__name__}, {frame.name}, line {frame.lineno})."
        ) from None
