"""Compare three with six simultaneous Luna calls when passages are graded.

Two and three groups already run at the same time, so only four groups and the six groups of a
company search can gain. Both settings take turns and use the real ranking code. Without --live, an
invented grader checks the plan: no network, no credentials, no cost. With --live, the owner spends
money, at most BUDGET. All passages are invented. Results stay in the ignored folder local-docs.
"""

import argparse
import json
import os
import random
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean, median
from tempfile import TemporaryDirectory
from threading import Lock
from time import perf_counter, sleep
from typing import Any, NamedTuple, cast
from unittest.mock import patch
from uuid import UUID

from investment_research.infrastructure.generation.openai_citable_units import (
    create_openai_citable_unit_answer_generator,
)
from investment_research.infrastructure.generation.openai_luna_reranker import OpenAILunaReranker
from investment_research.infrastructure.openai_models import RESEARCH_MODEL_PRICES
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import (
    ExecuteProviderOperationService,
    ProviderBudgetExceededError,
    ProviderCostPolicy,
    ProviderOperationAttempt,
)
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.research import luna_reranking
from investment_research.modules.research.contracts import ResearchModel
from investment_research.modules.research.luna_reranking import (
    AccountedLunaReranker,
    PointwiseGrades,
)
from investment_research.modules.search.contracts import PassageLabel, SelectedRetrievalCandidate
from investment_research.modules.search.domain import RetrievalOrigin
from scripts.evaluation_profiles import DEFAULT_PROFILE, REPOSITORY_ROOT
from scripts.evaluation_workflow import docker_command
from scripts.pdf_docling_trial import save
from scripts.pdf_ocr_trial import LOCAL
from scripts.pdf_table_answer_trial import CONTAINER_ROOT

FOLDER = LOCAL / "pointwise-concurrency"
RESULTS = FOLDER / "results.json"
MODEL = ResearchModel.LUNA_6
PRICE = RESEARCH_MODEL_PRICES[MODEL]
POLICY = ProviderCostPolicy(
    PRICE.input_micro_usd_per_million_tokens, PRICE.output_micro_usd_per_million_tokens
)
# Micro-USD for all runs together, by the prices in the application. A bill was once about 1.5
# times as high, so this keeps it below the 0.25 USD that the owner may approve.
BUDGET = 165_000
MAX_FAILURES = 2
SETTINGS = (3, 6)
GROUPS = (4, 6)
ROUNDS = 5
GROUP_SIZE = 20
PASSAGE_CHARACTERS = 2_150
# Longer than an idle connection is kept. Each search then starts like one in the application, and
# the calls of one minute stay below common rate limits.
PAUSE_SECONDS = 10
# Decided before the run.
NEEDED_SAVING_MS = 500

STARTS = ("Bel", "Cor", "Dun", "Fal", "Gar")
ENDS = ("wick", "mere", "stad", "holm")
TOPICS = (
    "The pension plan of {name} covered {a} former employees and paid {b} monthly benefits.",
    "{name} leased {a} square meters of storage and returned {b} square meters to the owner.",
    "Auditors examined {a} purchase orders and found {b} with a missing signature.",
    "The training center taught {a} technicians, of whom {b} completed the safety course.",
    "A supplier replaced {a} pumps after an inspection had counted {b} worn seals.",
    "The cafeteria project served {a} lunches a day and composted {b} kilograms of waste.",
    "{name} registered {a} trademarks and let {b} older registrations expire.",
    "The fleet drove {a} kilometers between the plants and used {b} charging stations.",
)
EVIDENCE = "Revenue of {name} for the third quarter of 2031 was ${amount} million."


class Search(NamedTuple):
    """One ranking to measure. The company name differs, so no prompt is cached."""

    name: str
    company: str
    round: int
    groups: int
    setting: int


def searches() -> list[Search]:
    """Every size in every round with both settings. The setting that goes first alternates."""
    names = iter([start + end for start in STARTS for end in ENDS])
    return [
        Search(f"{number}-{groups}-{setting}", next(names), number, groups, setting)
        for number in range(1, ROUNDS + 1)
        for position, groups in enumerate(GROUPS)
        for setting in (SETTINGS if (number + position) % 2 else SETTINGS[::-1])
    ]


