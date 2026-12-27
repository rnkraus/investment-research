"""ADR-0027 gate 5. One paired hybrid run of current pypdf against the native v3 extractor.

The default prints a cost preview. The live run needs separate approval.
"""

import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from hashlib import sha256
from math import sqrt
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic import Field, model_validator

from investment_research.modules.evidence.contracts import BoundCandidate
from scripts import compare_pdf_dense as dense
from scripts import compare_pdf_parsers as parsers
from scripts import pdf_embedding_probe as probe
from scripts import pdf_extractor_trial as extractor
from scripts import pdf_hybrid_replay as ranks
from scripts import pdf_layout_trial
from scripts import pdf_parser_audit as review
from scripts import pdf_weighted_or as lexical
from scripts.compare_pdf_chunking import Rows, candidates
from scripts.compare_pdf_hybrid import check_destination, layout_recording, verified_sizes
from scripts.compare_pdf_layout_v3 import compact, diagnostic
from scripts.pdf_comparison_corpus import Question
from scripts.pdf_diagnostics import publish, read
from scripts.pdf_text_probe import Result
from scripts.score_portfolio_retrieval import Catalog, matches_target, normalized

OUTPUT = review.ROOT / "rankings-gate5.json"
CATALOGS = Path(__file__).resolve().parents[2] / "eval" / "local"
CONTROLS = 416
TRIAL: probe.ParserTrial = "b22r"
ARMS = ("pypdf", "pdfium-3000")
MARGIN = -3.0
type Arm = list[BoundCandidate]


def controls(records: list[review.Record], used: set[str]) -> list[Question]:
    """Bind the local control catalogs to archive versions through their reference markers."""
    archive = [
        (
            r.archived[0].document_version_id,
            [(b.page_number, normalized(b.text)) for b in r.archived],
        )
        for r in records
    ]
    result = []
    for number in range(1, 6):
        catalog = Catalog.model_validate_json(read(CATALOGS / f"rag-ultimate-v{number}.json"))
        votes: dict[str, Counter[UUID]] = defaultdict(Counter)
        for case in catalog.cases:
            for target in case.context_targets:
                for passage in target.passages:
                    if not passage.markers:
                        continue
                    for version, blocks in archive:
                        if any(matches_target(passage, page, text) for page, text in blocks):
                            votes[passage.source][version] += 1
        aliases = {source: count.most_common(1)[0][0] for source, count in votes.items()}
        for case in catalog.cases:
            if case.kind != "answer" or not case.context_targets or case.question in used:
                continue
            targets = []
            for target in case.context_targets:
                known = tuple(p for p in target.passages if p.source in aliases)
                if not known:
                    break
                targets.append(target.model_copy(update={"passages": known}))
            else:
                bound = case.model_copy(update={"context_targets": tuple(targets)})
                key = f"{number}R{re.sub(r'\D', '', case.id)}"
                result.append(Question(key, bound, aliases))
    return result


def build(records: list[review.Record], native: dict[UUID, Result]) -> tuple[Arm, Arm]:
    arms: tuple[Arm, Arm] = ([], [])
    for record in records:
        source = record.source()
        if not record.outputs:
            for arm in arms:
                arm.extend(candidates(source, False))
            continue
        outputs = record.outputs["pypdf"], native[record.archived[0].document_version_id]
        for arm, name, parsed in zip(arms, ARMS, outputs, strict=True):
            arm.extend(candidates(parsers.rebuild(source, parsed, name, "5.16.1"), False))
    return arms


def interval(gained: int, lost: int, total: int) -> tuple[float, float]:
    """Agresti-Min 95% interval for a paired difference, in percentage points."""
    if min(gained, lost) < 0 or not 0 < gained + lost + 1 <= total + 2:
        raise ValueError("invalid pairs")
    size = total + 2
    difference = (gained - lost) / size
    spread = sqrt(gained + lost + 1 - (gained - lost) ** 2 / size) / size
    return (
        round(100 * (difference - 1.959964 * spread), 2),
        round(100 * (difference + 1.959964 * spread), 2),
    )


def complete(layout: ranks.Layout) -> dict[str, bool]:
    """A complete question keeps every reference target in its context."""
    result = {}
    for case in layout.cases:
        order = ranks.merge(case, ranks.VARIANTS["postgres+dense"], ranks.DEPTH)
        kept = set(order[: ranks.fitting(layout, order)[0]])
        result[case.key] = all(kept.intersection(ids) for ids in case.matches)
    return result


def paired(layouts: list[ranks.Layout]) -> dict[str, Any]:
    old, new = (complete(layout) for layout in layouts)
    report: dict[str, Any] = {}
    for name, keys in (
        ("reference", [k for k in old if "A" in k]),
        ("control", [k for k in old if "R" in k]),
        ("combined", list(old)),
    ):
        if not keys:
            continue
        gained = [k for k in keys if new[k] and not old[k]]
        lost = [k for k in keys if old[k] and not new[k]]
        low, high = interval(len(gained), len(lost), len(keys))
        report[name] = {
            "questions": len(keys),
            "complete": [sum(old[k] for k in keys), sum(new[k] for k in keys)],
            "gained": len(gained),
            "lost": len(lost),
            "difference_points": round(100 * (len(gained) - len(lost)) / len(keys), 2),
            "interval_95": [low, high],
            "above_margin": low > MARGIN,
        }
    return report


