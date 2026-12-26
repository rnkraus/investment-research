"""Reconstruct the twelve frozen A.9 pairs. Only the explicit live flag can spend."""

import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path
from statistics import median
from tempfile import NamedTemporaryFile
from uuid import uuid4

from investment_research.modules.evidence.contracts import BoundCandidate
from investment_research.modules.research.citable_unit_contracts import M1_5_CITABLE_UNIT_LIMIT
from investment_research.modules.research.member_citations import build_member_catalog
from investment_research.modules.search.contracts import (
    M1_CONTEXT_CHARACTER_LIMIT,
    M1_CONTEXT_CHUNK_LIMIT,
)
from scripts import compare_pdf_dense as dense
from scripts import pdf_answer_probe as probe
from scripts import pdf_hybrid_replay as replay
from scripts.compare_pdf_chunking import candidates
from scripts.compare_pdf_hybrid import (
    check_destination,
    check_snapshot,
    preview_candidates,
    verified_sizes,
)
from scripts.pdf_comparison_corpus import SCOPE, cohort, fingerprint, paired_cohort, read_archive

CACHE = replay.ROOT / "local-docs" / "pdf-pointwise-a96" / "rankings.json"


def anchors(selected: list[BoundCandidate], counts: list[int]) -> list[probe.Anchor]:
    catalog = build_member_catalog(SCOPE, uuid4(), uuid4(), tuple(selected))
    if len(catalog.units) != sum(counts[: len(catalog.candidates)]):
        raise ValueError("unit drift")
    sources = {
        chunk.source.retrieval_candidate_id: (rank, chunk)
        for rank, chunk in enumerate(catalog.candidates, 1)
    }
    refs = []
    for unit in catalog.units:
        (ref,) = catalog.resolve((unit.id,))
        rank, candidate = sources[ref.retrieval_candidate_id]
        block = candidate.members[unit.member_ordinal].block
        refs.append(
            probe.Anchor(
                chunk=rank,
                block=ref.structure_block_id,
                version=ref.document_version_id,
                run=block.processing_run_id,
                start=ref.start_character,
                end=ref.end_character,
                sha256=ref.text_sha256,
            )
        )
    return refs


def passage(chunk: BoundCandidate, size: replay.Size) -> probe.Passage:
    body = chunk.source.text
    if len(body) != size.characters:
        raise ValueError("pool size drift")
    return probe.Passage(
        document=chunk.source.document_id,
        page=chunk.source.page_number,
        separators="".join(body[m.start - 1] for m in chunk.members[1:]),
        digest=hashlib.sha256(body.encode()).hexdigest(),
        refs=anchors([chunk], [size.units]),
    )


def arm(
    layout: replay.Layout,
    chunks: list[BoundCandidate],
    key: str,
    question: str,
    *,
    pointwise: bool = False,
    lexical: list[int] | None = None,
) -> probe.Arm:
    case = next(case for case in layout.cases if case.key == key)
    sizes = layout.sizes
    if lexical is not None:
        if (
            len(lexical) != len(case.postgres)
            or len(set(lexical)) != len(lexical)
            or any(idx < 0 or idx >= len(chunks) for idx in lexical)
        ):
            raise ValueError("invalid supplemental lane")
        case = case.model_copy(update={"postgres": lexical})
        # A report search can introduce chunks outside every recorded top-20 list.
        missing = [idx for idx in lexical if idx not in sizes]
        verified = verified_sizes([chunks[idx] for idx in missing])
        sizes = {**sizes, **dict(zip(missing, verified, strict=True))}
    ranked = replay.merge(case, replay.VARIANTS["postgres+dense"], replay.DEPTH)
    remaining = M1_CONTEXT_CHARACTER_LIMIT
    selected = []
    for idx in ranked[:M1_CONTEXT_CHUNK_LIMIT]:
        chunk = chunks[idx]
        if len(chunk.source.text) != sizes[idx].characters:
            raise ValueError("chunk drift")
        remaining -= len(chunk.source.text)
        if remaining < 0:
            break
        selected.append(chunk)
    pool = [passage(chunks[i], sizes[i]) for i in ranked] if pointwise else []
    refs = anchors(selected, [sizes[i].units for i in ranked])
    return probe.Arm(key=key, question=question, refs=refs, pool=pool)