def question(search: Search) -> str:
    return f"What was the revenue of {search.company} in the third quarter of 2031?"


def expected(search: Search) -> list[int]:
    """One passage per group holds the answer, at a place that depends on round and size only."""
    chance = random.Random(f"places {search.round} {search.groups}")
    return [group * GROUP_SIZE + chance.randint(1, GROUP_SIZE) for group in range(search.groups)]


def passages(search: Search) -> tuple[SelectedRetrievalCandidate, ...]:
    """Both settings of a round get the same texts except for the company name."""
    chance = random.Random(f"texts {search.round} {search.groups}")
    right = set(expected(search))
    found = []
    for rank in range(1, search.groups * GROUP_SIZE + 1):
        text = ""
        while len(text) < PASSAGE_CHARACTERS:
            line = chance.choice(TOPICS)
            a, b = chance.randint(2_000, 90_000), chance.randint(20, 1_900)
            text += line.format(name=search.company, a=f"{a:,}", b=f"{b:,}") + " "
        if rank in right:
            text = EVIDENCE.format(name=search.company, amount=400 + rank) + " " + text
        found.append(
            SelectedRetrievalCandidate(
                chunk_id=UUID(int=rank),
                document_id=UUID(int=1),
                document_version_id=UUID(int=2),
                structure_block_id=UUID(int=3),
                source_locator_kind=SourceLocatorKind.PDF_PAGE,
                page_number=rank,
                text=text.strip(),
                origin=RetrievalOrigin.LEXICAL,
                rank=rank,
                raw_score=1.0,
                selection_rank=1,
            )
        )
    return tuple(found)


class Ledger:
    """Stand in for the accounting of the application. A lost call keeps its highest cost."""

    def __init__(self, store: Path) -> None:
        self.store, self.lock = store, Lock()
        self.data: dict[str, Any] = {"spent": 0, "calls": 0, "results": {}}
        if store.exists():
            self.data = json.loads(store.read_bytes())
        self.begin()

    def begin(self) -> None:
        self.times: list[int] = []
        self.errors: list[str] = []
        self.cost = self.running = self.together = 0

    def execute(
        self,
        _context: WorkspaceContext,
        attempt: ProviderOperationAttempt,
        call: Callable[[], PointwiseGrades],
        usage: Callable[[PointwiseGrades], ProviderUsage],
        _classify: object,
    ) -> PointwiseGrades:
        reserved = attempt.cost_policy.cost_for(attempt.maximum_usage)
        with self.lock:
            if self.data["spent"] + reserved > BUDGET:
                self.errors.append("budget")
                raise ProviderBudgetExceededError
            self.data["spent"] += reserved
            self.data["calls"] += 1
            self.cost += reserved
            self.running += 1
            self.together = max(self.together, self.running)
            save(self.store, self.data)
        start = perf_counter()
        try:
            result = call()
        except Exception as error:
            with self.lock:
                self.running -= 1
                # The adapter hides the cause. Its type tells a rate limit from a slow answer.
                self.errors.append(type(error.__context__ or error).__name__)
            raise
        with self.lock:
            self.running -= 1
            self.times.append(round((perf_counter() - start) * 1000))
            used = attempt.cost_policy.cost_for(usage(result))
            self.data["spent"] += used - reserved
            self.cost += used - reserved
            save(self.store, self.data)
        return result


