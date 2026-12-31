"""B.2.2o. Compare three native PDF layouts in one frozen retrieval trial."""

import argparse
import json
import os
import re
import sys
from collections.abc import Callable
from hashlib import sha256
from typing import Any

from pydantic import Field, model_validator

from investment_research.modules.evidence.contracts import BoundCandidate
from scripts import compare_pdf_dense as dense
from scripts import compare_pdf_parsers as parsers
from scripts import pdf_embedding_probe as probe
from scripts import pdf_hybrid_replay as ranks
from scripts import pdf_layout_trial, pdf_layout_v3
from scripts import pdf_parser_audit as review
from scripts import pdf_weighted_or as lexical
from scripts.compare_pdf_chunking import Rows, candidates
from scripts.compare_pdf_hybrid import check_destination, layout_recording, verified_sizes
from scripts.pdf_comparison_corpus import Question
from scripts.pdf_diagnostics import publish, read
from scripts.score_portfolio_retrieval import normalized

OUTPUT = review.ROOT / "rankings-layout-v3.json"
ARMS = ("pypdf", "pypdf-3000", "pdfium-3000")
HYBRID = "postgres+dense"
type Arm = list[BoundCandidate]


def build(records: list[review.Record]) -> tuple[Arm, Arm, Arm]:
    arms: tuple[Arm, Arm, Arm] = ([], [], [])
    for record in records:
        source = record.source()
        if not record.outputs:
            for arm in arms:
                arm.extend(candidates(source, False))
            continue
        pypdf = record.outputs["pypdf"]
        v3 = pdf_layout_v3.refine(record.outputs["pdfium"], record.outputs["layout"])
        for arm, name, parsed in zip(arms, ARMS, (pypdf, pypdf, v3), strict=True):
            doc = parsers.rebuild(source, parsed, name)
            arm.extend(candidates(doc, False))
    return arms


def compact(text: str) -> str:
    return re.sub(r"[\W_]+", "", normalized(text))


# Keep complete numeric tokens delimited. A substring of a negative or decimal
# amount must not earn credit for the positive amount or an integer.
_NUMBER = re.compile(r"(?:[+\u2212-]\s*)?[$€£]?\s*(?:[+\u2212-]\s*)?\d+(?:[.,]\d+)*(?:\s*%)?")


def numeric_key(text: str) -> str:
    value = normalized(text)
    result = []
    pos = 0
    for m in _NUMBER.finditer(value):
        result.append(compact(value[pos : m.start()]))
        token = m.group().replace("\u2212", "-").replace(" ", "")
        result.append("[" + token + "]")
        pos = m.end()
    result.append(compact(value[pos:]))
    return "".join(result)


def diagnostic(
    layout: ranks.Layout, questions: list[Question], arm: Arm, transform: Callable[[str], str]
) -> ranks.Layout:
    """Vary marker matching only. Keep the same IDs, source, page, order and limits."""
    cases = []
    for case, q in zip(layout.cases, questions, strict=True):
        pool = sorted(set(case.postgres + case.dense))
        hits = []
        for target in q.case.context_targets:
            found: set[int] = set()
            for passage in target.passages:
                markers = tuple(transform(m) for m in passage.markers)
                if passage.chunk_id or not markers or not all(markers):
                    continue
                for i in pool:
                    chunk = arm[i]
                    if q.aliases[passage.source] != chunk.source.document_version_id or (
                        passage.pages and chunk.source.page_number not in passage.pages
                    ):
                        continue
                    if any(
                        all(m in text for m in markers)
                        for text in (transform(member.block.text) for member in chunk.members)
                    ):
                        found.add(i)
            hits.append(sorted(found))
        cases.append(case.model_copy(update={"matches": hits}))
    return ranks.Layout(chunker=layout.chunker, sizes=layout.sizes, cases=cases)


class Trial(ranks.Frozen):
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    usage: dict[str, Any]
    fallback: list[str]
    strict: list[ranks.Layout]
    loose: list[ranks.Layout]
    numeric_guard: list[ranks.Layout]

    @model_validator(mode="after")
    def check(self) -> Trial:
        if [x.chunker for x in self.strict] != list(ARMS):
            raise ValueError("unexpected profiles")
        keys = [(c.key, c.numeric) for c in self.strict[0].cases]
        if (
            len(keys) != self.usage["questions"]
            or not set(self.fallback) <= dict(keys).keys()
            or self.usage["profile"] != probe.PROFILE
            or self.usage["cap_micro_usd"] != probe.RESTART_CAP
            or not 0
            <= self.usage["provider_cost_micro_usd"]
            <= self.usage["maximum_micro_usd"]
            <= probe.RESTART_CAP
        ):
            raise ValueError("invalid trial metadata")
        for a, b, c, size in zip(
            self.strict, self.loose, self.numeric_guard, self.usage["layout_vectors"], strict=True
        ):
            if (
                [(row.key, row.numeric) for row in a.cases] != keys
                or max(a.sizes) >= size
                or any(row.bm25 for row in a.cases)
            ):
                raise ValueError("unpaired trial")
            for other in (b, c):
                if (
                    a.chunker != other.chunker
                    or a.sizes != other.sizes
                    or any(
                        (x.key, x.numeric, x.lanes) != (y.key, y.numeric, y.lanes)
                        for x, y in zip(a.cases, other.cases, strict=True)
                    )
                ):
                    raise ValueError("changed ranks")
        return self


