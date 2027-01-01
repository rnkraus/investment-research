"""Paired pointwise replay on saved archive lists, without generation or new searches."""

import argparse
import csv
import fcntl
import hashlib
import json
import os
import subprocess
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO
from uuid import UUID, uuid4

from investment_research.bootstrap import ApiContainer, build_api_container
from investment_research.infrastructure.search.postgresql import PostgresLexicalSearch
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.processing.persistence import ChunkRow
from investment_research.modules.research.contracts import ResearchRetrievalInput
from investment_research.modules.research.domain import ResearchRequest
from investment_research.modules.research.luna_reranking import (
    POINTWISE_CONFIG,
    PointwiseGrades,
    _groups,
)
from investment_research.modules.research.persistence import SqlAlchemyResearchRepository
from investment_research.modules.research.retrieval import build_effective_retrieval_filters
from investment_research.modules.search.application import build_lexical_search_query
from investment_research.modules.search.contracts import SelectedRetrievalCandidate
from investment_research.settings import load_api_settings
from scripts.evaluation_profiles import DEFAULT_PROFILE
from scripts.evaluation_workflow import docker_command
from scripts.expansion_pilot import ROOT, TARGETS, fuse
from scripts.luna_panel import append

FOLDER = ROOT / "outputs/expansion-pilot"
LIMIT = 200_000
type Trial = tuple[str, str, list[dict[str, Any]]]


def trials() -> list[Trial]:
    with (ROOT / "eval/query-expansion-pilot.csv").open() as f:
        cases = list(csv.DictReader(f))
    if [r["id"] for r in cases] != list(TARGETS):
        raise ValueError("Unexpected questions")
    result = []
    for case in cases:
        key = case["id"]
        lists = []
        seen: dict[str, dict[str, Any]] = {}
        for i, col in enumerate(("original", "expansion_1", "expansion_2")):
            data = json.loads((FOLDER / f"{key}-Q{i}.json").read_text())
            if data["query"] != case[col] or not 1 <= len(data["items"]) <= 20:
                raise ValueError("Invalid recording")
            for hit in data["items"]:
                if seen.setdefault(hit["chunk_id"], hit) != hit:
                    raise ValueError("Inconsistent chunk")
            lists.append(data["items"])
        for mode, subset in [("Q0", lists[:1]), ("Q012", lists)]:
            result.append((f"{key}-{mode}", case["original"], fuse(subset)))
    return result


def candidates(pool: list[dict[str, Any]]) -> tuple[SelectedRetrievalCandidate, ...]:
    # Offline projection only. These rows have no persisted retrieval ranks.
    return tuple(
        SelectedRetrievalCandidate.model_construct(
            chunk_id=UUID(h["chunk_id"]), text=h["passage"], page_number=h["page_number"]
        )
        for h in pool
    )


def verified_results(rows: list[dict[str, Any]], plans: list[Trial]) -> dict[str, dict[str, Any]]:
    """Replay the recorded grades before reusing a completed trial."""
    pools = {key: pool for key, _, pool in plans}
    done: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = row["trial"]
        if key not in pools or key in done:
            raise ValueError("Unknown or duplicate trial")
        if "selected" not in row:
            continue
        scores = row["scores"]
        pool = pools[key]
        if set(scores) != {h["chunk_id"] for h in pool} or any(
            type(score) is not int or not 0 <= score <= 3 for score in scores.values()
        ):
            raise ValueError("Invalid recorded scores")
        selected = []
        remaining = 24000
        for hit in sorted(pool, key=lambda h: -scores[h["chunk_id"]]):
            size = len(hit["passage"])
            if size <= remaining:
                selected.append(hit["chunk_id"])
                remaining -= size
            if len(selected) == 8:
                break
        if not selected or selected != row["selected"]:
            raise ValueError("Recorded selection does not match grades and context limits")
        done[key] = row
    return done


