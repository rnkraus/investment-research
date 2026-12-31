"""Record one fixed hybrid trial or replay the local ranking file without external calls."""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.evidence.contracts import BoundCandidate
from investment_research.modules.processing.application import M1_PROCESSING_PROFILE
from investment_research.modules.processing.preview_layout import PREVIEW_CHUNKER
from scripts import compare_pdf_dense as dense
from scripts import pdf_embedding_probe as probe
from scripts import pdf_hybrid_replay as replay
from scripts import pdf_weighted_or
from scripts.compare_pdf_chunking import Rows, bm25, candidates, hit
from scripts.compare_pdf_chunking import replay as replay_citations
from scripts.pdf_comparison_corpus import (
    Document,
    Question,
    cohort,
    fingerprint,
    paired_cohort,
    read_archive,
)


def verified_sizes(chunks: list[BoundCandidate]) -> list[replay.Size]:
    sizes = []
    for chunk in chunks:
        count, _, _ = replay_citations([chunk])
        sizes.append(replay.Size(characters=len(chunk.source.text), units=count))
    return sizes


def layout_recording(
    chunker: str,
    chunks: list[BoundCandidate],
    questions: list[Question],
    verified: list[replay.Size],
    bm: Rows,
    pg: Rows,
    semantic: Rows,
) -> replay.Layout:
    cases = []
    sizes: dict[int, replay.Size] = {}
    for q, (a, _), (b, _), (c, _) in zip(questions, bm, pg, semantic, strict=True):
        pool = sorted(set(a + b + c))
        for idx in pool:
            sizes[idx] = verified[idx]
        targets = q.case.context_targets
        cases.append(
            replay.CaseRanks(
                key=q.key,
                bm25=a,
                postgres=b,
                dense=c,
                numeric=[any(re.search(r"\d", marker) for marker in t.markers) for t in targets],
                matches=[[idx for idx in pool if hit(q, t, chunks[idx])] for t in targets],
            )
        )
    return replay.Layout(chunker=chunker, sizes=sizes, cases=cases)


def check_snapshot(data: replay.Snapshot, *, pdf_only: bool = False) -> None:
    keys = [(case.key, len(case.numeric)) for case in data.preview.cases]
    if (
        data.schema_version != ("paired-129-pdf-only-v1" if pdf_only else "paired-129-hybrid-v1")
        or data.corpus != dense.CORPUS
        or data.questions != dense.QUESTIONS
        or data.embedding != probe.PROFILE
        or data.baseline.chunker != M1_PROCESSING_PROFILE.chunker_version
        or data.preview.chunker != PREVIEW_CHUNKER
        or max(data.baseline.sizes) >= 10957
        or max(data.preview.sizes) >= (3080 if pdf_only else 3050)
        or hashlib.sha256(json.dumps(keys).encode()).hexdigest()
        != "c66befd8c041439ced1b6e8f7f08b27ead812764269281bc033ca659ba2d85a9"
    ):
        raise dense.TrialStoppedError("incompatible recorded benchmark")


def check_destination(path: Path) -> None:
    if path.resolve() != path or path.exists():
        raise dense.TrialStoppedError("unsafe or existing recording, use offline replay")
    if subprocess.run(["git", "check-ignore", "-q", "--", str(path)], cwd=replay.ROOT).returncode:
        raise dense.TrialStoppedError("rank file must be gitignored")
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent) as tmp:
        tmp.write(b"preflight")
        tmp.flush()


def preview_candidates(docs: list[Document], *, pdf_only: bool) -> list[BoundCandidate]:
    return [
        chunk
        for doc in docs
        for chunk in candidates(
            doc, not pdf_only or doc.blocks[0].source_locator_kind == SourceLocatorKind.PDF_PAGE
        )
    ]