def measure(search: Search, grade: Callable[[str, int], PointwiseGrades], ledger: Ledger) -> None:
    """Time one ranking as the application runs it, without its database."""
    candidates = passages(search)
    labels = {
        each.chunk_id: PassageLabel(report=f"{search.company} Quarterly Report Q3 2031")
        for each in candidates
    }
    ledger.begin()
    with (
        patch.object(luna_reranking, "POINTWISE_CONCURRENCY", search.setting),
        ThreadPoolExecutor(max_workers=search.setting) as pool,
    ):
        ranker = AccountedLunaReranker(
            provider=cast(Any, None),
            executor=cast(ExecuteProviderOperationService, ledger),
            model=MODEL.value,
            cost_policy=POLICY,
            labeled_grade_provider=grade,
            pointwise_pool=pool,
        )
        start = perf_counter()
        selected = ranker.pointwise(
            WorkspaceContext(user_id=UUID(int=4), workspace_id=UUID(int=5)),
            UUID(int=6),
            question(search),
            candidates,
            minimum_score=2,
            chunk_limit=8,
            character_limit=24_000,
            company_search=search.groups > luna_reranking.MAX_GROUPS,
            labels=labels,
        )
        took = round((perf_counter() - start) * 1000)
    if "budget" in ledger.errors:
        save(ledger.store, ledger.data)
        return
    ledger.data["results"][search.name] = {
        "ms": took,
        "call_ms": sorted(ledger.times),
        "together": ledger.together,
        "cost": ledger.cost,
        "errors": ledger.errors,
        "selected": None if selected is None else [each.rank for each in selected],
    }
    save(ledger.store, ledger.data)


def run(grade: Callable[[str, int], PointwiseGrades], store: Path, pause: float) -> str:
    """Measure what is missing. A failed search counts as a result and is not repeated."""
    ledger = Ledger(store)
    failures = 0
    for search in searches():
        if search.name in ledger.data["results"]:
            continue
        measure(search, grade, ledger)
        if "budget" in ledger.errors:
            return "budget"
        failures = failures + 1 if ledger.errors else 0
        print(f"{search.name}: {ledger.data['results'][search.name]['ms']} ms", flush=True)
        if failures == MAX_FAILURES:
            return "failures"
        sleep(pause)
    return "complete"


def summary(data: dict[str, Any]) -> dict[str, Any]:
    """Compare only pairs without an error. The decision needs every search."""
    results, table, savings = data["results"], {}, []
    plan = searches()
    for groups in GROUPS:
        row: dict[str, Any] = {}
        for setting in SETTINGS:
            own = [
                (each, results[each.name])
                for each in plan
                if (each.groups, each.setting) == (groups, setting) and each.name in results
            ]
            fine = [result for _, result in own if not result["errors"]]
            row[f"{setting} at once"] = {
                "searches": len(own),
                "with errors": len(own) - len(fine),
                "median_ms": median(each["ms"] for each in fine) if fine else None,
                "slowest_ms": max((each["ms"] for each in fine), default=None),
                "median_call_ms": median(ms for each in fine for ms in each["call_ms"])
                if fine
                else None,
                "cost_micro_usd": sum(each["cost"] for _, each in own),
                "exactly the right passages": sum(
                    sorted(result["selected"] or []) == expected(each) for each, result in own
                ),
            }
        pairs = [
            [results.get(f"{number}-{groups}-{setting}") for setting in SETTINGS]
            for number in range(1, ROUNDS + 1)
        ]
        saved = [
            three["ms"] - six["ms"]
            for three, six in pairs
            if three and six and not three["errors"] and not six["errors"]
        ]
        row["saved_ms"] = saved
        savings += saved
        table[f"{groups} groups"] = row
    errors = {
        setting: sum(
            len(results[each.name]["errors"])
            for each in plan
            if each.setting == setting and each.name in results
        )
        for setting in SETTINGS
    }
    cost = {
        setting: sum(row[f"{setting} at once"]["cost_micro_usd"] for row in table.values())
        for setting in SETTINGS
    }
    right = {
        setting: sum(
            row[f"{setting} at once"]["exactly the right passages"] for row in table.values()
        )
        for setting in SETTINGS
    }
    few, many = SETTINGS
    return {
        **table,
        "decision": {
            f"saves at least {NEEDED_SAVING_MS} ms on average": bool(savings)
            and mean(savings) >= NEEDED_SAVING_MS,
            "costs the same (within 1 percent)": abs(cost[many] - cost[few]) <= cost[few] / 100,
            "no more errors": errors[many] <= errors[few],
            "selects as well": right[many] >= right[few],
        }
        if len(results) == len(plan)
        else "not complete",
        "mean_saved_ms": round(mean(savings)) if savings else None,
        "calls": data["calls"],
        "cost_usd": data["spent"] / 1_000_000,
    }