def run(
    app: ApiContainer, out: TextIO, plans: list[Trial], *, folder: Path = FOLDER, limit: int = LIMIT
) -> None:
    ctx = app.identity_context_provider.resolve()
    service = app.retrieve_research_service
    luna = service._luna_reranker
    if luna is None or luna.grade_provider is None or luna.model != "gpt-6-luna":
        raise ValueError("Pointwise provider unavailable")
    provider = luna.grade_provider
    signature = hashlib.sha256(
        (POINTWISE_CONFIG + str(ctx.workspace_id) + json.dumps(plans, sort_keys=True)).encode()
    ).hexdigest()
    fcntl.flock(out, fcntl.LOCK_EX | fcntl.LOCK_NB)
    out.seek(0)
    rows = [json.loads(line) for line in out]
    if any(r["signature"] != signature for r in rows):
        raise ValueError("Inputs changed")
    spent = sum(r.get("reserve", 0) for r in rows)
    done = verified_results(rows, plans)
    for key, question, pool in plans:
        if key in done:
            continue
        command = ResearchRetrievalInput(question=question)
        query = build_lexical_search_query(
            query_text=question,
            filters=build_effective_retrieval_filters(command),
            lexical_config_version=service._search_profile.lexical_config_version,
            candidate_limit=20,
        )
        request = ResearchRequest(
            id=uuid4(),
            workspace_id=ctx.workspace_id,
            question=question,
            temporal_mode=command.temporal_mode,
            created_at=datetime.now(UTC),
        )
        items = candidates(pool)
        groups = _groups(question, items)
        reserve = sum(
            luna.cost_policy.cost_for(
                ProviderUsage(input_units=len(payload.encode()) + 4096, output_units=512)
            )
            for payload, _ in groups
        )
        if not groups or spent + reserve > limit:
            raise SystemExit("Group or cumulative reservation limit reached")
        with app.session_factory() as session, session.begin():
            hits = {
                h[0]: h
                for h in session.execute(
                    PostgresLexicalSearch._eligible_chunks(ctx, query).where(
                        ChunkRow.id.in_([p.chunk_id for p in items])
                    )
                )
            }
            for hit in pool:
                h = hits[UUID(hit["chunk_id"])]
                if (h[1], h[2], h[5], h[6]) != (
                    UUID(hit["document_id"]),
                    UUID(hit["document_version_id"]),
                    hit["page_number"],
                    hit["passage"],
                ):
                    raise ValueError("Canonical passage changed")
            SqlAlchemyResearchRepository(session).add_request(ctx, request)
        append(out, signature=signature, trial=key, reserve=reserve, request=str(request.id))
        spent += reserve
        records: list[PointwiseGrades] = []

        def observe(
            payload: str, count: int, log: list[PointwiseGrades] = records
        ) -> PointwiseGrades:
            grades = provider(payload, count)
            log.append(grades)
            return grades

        start = time.monotonic()
        selected = replace(luna, grade_provider=observe, pointwise_pool=None).pointwise(
            ctx, request.id, question, items, chunk_limit=8, character_limit=24000
        )
        if selected is None:
            raise SystemExit(f"{key}: fallback. No partial grades used.")
        grades = [v for record in records for v in record.scores]
        result: dict[str, Any] = dict(
            trial=key,
            signature=signature,
            request=str(request.id),
            seconds=time.monotonic() - start,
            calls=len(records),
            cost=sum(luna.cost_policy.cost_for(r.usage) for r in records),
            scores=dict(zip([h["chunk_id"] for h in pool], grades, strict=True)),
            selected=[str(p.chunk_id) for p in selected],
        )
        append(out, **result)
        done[key] = result
        print(key, len(pool), len(selected), result["cost"], "micro-USD", flush=True)
    with (folder / "pointwise-comparison.csv").open("w") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "trial",
                "pool",
                "calls",
                "micro_usd",
                "seconds",
                "selected",
                "target_selected",
                "new_vs_original_pool",
                "characters",
            ]
        )
        for key, _, pool in plans:
            result = done[key]
            picks = [h for h in pool if h["chunk_id"] in result["selected"]]
            writer.writerow(
                [
                    key,
                    len(pool),
                    result["calls"],
                    result["cost"],
                    result["seconds"],
                    len(picks),
                    sum(h["title"].startswith(TARGETS[key[:3]]) for h in picks),
                    len(set(result["selected"]) - done[key[:3] + "-Q0"]["scores"].keys()),
                    sum(len(h["passage"]) for h in picks),
                ]
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--confirm-public-synthetic", action="store_true")
    args = parser.parse_args()
    plans = trials()
    sizes = [len(_groups(q, candidates(p))) for _, q, p in plans]
    if not all(sizes):
        raise ValueError("Pool exceeds group limits")
    print(len(plans), "trials", sum(sizes), "calls, max USD", LIMIT / 1e6, flush=True)
    if not args.execute:
        return
    if not args.confirm_public_synthetic:
        parser.error("Requires reviewed public or synthetic archive")
    if Path("/evaluation") != ROOT:
        cmd = docker_command(DEFAULT_PROFILE, "outputs/challenge-runs", ())
        cmd = cmd[: cmd.index("scripts.run_portfolio_evaluation")]
        i = cmd.index("run") + 1
        cmd[i:i] = [
            "--no-tty",
            "--interactive=false",
            "--volume",
            f"{ROOT / 'backend/src'}:/evaluation/backend/src:ro",
            "--env",
            "PYTHONPATH=/evaluation/backend/src",
        ]
        subprocess.run(
            [*cmd, "scripts.expansion_pointwise", "--execute", "--confirm-public-synthetic"],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            check=True,
        )
        return
    os.umask(0o077)
    settings = load_api_settings(env_file=None)
    if settings.environment != "development" or settings.research_profile != "m1-5-citable-units":
        raise ValueError("Requires local development")
    app = build_api_container(settings)
    try:
        with (FOLDER / "pointwise.jsonl").open("a+") as out:
            run(app, out, plans)
    finally:
        app.close()


if __name__ == "__main__":
    main()