def prepare(*, pointwise: bool = False, pdf_only: bool = False) -> probe.Trial:
    data = replay.load(replay.PDF_CACHE if pdf_only else replay.CACHE)
    check_snapshot(data, pdf_only=pdf_only)
    versions, questions = cohort()
    if (
        hashlib.sha256("".join(q.case.model_dump_json() for q in questions).encode()).hexdigest()
        != dense.QUESTIONS
    ):
        raise ValueError("question drift")
    docs = read_archive(paired_cohort(versions, questions))
    if fingerprint(docs) != dense.CORPUS:
        raise ValueError("archive drift")
    prompts = {q.key: q.case.question for q in questions}
    arms: list[probe.Arm] = []
    for preview, layout in ((False, data.baseline), (True, data.preview)):
        chunks = (
            preview_candidates(docs, pdf_only=pdf_only)
            if preview
            else [c for doc in docs for c in candidates(doc, False)]
        )
        if len(chunks) != ((3080 if pdf_only else 3050) if preview else 10957):
            raise ValueError("layout drift")
        arms.extend(
            arm(layout, chunks, key, prompts[key], pointwise=pointwise) for key in probe.KEYS
        )
    return probe.Trial(workspace=SCOPE, arms=arms)


def summary(report: probe.Report) -> dict[str, object]:
    result = report.model_dump(exclude={"results", "rankings"})
    if report.pointwise:
        if not 24 <= report.planned_groups <= 96 or len(report.rankings) != len(report.results):
            raise ValueError("incomplete pointwise report")
    elif (
        report.planned_groups
        or report.rankings
        or report.calls > 48
        or report.reserved_ceiling_micro_usd > probe.CAP
    ):
        raise ValueError("unexpected ranking")
    if not report.live:
        if report.results or report.calls or report.booked_micro_usd:
            raise ValueError("unexpected preflight activity")
        return result
    expected = {(layout, key) for layout in ("baseline", "preview") for key in probe.KEYS}
    if {
        (r.layout, r.key) for r in report.results
    } != expected or report.calls != report.planned_groups + sum(
        1 + bool(r.claims) for r in report.results
    ):
        raise ValueError("incomplete trial")
    for layout in ("baseline", "preview"):
        rows = [r for r in report.results if r.layout == layout]
        result[layout] = {
            "answered": sum(bool(r.claims) for r in rows),
            "abstentions": [r.key for r in rows if not r.claims],
            "claims": sum(r.claims for r in rows),
            "citations": sum(r.citations for r in rows),
            "unsupported": sum(r.unsupported for r in rows),
            "numeric_claims": sum(r.numeric_claims for r in rows),
            "numeric_errors": sum(r.numeric_errors for r in rows),
            "median_ms": median(r.elapsed_ms for r in rows),
            "unsupported_by_case": {r.key: r.unsupported for r in rows if r.unsupported},
            "numeric_errors_by_case": {r.key: r.numeric_errors for r in rows if r.numeric_errors},
        }
    return result


def pool_digest() -> str:
    return hashlib.sha256(replay.CACHE.read_bytes()).hexdigest()


def changes(report: probe.Report, data: replay.Snapshot) -> dict[str, object]:
    """Compare exact retained target markers before and after the recorded grades."""
    result: dict[str, object] = {}
    for layout, label in ((data.baseline, "baseline"), (data.preview, "preview")):
        gained: list[str] = []
        lost: list[str] = []
        before = after = targets = 0
        for row, rank in zip(report.results, report.rankings, strict=True):
            if row.layout != label:
                continue
            case = next(c for c in layout.cases if c.key == row.key)
            order = replay.merge(case, replay.VARIANTS["postgres+dense"], replay.DEPTH)
            if len(rank.grades) != len(order) or any(not 0 <= g <= 3 for g in rank.grades):
                raise ValueError("invalid grades")
            original: set[int] = set()
            remaining, units = M1_CONTEXT_CHARACTER_LIMIT, M1_5_CITABLE_UNIT_LIMIT
            for idx in order[:M1_CONTEXT_CHUNK_LIMIT]:
                remaining -= layout.sizes[idx].characters
                units -= layout.sizes[idx].units
                if remaining < 0 or units < 0:
                    break
                original.add(idx)
            kept: list[int] = []
            remaining, units = M1_CONTEXT_CHARACTER_LIMIT, M1_5_CITABLE_UNIT_LIMIT
            for pos in sorted(range(len(order)), key=lambda i: -rank.grades[i]):
                size = layout.sizes[order[pos]]
                if size.characters > remaining:
                    continue
                if size.units > units:
                    break
                remaining -= size.characters
                units -= size.units
                kept.append(pos)
                if len(kept) == M1_CONTEXT_CHUNK_LIMIT:
                    break
            if rank.kept != kept:
                raise ValueError("selection drift")
            final = {order[i] for i in kept}
            for number, matches in enumerate(case.matches, 1):
                old = bool(original.intersection(matches))
                new = bool(final.intersection(matches))
                targets += 1
                before += old
                after += new
                if old != new:
                    (gained if new else lost).append(f"{row.key}.{number}")
        ranks = [
            rank
            for row, rank in zip(report.results, report.rankings, strict=True)
            if row.layout == label
        ]
        if ranks:
            result[label] = dict(
                targets=targets,
                before=before,
                after=after,
                gained=gained,
                lost=lost,
                graded=sum(len(r.grades) for r in ranks),
                median_ranking_ms=median(r.elapsed_ms for r in ranks),
            )
    return result


