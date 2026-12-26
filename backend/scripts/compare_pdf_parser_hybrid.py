"""B.2.2f. Paired Weighted OR and exact cosine retrieval. Default to a cost preview."""

import argparse
import json
import os
import sys
from typing import Any
from uuid import UUID

from pydantic import Field, model_validator

from investment_research.modules.evidence.contracts import BoundCandidate
from scripts import compare_pdf_dense as dense
from scripts import compare_pdf_parsers as trial
from scripts import pdf_hybrid_replay as ranks
from scripts import pdf_parser_audit as review
from scripts import pdf_weighted_or as lexical
from scripts.compare_pdf_chunking import Rows, candidates, paired_results
from scripts.compare_pdf_hybrid import check_destination, layout_recording, verified_sizes
from scripts.pdf_comparison_corpus import Question
from scripts.pdf_diagnostics import publish, read

OUTPUT = review.ROOT / "rankings.json"
CAP = 170_000


class Paired(ranks.Frozen):
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    baseline: ranks.Layout
    preview: ranks.Layout
    fallback: list[str]
    usage: dict[str, Any]

    @model_validator(mode="after")
    def check_pair(self) -> Paired:
        left = [(case.key, case.numeric) for case in self.baseline.cases]
        if (
            left != [(case.key, case.numeric) for case in self.preview.cases]
            or len(left) != self.usage.get("questions")
            or not set(self.fallback) <= dict(left).keys()
            or self.baseline.chunker != "pypdf-7.4.2-m1"
            or self.preview.chunker != "pdfium-raised-v1-m1"
        ):
            raise ValueError("unpaired parser rankings")
        return self


def summary(data: Paired) -> dict[str, Any]:
    return {
        "usage": data.usage,
        "fallback_queries": len(data.fallback),
        **{
            name: paired_results(
                ranks.score(data.baseline, ranks.VARIANTS[name], ranks.DEPTH),
                ranks.score(data.preview, ranks.VARIANTS[name], ranks.DEPTH),
            )
            for name in ("postgres", "dense", "postgres+dense")
        },
    }


def chunks(records: list[review.Record], engine: str) -> list[BoundCandidate]:
    result: list[BoundCandidate] = []
    for record in records:
        source = record.source()
        if record.outputs:
            source = trial.rebuild(source, record.outputs[engine], engine)
        result.extend(candidates(source, False))
    return result


def compare(
    records: list[review.Record], questions: list[Question], digest: str, *, live: bool
) -> dict[str, Any]:
    owners: dict[UUID, UUID] = {
        r.archived[0].document_version_id: r.archived[0].processing_run_id for r in records
    }
    if len(set(owners.values())) != len(records):
        raise ValueError("ambiguous owner")
    layouts = chunks(records, "pypdf"), chunks(records, "pdfium")
    plan = dense.compare_dense(layouts, questions, live=False, hybrid_rows=[], parser_owners=owners)
    if not live:
        return plan
    if os.getenv("CI") or int(str(plan["maximum_micro_usd"])) > CAP or plan["cap_micro_usd"] != CAP:
        raise ValueError("live gate")
    check_destination(OUTPUT)
    if review.parser_versions() != {r.archived[0].processing_run_id: r.parser for r in records}:
        raise ValueError("changed active runs")
    sql, fallback = lexical.prepare(questions, ranks.DEPTH)
    pg = [lexical.rankings(arm, sql, ranks.DEPTH) for arm in layouts]
    sizes = [verified_sizes(arm) for arm in layouts]
    semantic: list[Rows] = []
    usage = dense.compare_dense(
        layouts, questions, live=True, hybrid_rows=semantic, parser_owners=owners
    )
    # This profile has no BM25 lane. Leave its slots empty in the reusable rank format.
    arms = [
        layout_recording(
            label, arm, questions, verified, [([], 0.0) for _ in questions], words, vectors
        )
        for label, arm, verified, words, vectors in zip(
            ("pypdf-7.4.2-m1", "pdfium-raised-v1-m1"), layouts, sizes, pg, semantic, strict=True
        )
    ]
    data = Paired(digest=digest, baseline=arms[0], preview=arms[1], fallback=fallback, usage=usage)
    publish(OUTPUT, data.model_dump_json().encode())
    return summary(data)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("digest")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--replay", action="store_true")
    group.add_argument("--live-approved-170000", action="store_true")
    args = parser.parse_args()
    if args.replay:
        data = Paired.model_validate_json(read(OUTPUT))
        if data.digest != args.digest:
            raise ValueError("wrong recording")
        result = summary(data)
    else:
        records, questions = review.load(args.digest)
        result = compare(records, questions, args.digest, live=args.live_approved_170000)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except dense.TrialStoppedError as error:
        sys.exit(f"Trial stopped ({error}). Do not retry.")
    except Exception as exc:
        sys.exit(f"Trial stopped ({type(exc).__name__}). Do not retry.")