class Trial(ranks.Frozen):
    layout: str = Field(pattern=r"^[a-f0-9]{64}$")
    native: str = Field(pattern=r"^[a-f0-9]{64}$")
    usage: dict[str, Any]
    fallback: list[str]
    strict: list[ranks.Layout]
    loose: list[ranks.Layout]

    @model_validator(mode="after")
    def check(self) -> Trial:
        keys = [case.key for case in self.strict[0].cases]
        if any(
            [layout.chunker for layout in group] != list(ARMS)
            or any([case.key for case in layout.cases] != keys for layout in group)
            for group in (self.strict, self.loose)
        ):
            raise ValueError("unpaired trial")
        return self


class Recording(ranks.Frozen):
    checksum: str
    trial: Trial


def summary(data: Trial) -> dict[str, Any]:
    strict = paired(data.strict)
    return {
        # Proposed rule, not approved yet: strict matching on all questions together.
        "gate_passed": strict["combined"]["above_margin"],
        "usage": data.usage,
        "fallback_queries": len(data.fallback),
        "margin_points": MARGIN,
        "primary_strict": strict,
        "secondary_loose": paired(data.loose),
    }


def compare(
    records: list[review.Record],
    questions: list[Question],
    native: dict[UUID, Result],
    digests: tuple[str, str],
    *,
    live: bool,
) -> dict[str, Any]:
    owners = {r.archived[0].document_version_id: r.archived[0].processing_run_id for r in records}
    if len(owners) != len(records) or len(set(owners.values())) != len(records):
        raise ValueError("ambiguous owner")
    arms = build(records, native)
    plan = dense.compare_dense(
        arms, questions, live=False, hybrid_rows=[], parser_owners=owners, parser_trial=TRIAL
    )
    if not live:
        return plan
    if os.getenv("CI") or int(str(plan["maximum_micro_usd"])) > probe.ceiling(True, TRIAL):
        raise ValueError("live gate")
    check_destination(OUTPUT)
    if review.parser_versions() != {r.archived[0].processing_run_id: r.parser for r in records}:
        raise ValueError("changed active runs")
    sql, fallback = lexical.prepare(questions, ranks.DEPTH)
    words = [lexical.rankings(arm, sql, ranks.DEPTH) for arm in arms]
    sizes = [verified_sizes(arm) for arm in arms]
    semantic: list[Rows] = []
    usage = dense.compare_dense(
        arms, questions, live=True, hybrid_rows=semantic, parser_owners=owners, parser_trial=TRIAL
    )
    strict = [
        layout_recording(label, arm, questions, size, [([], 0.0) for _ in questions], pg, vectors)
        for label, arm, size, pg, vectors in zip(ARMS, arms, sizes, words, semantic, strict=True)
    ]
    data = Trial(
        layout=digests[0],
        native=digests[1],
        usage=usage,
        fallback=fallback,
        strict=strict,
        loose=[
            diagnostic(layout, questions, arm, compact)
            for layout, arm in zip(strict, arms, strict=True)
        ],
    )
    checksum = sha256(data.model_dump_json().encode()).hexdigest()
    publish(OUTPUT, Recording(checksum=checksum, trial=data).model_dump_json().encode())
    return summary(data)


def replay(layout: str) -> dict[str, Any]:
    recording = Recording.model_validate_json(read(OUTPUT))
    data = recording.trial
    if (
        sha256(data.model_dump_json().encode()).hexdigest() != recording.checksum
        or data.layout != layout
    ):
        raise ValueError("different or damaged recording")
    return summary(data)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("layout_digest")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--replay", action="store_true")
    group.add_argument("--live-approved-170000", action="store_true")
    args = parser.parse_args()
    if args.replay:
        print(json.dumps(replay(args.layout_digest), indent=2))
        return
    records, questions = pdf_layout_trial.load(args.layout_digest)
    payload = read(extractor.OUTPUT)
    saved = extractor.Capture.model_validate_json(payload)
    if saved.layout != args.layout_digest:
        raise ValueError("different layout")
    extra = controls(records, {q.case.question for q in questions})
    if len(extra) != CONTROLS:
        raise ValueError("unexpected control set")
    report = compare(
        records,
        questions + extra,
        saved.results,
        (args.layout_digest, sha256(payload).hexdigest()),
        live=args.live_approved_170000,
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    try:
        main()
    except dense.TrialStoppedError as error:
        sys.exit(f"Gate 5 stopped ({error}). No automatic retry.")
    except Exception as error:
        sys.exit(f"Gate 5 stopped ({type(error).__name__}). No automatic retry.")