class Recording(probe.Strict):
    source_sha256: str
    version: str
    report: probe.Report


def save(path: Path, record: Recording) -> None:
    with NamedTemporaryFile(dir=path.parent) as tmp:
        tmp.write(record.model_dump_json().encode())
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, path)


def replay_result(record: Recording) -> dict[str, object]:
    if (
        record.version != probe.POINTWISE_VERSION
        or record.source_sha256 != pool_digest()
        or not record.report.live
        or not record.report.pointwise
    ):
        raise ValueError("wrong recording")
    data = replay.load(replay.CACHE)
    check_snapshot(data)
    return summary(record.report) | {"retained": changes(record.report, data)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live-approved-500000", action="store_true")
    mode.add_argument("--pointwise", action="store_true", help="Free A.9.6 preflight")
    mode.add_argument("--pointwise-live-approved-1040000", action="store_true")
    mode.add_argument("--pointwise-replay", action="store_true")
    args = parser.parse_args()
    if os.environ.get("CI"):
        raise SystemExit("Local trial only")
    pointwise = args.pointwise or args.pointwise_live_approved_1040000
    live = args.live_approved_500000 or args.pointwise_live_approved_1040000
    action = (
        ("pointwise-live" if live else "pointwise") if pointwise else ("live" if live else "check")
    )
    stage = "recording"
    try:
        if args.pointwise_replay:
            if CACHE.resolve() != CACHE or CACHE.stat().st_size > 100_000:
                raise ValueError("invalid recording")
            print(
                json.dumps(
                    replay_result(Recording.model_validate_json(CACHE.read_bytes())), indent=2
                )
            )
            return
        if pointwise:
            check_destination(CACHE)
        digest = pool_digest() if pointwise else ""
        stage = "api_lookup"
        container = dense.running_container("api")
        stage = "archive_and_ranks"
        trial = prepare(pointwise=pointwise)
        payload = trial.model_dump_json().encode()
        if len(payload) >= 16_000_000 or (pointwise and digest != pool_digest()):
            raise ValueError("invalid input")
        stage = "api_preflight"
        result = subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                container,
                "/app/.venv/bin/python",
                "-u",
                "-c",
                Path(probe.__file__).read_text(),
                action,
            ],
            input=payload,
            capture_output=True,
            timeout=5700 if pointwise else 3300,
        )
        if result.returncode:
            # Only the probe's fixed categories may leave the private pipe.
            code = result.stdout.strip().decode("ascii", "ignore")
            stage = code if code in probe.STAGES else dense.startup_failure(result)
            raise ValueError("probe stopped")
        stage = "report"
        report = probe.Report.model_validate_json(result.stdout)
        if report.live != live or report.pointwise != pointwise:
            raise ValueError("mode mismatch")
        output = summary(report)
        if live and pointwise:
            stage = "save"
            recording = Recording(
                source_sha256=digest, version=probe.POINTWISE_VERSION, report=report
            )
            save(CACHE, recording)
            stage = "replay"
            output = replay_result(recording)
        print(json.dumps(output, indent=2))
    except Exception:
        if not live:
            raise SystemExit(f"A.9 preflight stopped at {stage}. No provider calls.") from None
        raise SystemExit(f"A.9 stopped at {stage}. Do not repeat a live attempt.") from None


if __name__ == "__main__":
    main()
