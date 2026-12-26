"""Audit the A.13.9 pair locally. Only the explicit live option can invoke Luna."""

import argparse
import json
import os
from collections import Counter
from hashlib import sha256
from traceback import extract_tb
from typing import Any

from scripts import compare_pdf_calls as calls
from scripts import compare_pdf_packed as packed
from scripts import compare_pdf_recheck as prior
from scripts import pdf_call_probe as probe
from scripts import pdf_diagnostics as audit
from scripts import pdf_hybrid_replay as ranks
from scripts import pdf_stability_probe as stability
from scripts.compare_pdf_hybrid import check_destination
from scripts.pdf_comparison_corpus import Question, cohort
from scripts.pdf_product_probe import Hit
from scripts.score_portfolio_retrieval import EvidencePassage, matches_target, normalized

REPORT = calls.REPORT.with_name("review-a139.jsonl")


def inputs() -> tuple[Question, bytes, dict[str, int]]:
    (q,) = [q for q in cohort()[1] if q.key == probe.KEY]
    data = json.loads(audit.read(calls.REPORT))
    pools = audit.POOLS.validate_json(json.dumps(data["pools"]))
    if (
        data["result"]["policy"] != calls.POLICY
        or tuple(pools) != probe.ARMS
        or data["ranks"] != sha256(audit.read(ranks.PDF_CACHE)).hexdigest()
        or data["digest"] != sha256(audit.POOLS.dump_json(pools)).hexdigest()
    ):
        raise ValueError("input drift")
    targets: dict[str, int] = {}
    for name in probe.ARMS:
        (position,) = data["result"][name]["changed_cases"][probe.KEY]["after"]
        if type(position) is not int or not 1 <= position <= len(pools[name]):
            raise ValueError("missing target")
        targets[name] = position - 1
    return (
        q,
        stability.POOLS.dump_json(
            {k: stability.Pool(question=q.case.question, hits=h) for k, h in pools.items()}
        ),
        targets,
    )


def check_context(
    row: audit.Row, selected: list[Hit], target: Hit, marker: EvidencePassage
) -> dict[str, Any]:
    by_block = {str(h.blocks[0]): h for h in selected}
    targets: list[tuple[str, int, int]] = []
    for location, source in zip(row["locators"], row["context"]["sources"], strict=True):
        first = location["block"]
        h = by_block.pop(first)
        body = "".join(u["before"] + u["text"] for u in source["units"]) + source["after"]
        if (
            str(h.version) != location["version"]
            or h.page != location["page"]
            or [str(b) for b in h.blocks] != [m["block"] for m in row["members"][first]]
            or sha256(body.encode()).hexdigest() != h.digest
        ):
            raise ValueError("unexpected context")
        if h == target:
            for member in row["members"][first]:
                start = member["offset"]
                end = start + member["length"]
                if matches_target(marker, h.page, normalized(body[start:end])):
                    targets.append((location["candidate"], start, end))
            if not targets:
                raise ValueError("target marker missing")
    # Accepted statements are recorded by text. Partial acceptance of duplicate
    # wording cannot identify which proposed references survived validation.
    statements = row["proposal"]["statements"]
    proposed = Counter(statement["text"] for statement in statements)
    accepted: Counter[str] = Counter(row["accepted"])
    if any(proposed[text] != count for text, count in accepted.items()):
        raise ValueError("ambiguous acceptance")
    cited = [
        ref
        for statement in statements
        if statement["text"] in accepted
        for ref in statement["evidence"]
        if any(
            ref["retrieval_candidate_id"] == candidate
            and start <= ref["start_character"] < ref["end_character"] <= end
            for candidate, start, end in targets
        )
    ]
    return dict(
        in_context=bool(targets),
        accepted=len(row["accepted"]),
        target_citations=len(cited),
        quotes_with_marker=sum(
            matches_target(marker, target.page, normalized(ref["exact_text"])) for ref in cited
        ),
    )


def summary(
    rows: list[audit.Row], q: Question, raw: bytes, targets: dict[str, int]
) -> dict[str, Any]:
    _, pools = probe.pair(raw)
    head, first, second, left, right, end = rows
    if (
        head["status"] != "ready"
        or head["version"] != probe.VERSION
        or head["minimum_score"] != 1
        or head["generation"] != prior.GENERATION
        or head["validation"] != prior.VALIDATION
        or end["status"] != "complete"
        or not 1 <= head["groups"] <= end["calls"] <= probe.MAX_CALLS
        or end["calls"] - head["groups"] > 4
        or not 0 <= end["booked_micro_usd"] <= probe.CAP
    ):
        raise ValueError("invalid trial")
    result = dict(end, activation="blocked")
    cost = 0
    target = q.case.context_targets[0].passages[0]
    for name, rank, answer in zip(probe.ARMS, (first, second), (left, right), strict=True):
        hits = pools[name].hits
        grades, kept = rank["grades"], rank["kept"]
        if (
            rank["status"] != "ranking"
            or rank["layout"] != name
            or len(grades) != len(hits)
            or any(type(v) is not int or v not in range(4) for v in grades)
            or len(kept) > 8
            or len(set(kept)) != len(kept)
            or any(type(i) is not int or not 0 <= i < len(hits) or grades[i] < 1 for i in kept)
            or rank["cost"] < 0
        ):
            raise ValueError("invalid selection")
        cost += rank["cost"]
        idx = targets[name]
        if hits[idx].version != q.aliases[target.source] or hits[idx].page not in target.pages:
            raise ValueError("wrong target")
        info = dict(
            fusion_rank=idx + 1,
            score=grades[idx],
            selection_rank=kept.index(idx) + 1 if idx in kept else None,
        )
        if answer["status"] == "case":
            row = answer["result"]
            if row["layout"] != name or row["key"] != q.key or row["cost_micro_usd"] < 0:
                raise ValueError("wrong answer")
            cost += row["cost_micro_usd"]
            count, markers = packed.audit_answer(row, q)
            info.update(exact_references=count, context_markers=markers)
            info.update(check_context(row, [hits[i] for i in kept], hits[idx], target))
        elif kept or answer["status"] != "abstention" or answer["layout"] != name:
            raise ValueError("incomplete")
        result[name] = info
    if cost != end["booked_micro_usd"]:
        raise ValueError("cost mismatch")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--live-approved-150000", action="store_true")
    args = parser.parse_args()
    if os.environ.get("CI"):
        parser.error("local only")
    q, raw, targets = inputs()
    probe.pair(raw)
    if args.live_approved_150000:
        check_destination(REPORT)
        rows = packed.run_probe(raw, "call-live", REPORT)
    else:
        rows = [json.loads(line) for line in audit.read(REPORT).splitlines()]
    print(json.dumps(summary(rows, q, raw, targets), indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        frame = extract_tb(error.__traceback__)[-1]
        raise SystemExit(
            f"Stopped ({type(error).__name__}, {frame.name}, line {frame.lineno}). Do not repeat."
        ) from None
