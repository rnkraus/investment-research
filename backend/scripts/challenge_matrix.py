"""Collect unlabelled challenge passages only, with one journal per search mode."""

import argparse
import csv
import json
import os
import subprocess
import traceback
from datetime import UTC, datetime
from pathlib import Path

from investment_research.bootstrap import build_api_container
from investment_research.rag_settings import load_rag_settings
from investment_research.settings import ApiSettings, load_api_settings
from scripts.evaluation_profiles import (
    DEFAULT_PROFILE,
    REPOSITORY_ROOT,
    EvaluationProfile,
    ResolvedEvaluationProfile,
    effective_rag_settings,
)
from scripts.evaluation_workflow import docker_command
from scripts.portfolio_live_runtime import (
    budget_for,
    composition_for,
    inventory,
    inventory_digest,
    sources_for,
)
from scripts.run_portfolio_evaluation import collect_case, preview
from scripts.score_portfolio_retrieval import Case, Catalog

MODES = {
    "weighted": ("weighted_or", "off", "none", "0.05"),
    "websearch": ("websearch", "off", "none", "0.05"),
    "always": ("weighted_or", "always", "none", "0.30"),
    "auto": ("weighted_or", "auto", "none", "0.30"),
    "luna": ("weighted_or", "off", "luna", "0.80"),
    "always-luna": ("weighted_or", "always", "luna", "0.80"),
}


def plans(*, pointwise: bool = False) -> list[ResolvedEvaluationProfile]:
    path = REPOSITORY_ROOT / "eval/retrieval-challenge-v1.csv"
    with path.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    if [r["id"] for r in rows] != [f"C{i:02}" for i in range(1, 51)] or len(
        {r["question"].strip().casefold() for r in rows}
    ) != 50:
        raise ValueError("expected 50 distinct challenge questions")
    cases = tuple(
        Case(id="A" + r["id"][1:], question=r["question"], kind="answer", expected="Unscored")
        for r in rows
    )
    catalog = Catalog(version=1, sources={}, cases=cases)
    config = REPOSITORY_ROOT / "config/rag.toml"
    base = load_rag_settings(config)
    result = []
    modes = {"pointwise": MODES["luna"]} if pointwise else MODES
    for name, (strategy, decomposition, rerank, cap) in modes.items():
        profile = EvaluationProfile.model_validate(
            {
                "name": name,
                "catalog": "eval/retrieval-challenge-v1.csv",
                "mode": "retrieval_live",
                "scope": "whole_archive",
                "retrieval": {
                    "lexical_strategy": strategy,
                    "query_decomposition_mode": decomposition,
                    "chunk_limit": 8,
                    "character_limit": 24000,
                },
                "models": {"answer": "gpt-6.2-sol", "evidence_check": "gpt-6.2-sol"},
                "reranking": {"strategy": rerank},
                "budget": {"max_spend_usd": cap, "max_provider_calls": 300 if pointwise else 250},
            }
        )
        plan = ResolvedEvaluationProfile(
            profile,
            profile.model_dump_json().encode(),
            catalog,
            catalog.model_dump_json().encode(),
            cases,
            effective_rag_settings(profile, base),
            config.read_bytes(),
        )
        if profile.mode != "retrieval_live" or preview(plan)["generates_answers"]:
            raise ValueError("retrieval only")
        result.append(plan)
    return result


