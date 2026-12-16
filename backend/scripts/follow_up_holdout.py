"""Offline-only P2.5 holdout. Estimate routing through the real gates with a fixed mock."""

import asyncio
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime

from scripts import follow_up_benchmark as bench

DIGEST = "cba3dcb468ea28f982ec94e752506f966a317df50d54b1cff211092ada369c12"
VERSION = "p2.5-d1.4f-holdout-v1"


def dataset() -> bench.Dataset:
    data = bench.load_dataset(bench.DATASET_PATH.with_name("holdout.jsonl"))
    if data.sha256 != DIGEST:
        raise ValueError("holdout digest changed")
    return replace(data, version=VERSION)


async def dry_route(context: bench.TurnContext) -> bench.VariantResult:
    """Isolate each routing decision. Never construct a real provider or open a live ledger."""

    from scripts import follow_up_live as live

    async def clarify(prompt: str, payload: str) -> tuple[live.Proposal, bench.Usage]:
        return live.Proposal(decision="clarify", question=None), bench.Usage(0, 0, 0, True)

    with closing(sqlite3.connect(":memory:")) as db:
        result = await live.Trial(db, clarify, DIGEST, verbose=False).resolve("D-prime", context)
    return replace(result, mock_calls=result.provider_calls, provider_calls=0, usage=None)


def main() -> None:
    data = dataset()
    variants = [bench.VARIANTS[k] for k in ("A", "B", "C")]
    variants.append(
        bench.Variant("C+", "Local topic shortcut, D-prime adapter always clarifies", dry_route)
    )
    created = datetime.now(UTC)
    records = asyncio.run(bench.run_benchmark(data, variants))
    root = bench.DEFAULT_OUTPUT_ROOT / f"holdout-{created:%Y%m%dT%H%M%S%fZ}-{DIGEST[:8]}"
    results, report = bench.write_results(root, data, variants, records, created)
    print(results, report, sep="\n")


if __name__ == "__main__":
    main()