class Recording(ranks.Frozen):
    checksum: str
    trial: Trial


def summary(data: Trial) -> dict[str, Any]:
    results: dict[str, Any] = {"usage": data.usage, "fallback_queries": len(data.fallback)}
    for name in ("strict", "loose", "numeric_guard"):
        results[name] = {}
        for layout in getattr(data, name):
            results[name][layout.chunker] = {
                method: ranks.score(layout, ranks.VARIANTS[method], ranks.DEPTH)[1]
                for method in ("postgres", "dense", HYBRID)
            }
    return results


def compare(
    records: list[review.Record], questions: list[Question], digest: str, *, live: bool
) -> dict[str, Any]:
    owners = {r.archived[0].document_version_id: r.archived[0].processing_run_id for r in records}
    if len(owners) != len(records) or len(set(owners.values())) != len(records):
        raise ValueError("ambiguous owner")
    arms = build(records)
    plan = dense.compare_dense(
        arms, questions, live=False, hybrid_rows=[], parser_owners=owners, parser_trial="b22o2"
    )
    if not live:
        return plan
    if (
        os.getenv("CI")
        or int(str(plan["maximum_micro_usd"])) > probe.RESTART_CAP
        or plan["cap_micro_usd"] != probe.RESTART_CAP
    ):
        raise ValueError("live gate")
    check_destination(OUTPUT)
    first = dense.diagnose(parser_trial="b22o")["accounting"]
    if not isinstance(first, dict) or (
        first["succeeded"] != 423
        or first["failed"] != 1
        or first["pending"]
        or first["recorded_micro_usd"] != 33746
        or first["recorded_micro_usd"] + probe.RESTART_CAP > probe.THREE_ARM_CAP
    ):
        raise ValueError("unexpected previous run")
    if review.parser_versions() != {r.archived[0].processing_run_id: r.parser for r in records}:
        raise ValueError("changed active runs")
    sql, fallback = lexical.prepare(questions, ranks.DEPTH)
    pg = [lexical.rankings(arm, sql, ranks.DEPTH) for arm in arms]
    sizes = [verified_sizes(arm) for arm in arms]
    semantic: list[Rows] = []
    usage = dense.compare_dense(
        arms, questions, live=True, hybrid_rows=semantic, parser_owners=owners, parser_trial="b22o2"
    )
    strict = [
        layout_recording(
            label, arm, questions, counts, [([], 0.0) for _ in questions], words, vectors
        )
        for label, arm, counts, words, vectors in zip(ARMS, arms, sizes, pg, semantic, strict=True)
    ]

    def rematch(transform: Callable[[str], str]) -> list[ranks.Layout]:
        return [
            diagnostic(layout, questions, arm, transform)
            for layout, arm in zip(strict, arms, strict=True)
        ]

    data = Trial(
        digest=digest,
        usage=usage,
        fallback=fallback,
        strict=strict,
        loose=rematch(compact),
        numeric_guard=rematch(numeric_key),
    )
    checksum = sha256(data.model_dump_json().encode()).hexdigest()
    publish(OUTPUT, Recording(checksum=checksum, trial=data).model_dump_json().encode())
    return summary(data)


def replay(digest: str) -> dict[str, Any]:
    recording = Recording.model_validate_json(read(OUTPUT))
    data = recording.trial
    if sha256(data.model_dump_json().encode()).hexdigest() != recording.checksum:
        raise ValueError("damaged recording")
    if data.digest != digest:
        raise ValueError("wrong recording")
    return summary(data)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("digest")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--replay", action="store_true")
    group.add_argument("--restart-approved-220000", action="store_true")
    args = parser.parse_args()
    if args.replay:
        report = replay(args.digest)
    else:
        records, questions = pdf_layout_trial.load(args.digest)
        report = compare(records, questions, args.digest, live=args.restart_approved_220000)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    try:
        main()
    except dense.TrialStoppedError as e:
        sys.exit(f"Stopped ({e}). No automatic retry.")
    except Exception as e:
        sys.exit(f"Stopped ({type(e).__name__}). No automatic retry.")
