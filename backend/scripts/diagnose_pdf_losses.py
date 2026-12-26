"""A.13.6. Explain two frozen retrieval losses without requesting embeddings or grades."""

import argparse
import json
import math
import os
from dataclasses import dataclass
from hashlib import sha256
from typing import Any
from uuid import UUID

from investment_research.modules.evidence.contracts import BoundCandidate
from investment_research.modules.research.luna_reranking import _groups
from investment_research.modules.search.contracts import SelectedRetrievalCandidate
from investment_research.modules.search.domain import RetrievalOrigin
from scripts import pdf_diagnostics as audit
from scripts import pdf_hybrid_replay as ranks
from scripts import pdf_weighted_or as pg
from scripts.compare_pdf_chunking import bm25, candidates, hit
from scripts.compare_pdf_hybrid import check_destination, check_snapshot, preview_candidates
from scripts.pdf_comparison_corpus import (
    Question,
    _execute,
    cohort,
    fingerprint,
    paired_cohort,
    read_archive,
)
from scripts.pdf_product_probe import Hit

REPORT = audit.REPORT.with_name("losses-a136.json")
CASES = ("2A70", "1A57")


def exhaustive_sql(statement: str) -> str:
    """Only expand the fixed offline benchmark query over pg_temp.chunks."""
    limit = f" LIMIT {ranks.DEPTH})"
    if statement.count(limit) != 1 or "scoped_lexeme_matches" not in statement:
        raise ValueError("unexpected weighted OR SQL")
    full = statement.replace(limit, " LIMIT ALL)")
    return f"""SELECT jsonb_agg(jsonb_build_array(id, raw_score) ORDER BY raw_score DESC, id)
        FROM ({full}) AS ranked;"""


def scores(chunks: list[BoundCandidate], statements: list[str]) -> list[dict[int, float]]:
    sql = pg.temporary_layout_sql(chunks) + "\n".join(map(exhaustive_sql, statements))
    lines = _execute(sql + "\nROLLBACK;").splitlines()
    if len(lines) != len(statements):
        raise ValueError("missing ranks")
    results = []
    for line in lines:
        ordered: dict[int, float] = {}
        for idx, score in json.loads(line):
            if (
                type(idx) is not int
                or not 0 <= idx < len(chunks)
                or idx in ordered
                or not math.isfinite(score)
                or score < 0
            ):
                raise ValueError("invalid score")
            ordered[idx] = score
        if sorted(ordered, key=lambda i: (-ordered[i], i)) != list(ordered):
            raise ValueError("unstable ranks")
        results.append(ordered)
    return results


@dataclass(frozen=True)
class Group:
    number: int
    position: int
    size: int
    payload_digest: bytes


def groups(question: str, chunks: list[BoundCandidate], pool: list[Hit]) -> list[Group]:
    """Rebuild the production pointwise transport and check every recorded member."""
    items = []
    for i, (chunk, record) in enumerate(zip(chunks, pool, strict=True), 1):
        s = chunk.source
        if (
            s.document_version_id != record.version
            or s.page_number != record.page
            or s.document_id != record.document
            or [m.block.id for m in chunk.members] != record.blocks
            or sha256(s.text.encode()).hexdigest() != record.digest
        ):
            raise ValueError("binding drift")
        items.append(
            SelectedRetrievalCandidate(
                chunk_id=s.structure_block_id,
                document_id=s.document_id,
                document_version_id=s.document_version_id,
                structure_block_id=s.structure_block_id,
                source_locator_kind=s.source_locator_kind,
                page_number=s.page_number,
                text=s.text,
                origin=RetrievalOrigin.DENSE,
                rank=i,
                selection_rank=1,
                raw_score=0.0,
            )
        )
    result: list[Group] = []
    for number, (payload, n) in enumerate(_groups(question, tuple(items)), 1):
        request = json.loads(payload)
        if request["question"] != question or len(request["passages"]) != n:
            raise ValueError("group mismatch")
        for j, passage in enumerate(request["passages"]):
            item = items[len(result)]
            if passage != {"id": j, "page": item.page_number, "text": item.text}:
                raise ValueError("changed passage")
            result.append(Group(number, j + 1, n, sha256(payload.encode()).digest()))
    if len(result) != len(items):
        raise ValueError("incomplete groups")
    return result


def position(order: list[int], idx: int) -> int | None:
    return order.index(idx) + 1 if idx in order else None


def grade_changes(left: list[Hit], right: list[Hit]) -> dict[str, int]:
    """Compare only identical passages from the same question and immutable source."""

    def key(h: Hit) -> tuple[UUID, UUID, UUID, int | None, tuple[UUID, ...], str]:
        return h.document, h.version, h.run, h.page, tuple(h.blocks), h.digest

    before = {key(h): h.grade for h in left}
    after = {key(h): h.grade for h in right}
    if len(before) != len(left) or len(after) != len(right):
        raise ValueError("duplicate passage")
    shared = before.keys() & after.keys()
    return {
        "identical": len(shared),
        "score_changed": sum(before[k] != after[k] for k in shared),
        "lost_eligibility": sum(before[k] > 0 and after[k] == 0 for k in shared),
        "gained_eligibility": sum(before[k] == 0 and after[k] > 0 for k in shared),
    }