def collect(*, pdf_only: bool = False, document_cache: bool = False) -> None:
    if os.environ.get("CI"):
        raise dense.TrialStoppedError("local execution only")
    destination = replay.PDF_CACHE if pdf_only else replay.CACHE
    check_destination(destination)
    versions, questions = cohort()
    selected = paired_cohort(versions, questions)
    docs = read_archive(selected)
    if (
        fingerprint(docs) != dense.CORPUS
        or hashlib.sha256("".join(q.case.model_dump_json() for q in questions).encode()).hexdigest()
        != dense.QUESTIONS
    ):
        raise dense.TrialStoppedError("changed cohort")
    old = [c for d in docs for c in candidates(d, False)]
    new = preview_candidates(docs, pdf_only=pdf_only)
    if (len(old), len(new)) != (10957, 3080 if pdf_only else 3050):
        raise dense.TrialStoppedError("unexpected chunk count")
    print("Ranking both lexical lanes before paid operations", file=sys.stderr, flush=True)
    statements, fallback = pdf_weighted_or.prepare(questions, replay.DEPTH)
    lexical = [
        (
            list(bm25(chunks, questions, replay.DEPTH)),
            pdf_weighted_or.rankings(chunks, statements, replay.DEPTH),
        )
        for chunks in (old, new)
    ]
    sizes = verified_sizes(old), verified_sizes(new)
    semantic: list[Rows] = []
    usage = dense.compare_dense(
        (old, new),
        questions,
        live=True,
        hybrid_rows=semantic,
        pdf_only=pdf_only,
        document_cache=document_cache,
    )
    cost = usage["provider_cost_micro_usd"]
    if type(cost) is not int:
        raise dense.TrialStoppedError("missing cost")
    data = replay.Snapshot(
        schema_version="paired-129-pdf-only-v1" if pdf_only else "paired-129-hybrid-v1",
        corpus=dense.CORPUS,
        questions=dense.QUESTIONS,
        embedding=probe.PROFILE,
        sqlite=sqlite3.sqlite_version,
        postgres="postgres-weighted-or-v1",
        fallback=fallback,
        cost_micro_usd=cost,
        baseline=layout_recording(
            M1_PROCESSING_PROFILE.chunker_version,
            old,
            questions,
            sizes[0],
            *lexical[0],
            semantic[0],
        ),
        preview=layout_recording(
            PREVIEW_CHUNKER, new, questions, sizes[1], *lexical[1], semantic[1]
        ),
    )
    check_snapshot(data, pdf_only=pdf_only)
    if fingerprint(read_archive(selected)) != dense.CORPUS:
        raise dense.TrialStoppedError("archive changed during recording")
    replay.save(destination, data)
    print("Saved " + str(destination.relative_to(replay.ROOT)), file=sys.stderr, flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--collect-approved-100000", action="store_true", help="One paid capture up to USD 0.10"
    )
    mode.add_argument(
        "--diagnose", action="store_true", help="Read A.9.4 accounting and startup status only"
    )
    mode.add_argument(
        "--collect-pdf-only-approved-100000",
        action="store_true",
        help="A.13 only, one paid capture up to USD 0.10",
    )
    mode.add_argument("--diagnose-pdf-only", action="store_true")
    mode.add_argument("--replay-pdf-only", action="store_true")
    parser.add_argument("--weights", type=int, nargs=3, metavar=("BM25", "POSTGRES", "DENSE"))
    budget = parser.add_mutually_exclusive_group()
    budget.add_argument("--depth", type=int, choices=range(1, 21))
    budget.add_argument(
        "--fixed-budget", action="store_true", help="Divide 18 slots across active lanes"
    )
    parser.add_argument(
        "--document-cache",
        action="store_true",
        help="Reuse document vectors in PostgreSQL for an approved capture",
    )
    args = parser.parse_args()
    if args.document_cache and not (
        args.collect_approved_100000 or args.collect_pdf_only_approved_100000
    ):
        parser.error("--document-cache requires an approved live capture")
    pdf_only = (
        args.collect_pdf_only_approved_100000 or args.diagnose_pdf_only or args.replay_pdf_only
    )
    if pdf_only and (args.fixed_budget or args.weights or args.depth is not None):
        parser.error("Use the configured PDF comparison strategy")
    if args.diagnose or args.diagnose_pdf_only:
        print(json.dumps(dense.diagnose(hybrid=True, pdf_only=pdf_only), indent=2))
        return
    custom = None
    if args.weights:
        a, b, c = args.weights
        if min(a, b, c) < 0 or not 1 <= max(a, b, c) <= 1000:
            parser.error("Use three integers 0..1000 with at least one positive weight")
        custom = (a, b, c)
    if args.collect_approved_100000:
        collect(document_cache=args.document_cache)
    if args.collect_pdf_only_approved_100000:
        collect(pdf_only=True, document_cache=args.document_cache)
    path = replay.PDF_CACHE if pdf_only else replay.CACHE
    if not path.is_file():
        raise dense.TrialStoppedError("no local ranking file for this comparison")
    data = replay.load(path)
    check_snapshot(data, pdf_only=pdf_only)
    if pdf_only:
        print(
            json.dumps(
                {
                    "policy": data.schema_version,
                    "activation": "blocked",
                    "recorded_cost_micro_usd": data.cost_micro_usd,
                    **{
                        name: replay.score(layout, replay.VARIANTS["postgres+dense"], replay.DEPTH)[
                            1
                        ]
                        for name, layout in (("baseline", data.baseline), ("preview", data.preview))
                    },
                },
                indent=2,
            )
        )
        return
    depth = None if args.fixed_budget else (args.depth or 10)
    print(
        json.dumps(
            {
                "policy": data.schema_version,
                "corpus": data.corpus,
                "recorded_cost_micro_usd": data.cost_micro_usd,
                "replay_cost_micro_usd": 0,
                "activation": "blocked",
                "custom_weights": custom,
                "baseline": replay.compare(data.baseline, custom, depth),
                "preview": replay.compare(data.preview, custom, depth),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    try:
        main()
    except dense.TrialStoppedError as error:
        raise SystemExit(
            f"Hybrid trial stopped ({error}). Do not repeat paid collection."
        ) from None
    except Exception as error:
        raise SystemExit(
            f"Hybrid trial stopped ({type(error).__name__}). Do not repeat paid collection."
        ) from None