def invented_grade(payload: str, count: int) -> PointwiseGrades:
    """Find the answer by its words. Four bytes per token is a rough estimate."""
    sleep(0.02)
    found = json.loads(payload)["passages"]
    return PointwiseGrades(
        tuple(3 if each["text"].startswith("Revenue of") else 0 for each in found),
        ProviderUsage(input_units=len(payload.encode()) // 4 + 600, output_units=8 * count),
    )


def rehearse() -> dict[str, Any]:
    """Run the whole plan with invented grades to see its calls, its cost and its choices."""
    with TemporaryDirectory() as folder:
        store = Path(folder) / "results.json"
        ended = run(invented_grade, store, 0)
        data = json.loads(store.read_bytes())
    plan = {each.name: each for each in searches()}
    results = data["results"]
    if ended != "complete" or any(
        sorted(result["selected"] or []) != expected(plan[name])
        or result["together"] != min(plan[name].groups, plan[name].setting)
        for name, result in results.items()
    ):
        raise ValueError("the plan does not run as intended")
    return {
        "searches": len(results),
        "calls": data["calls"],
        "estimate_usd": round(data["spent"] / 1_000_000, 3),
        "limit_usd": BUDGET / 1_000_000,
        "model": MODEL.value,
    }


def container_command() -> list[str]:
    """Start this script where the key is available, with write access to this folder only."""
    command = docker_command(DEFAULT_PROFILE, "outputs", ())
    command = command[: command.index("scripts.run_portfolio_evaluation")]
    outputs = command.index(f"{REPOSITORY_ROOT}/outputs:/evaluation/outputs")
    del command[outputs - 1 : outputs + 1]
    start = command.index("run") + 1
    command[start:start] = [
        "--no-tty",
        "--interactive=false",
        "--volume",
        f"{FOLDER}:{CONTAINER_ROOT / FOLDER.relative_to(REPOSITORY_ROOT)}",
        "--volume",
        f"{REPOSITORY_ROOT}/backend/src:/evaluation/backend/src:ro",
        "--env",
        "PYTHONPATH=/evaluation/backend/src",
    ]
    return [*command, "scripts.pointwise_concurrency_trial", "--live"]


def ask_luna() -> str:
    """Only inside the container. The key comes from the settings of the application."""
    from investment_research.settings import load_api_settings

    settings = load_api_settings(env_file=None)
    if settings.environment != "development":
        raise ValueError("local development only")
    os.umask(0o077)
    generator = create_openai_citable_unit_answer_generator(
        api_key=settings.require_generation_provider().api_key.get_secret_value(),
        model=MODEL.value,
    )
    try:
        adapter = OpenAILunaReranker(generator.client, MODEL.value)
        return run(adapter.grade_labeled, RESULTS, PAUSE_SECONDS)
    finally:
        generator.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="call Luna, which costs money")
    options = parser.parse_args()
    if not hasattr(luna_reranking, "POINTWISE_CONCURRENCY"):
        sys.exit("This checkout grades one group after another. Update it to the parallel version.")
    if options.live and REPOSITORY_ROOT == CONTAINER_ROOT:
        print(f"Run ended: {ask_luna()}")
        return
    print(json.dumps(rehearse(), indent=1))
    if options.live:
        FOLDER.mkdir(mode=0o700, parents=True, exist_ok=True)
        subprocess.run(
            container_command(), cwd=REPOSITORY_ROOT, stdin=subprocess.DEVNULL, check=True
        )
    if RESULTS.exists():
        print(json.dumps(summary(json.loads(RESULTS.read_bytes())), indent=1))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f"Concurrency trial stopped ({type(error).__name__}). No retry.")