def inspect_target(
    q: Question,
    chunks: list[BoundCandidate],
    saved: ranks.CaseRanks,
    pool: list[Hit],
    weighted: dict[int, float],
    lexical: list[int],
    original_block: UUID,
) -> tuple[dict[str, Any], BoundCandidate, Group | None]:
    # The second 1A57 target and the sole 2A70 target are the frozen loss cases.
    target = q.case.context_targets[-1]
    matches = [i for i, c in enumerate(chunks) if hit(q, target, c)]
    # Track the exact original hit even if another paragraph shares its markers.
    (idx,) = [i for i in matches if any(m.block.id == original_block for m in chunks[i].members)]
    chunk = chunks[idx]
    order = ranks.merge(saved, ranks.VARIANTS["postgres+dense"], ranks.DEPTH)
    if (
        list(weighted)[: ranks.DEPTH] != saved.postgres
        or lexical[: ranks.DEPTH] != saved.bm25
        or [i for i in matches if i in set(order + saved.bm25)] != saved.matches[-1]
    ):
        raise ValueError("recording drift")
    planned = groups(q.case.question, [chunks[i] for i in order], pool)
    group = planned[order.index(idx)] if idx in order else None
    grade = pool[order.index(idx)].grade if idx in order else None
    version = chunk.source.document_version_id
    same = [i for i in weighted if chunks[i].source.document_version_id == version]
    info = dict(
        page=chunk.source.page_number,
        chars=len(chunk.source.text),
        members=len(chunk.members),
        postgres=position(list(weighted), idx),
        postgres_hits=len(weighted),
        score=weighted.get(idx),
        tied=sum(value == weighted.get(idx) for value in weighted.values()),
        marker_hits=len(matches),
        cutoff=weighted[saved.postgres[-1]] if saved.postgres else None,
        same_version_position=position(same, idx),
        bm25=position(lexical, idx),
        dense_top20=position(saved.dense, idx),
        fusion=position(order, idx),
        grade=grade,
        group=[group.number, group.position, group.size] if group else None,
    )
    return info, chunk, group


def run() -> dict[str, object]:
    check_destination(REPORT)
    snapshot = ranks.load(ranks.PDF_CACHE)
    check_snapshot(snapshot, pdf_only=True)
    pools = audit.bound_pools()
    versions, questions = cohort()
    if (
        sha256("".join(q.case.model_dump_json() for q in questions).encode()).hexdigest()
        != snapshot.questions
    ):
        raise ValueError("question drift")
    selected = [next(q for q in questions if q.key == k) for k in CASES]
    anchors = {}
    for q in selected:
        case = next(c for c in snapshot.baseline.cases if c.key == q.key)
        order = ranks.merge(case, ranks.VARIANTS["postgres+dense"], ranks.DEPTH)
        (target_idx,) = case.matches[-1]
        (anchors[q.key],) = pools[f"{q.key}-baseline"][order.index(target_idx)].blocks
    statements, fallback = pg.prepare(selected, ranks.DEPTH)
    if fallback:
        raise ValueError("unexpected search strategy")
    for stmt in statements:
        exhaustive_sql(stmt)
    docs = read_archive(paired_cohort(versions, questions))
    if fingerprint(docs) != snapshot.corpus:
        raise ValueError("archive drift")
    output: dict[str, object] = {}
    baseline: dict[str, tuple[BoundCandidate, Group | None]] = {}
    for name, layout in (("baseline", snapshot.baseline), ("preview", snapshot.preview)):
        chunks = (
            [c for doc in docs for c in candidates(doc, False)]
            if name == "baseline"
            else preview_candidates(docs, pdf_only=True)
        )
        if len(chunks) != (10957 if name == "baseline" else 3080):
            raise ValueError("layout drift")
        for q, weighted, (lexical, _) in zip(
            selected, scores(chunks, statements), bm25(chunks, selected, len(chunks)), strict=True
        ):
            saved = next(c for c in layout.cases if c.key == q.key)
            info, chunk, group = inspect_target(
                q, chunks, saved, pools[f"{q.key}-{name}"], weighted, lexical, anchors[q.key]
            )
            output[f"{q.key}-{name}"] = info
            if name == "baseline":
                baseline[q.key] = (chunk, group)
                continue
            original, old_group = baseline[q.key]
            if len(original.members) != 1:
                raise ValueError("unexpected baseline")
            found = [m for m in chunk.members if m.block.id == original.members[0].block.id]
            if len(found) != 1 or found[0].block.text != original.source.text:
                raise ValueError("target block changed")
            start = found[0].start
            if chunk.source.text[start : start + len(original.source.text)] != original.source.text:
                raise ValueError("misaligned member")
            info.update(
                prefix_chars=start,
                suffix_chars=len(chunk.source.text) - start - len(original.source.text),
                identical_text=chunk.source.text == original.source.text,
                identical_group=(
                    group.payload_digest == old_group.payload_digest
                    if group and old_group
                    else None
                ),
            )
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--capture-local", action="store_true")
    args = parser.parse_args()
    if os.environ.get("CI"):
        parser.error("local only")
    if args.capture_local:
        audit.publish(REPORT, json.dumps(run(), indent=2).encode())
        print("Saved aggregate diagnostics without source text.")
    else:
        report = json.loads(audit.read(REPORT))
        pools = audit.bound_pools()
        for key in CASES:
            report[f"{key}-shared"] = grade_changes(
                pools[f"{key}-baseline"], pools[f"{key}-preview"]
            )
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        from traceback import extract_tb

        frame = extract_tb(error.__traceback__)[-1]
        raise SystemExit(
            f"Stopped ({type(error).__name__}, {frame.name}, line {frame.lineno})."
        ) from None