def collect_matrix(batch: list[ResolvedEvaluationProfile]) -> None:
    settings = load_api_settings(env_file=None)
    if (
        settings.environment != "development"
        or settings.query_providers is None
        or settings.research_profile != "m1-5-citable-units"
    ):
        raise ValueError("requires live local development stack")
    folder = (
        REPOSITORY_ROOT
        / "outputs/challenge-runs"
        / datetime.now(UTC).strftime("retrieval-%Y%m%dT%H%M%SZ")
    )
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    print(folder.name, flush=True)
    frozen = None
    for plan in batch:
        if plan.profile.mode != "retrieval_live":
            raise ValueError("refusing generation")
        budget = budget_for(plan)
        app = build_api_container(
            ApiSettings.model_validate(
                settings.model_dump() | {"rag": plan.rag, "local_model_failure_output": False}
            ),
            options=composition_for(plan, budget),
        )
        try:
            context = app.identity_context_provider.resolve()
            initial = inventory(app, context)
            if frozen is None:
                frozen = inventory_digest(initial)
            sources = sources_for(plan, initial)
            name = plan.profile.name
            with (folder / f"{name}.jsonl").open("x", encoding="utf-8") as out:
                print(
                    json.dumps(
                        {
                            "plan": preview(plan),
                            "inventory": frozen,
                            "sources": [s.model_dump(mode="json") for s in sources],
                        }
                    ),
                    file=out,
                    flush=True,
                )
                for case in plan.cases:
                    key = "C" + case.id[1:]
                    print(name, key, "starting", flush=True)
                    if inventory_digest(inventory(app, context)) != frozen:
                        raise SystemExit("Archive inventory changed before retrieval")
                    budget.begin_case(case.id, 1, None)
                    row, record = collect_case(
                        app,
                        plan,
                        sources,
                        case,
                        1,
                        include_passages=True,
                        diagnose_failure=True,
                        pointwise=name == "pointwise",
                    )
                    if row is None:
                        for attempt in budget.attempts:
                            if attempt.get("case") == case.id:
                                print(attempt["role"], attempt["state"], flush=True)
                        raise SystemExit(f"Retrieval failed: {record.get('failure_types')}")
                    if row.candidate_passages is None:
                        raise SystemExit("Candidate diagnostics unavailable")
                    print(
                        json.dumps(
                            {
                                "id": key,
                                "elapsed_ms": record["elapsed_ms"],
                                "usage": budget.current_usage().model_dump(mode="json"),
                                "selection": row.model_dump(
                                    mode="json", exclude={"case", "candidate_evidence_ranks"}
                                ),
                            }
                        ),
                        file=out,
                        flush=True,
                    )
                    print(name, key, len(row.candidate_passages), len(row.selected), flush=True)
                if inventory_digest(inventory(app, context)) != frozen:
                    raise ValueError("archive changed")
                print('{"completed":true}', file=out, flush=True)
        finally:
            app.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--confirm-public-synthetic", action="store_true")
    parser.add_argument(
        "--pointwise", action="store_true", help="Run only the pointwise Luna profile"
    )
    args = parser.parse_args()
    batch = plans(pointwise=args.pointwise)
    if not args.execute:
        for plan in batch:
            print(plan.profile.name, preview(plan)["new_research_requests"], plan.profile.mode)
        return
    if not args.confirm_public_synthetic:
        parser.error("requires reviewed public or synthetic archive")
    if Path("/evaluation") == REPOSITORY_ROOT:
        os.umask(0o077)
        try:
            collect_matrix(batch)
        except Exception as error:
            frame = traceback.extract_tb(error.__traceback__)[-1]
            raise SystemExit(
                f"{type(error).__name__} in {Path(frame.filename).name}:{frame.lineno}"
            ) from None
    else:
        command = docker_command(DEFAULT_PROFILE, "outputs/challenge-runs", ())
        command = command[: command.index("scripts.run_portfolio_evaluation")]
        index = command.index("run") + 1
        command[index:index] = ["--no-tty", "--interactive=false"]
        # Use the working tree's reranker even when the API image predates pointwise.
        command[index:index] = [
            "--volume",
            f"{REPOSITORY_ROOT / 'backend/src'}:/evaluation/backend/src:ro",
            "--env",
            "PYTHONPATH=/evaluation/backend/src",
        ]
        subprocess.run(
            [
                *command,
                "scripts.challenge_matrix",
                "--execute",
                "--confirm-public-synthetic",
                *(["--pointwise"] if args.pointwise else []),
            ],
            cwd=REPOSITORY_ROOT,
            stdin=subprocess.DEVNULL,
            check=True,
        )


if __name__ == "__main__":
    main()
