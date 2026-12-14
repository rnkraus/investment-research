"""Blind grouped grading with controls, durable reservations and a hard USD 0.50 cap."""

import argparse
import fcntl
import hashlib
import json
import os
import subprocess
import traceback
from collections import defaultdict
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, TextIO
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, create_model

from investment_research.bootstrap import ApiContainer, build_api_container
from investment_research.infrastructure.generation.openai_luna_reranker import OpenAILunaReranker
from investment_research.infrastructure.search.postgresql import PostgresLexicalSearch
from investment_research.modules.operations.application import ProviderOperationAttempt
from investment_research.modules.operations.domain import (
    ProviderOperationErrorCode,
    ProviderOperationKind,
    ProviderUsage,
)
from investment_research.modules.processing.persistence import ChunkRow
from investment_research.modules.research.contracts import ResearchRetrievalInput
from investment_research.modules.research.domain import ResearchRequest
from investment_research.modules.research.persistence import SqlAlchemyResearchRepository
from investment_research.modules.research.retrieval import build_effective_retrieval_filters
from investment_research.modules.search.application import build_lexical_search_query
from investment_research.settings import load_api_settings
from scripts.evaluation_profiles import DEFAULT_PROFILE, REPOSITORY_ROOT
from scripts.evaluation_run_artifacts import load_run
from scripts.evaluation_workflow import docker_command
from scripts.luna_pilot import PROMPT, ROOT, Grade, Pair, all_pairs, sample
from scripts.portfolio_live_runtime import inventory, inventory_digest
from scripts.retrieval_benchmark import BASELINE

VERSION = "luna-grouped-v1"
LIMIT = 500_000
INSTRUCTIONS = (
    PROMPT
    + """
Grade EACH passage independently using only its own title, page and text.
Return one grade per id, never rank or compare passages. Keep reasons under 18 words."""
)
type Batch = list[Pair]


class Item(Grade):
    id: int


def grade_schema(n: int) -> type[BaseModel]:
    """Require one named result per input ID, with no free-form ID list."""
    if not 1 <= n <= 20:
        raise ValueError("invalid batch size")
    fields: dict[str, Any] = {f"id_{i}": (Grade, ...) for i in range(n)}
    return create_model(
        f"Grades{n}",
        __config__=ConfigDict(extra="forbid", strict=True),
        **fields,
    )


def payload(batch: Batch) -> str:
    if len({q for _, q, _, _ in batch}) != 1:
        raise ValueError("mixed questions")
    return json.dumps(
        dict(
            question=batch[0][1],
            passages=[
                dict(id=i, title=s.title, page=p.page, text=p.text)
                for i, (_, _, s, p) in enumerate(batch)
            ],
        ),
        ensure_ascii=False,
    )


def panel() -> tuple[str, list[Batch], set[str]]:
    digest, pairs = all_pairs()
    _, controls = sample()
    negatives = {str(p.chunk_id) + q for k, q, _, p in controls if k.startswith("N")}
    saved = load_run(BASELINE[1]).scored
    if saved is None:
        raise ValueError("missing controls")
    sources = {s.alias: s for s in saved.snapshot.sources}
    positives: list[Batch] = []
    for key, q, _, target in controls:
        if not key.startswith("P"):
            continue
        row = next(r for r in saved.rows if r.case == "A" + key[1:])
        group = [(key, q, sources[p.source], p) for p in row.selected]
        group.sort(key=lambda x: hashlib.sha256(x[3].chunk_id.bytes).digest())
        positives.append([(key if x[3] == target else "D" + key[1:], *x[1:]) for x in group])
    if len(positives) != 15 or len(negatives) != 5:
        raise ValueError("control count")
    groups: dict[str, Batch] = defaultdict(list)
    for pair in pairs:
        groups[pair[0]].append(pair)
    batches = positives.copy()
    for group in groups.values():
        batch: Batch = []
        for pair in sorted(group, key=lambda x: hashlib.sha256(x[3].chunk_id.bytes).digest()):
            if batch and (len(batch) >= 20 or len(payload([*batch, pair]).encode()) > 52000):
                batches.append(batch)
                batch = []
            batch.append(pair)
        batches.append(batch)

    def negative(b: Batch) -> bool:
        return any(str(p.chunk_id) + q in negatives for _, q, _, p in b)

    rest = sorted(batches[len(positives) :], key=lambda b: not negative(b))
    return digest, positives + rest, negatives


def evaluate(provider: OpenAILunaReranker, data: str, n: int) -> tuple[list[Item], ProviderUsage]:
    res = provider.client.responses.parse(
        model=provider.model,
        instructions=INSTRUCTIONS,
        input=data,
        text_format=grade_schema(n),
        reasoning={"effort": "none"},
        max_output_tokens=128 * n + 64,
        store=False,
        background=False,
        tools=[],
        truncation="disabled",
        timeout=90,
    )
    if res.status != "completed" or res.output_parsed is None or res.usage is None:
        raise ValueError("incomplete grades")
    grades = res.output_parsed.model_dump()
    return [Item(id=i, **grades[f"id_{i}"]) for i in range(n)], ProviderUsage(
        input_units=res.usage.input_tokens, output_units=res.usage.output_tokens
    )


def append(out: TextIO, **values: object) -> None:
    print(json.dumps(values), file=out, flush=True)
    os.fsync(out.fileno())


def run(
    app: ApiContainer, out: TextIO, digest: str, batches: list[Batch], negatives: set[str]
) -> None:
    ctx = app.identity_context_provider.resolve()
    service = app.retrieve_research_service
    luna = service._luna_reranker
    if (
        luna is None
        or not isinstance(luna.provider, OpenAILunaReranker)
        or luna.model != "gpt-6-luna"
    ):
        raise SystemExit("Luna unavailable")
    if inventory_digest(inventory(app, ctx)) != digest:
        raise SystemExit("Archive changed")
    fcntl.flock(out, fcntl.LOCK_EX | fcntl.LOCK_NB)
    out.seek(0)
    rows = [json.loads(line) for line in out]
    signature = hashlib.sha256(
        (digest + INSTRUCTIONS + "".join(payload(b) for b in batches)).encode()
    ).hexdigest()
    if any(r["signature"] != signature for r in rows):
        raise SystemExit("Panel changed")
    pending = {r["attempt"]: r["reserve"] for r in rows if "reserve" in r}
    done = {}
    spent = 0
    for r in rows:
        if "grades" in r:
            spent += r["cost"]
            pending.pop(r["attempt"])
            done[r["batch"]] = r["grades"]
    spent += sum(pending.values())
    print("Completed batches:", len(done), "Pending reservations:", len(pending), flush=True)
    good = bad = 0
    for i, b in enumerate(batches):
        key, question, _, _ = b[0]
        if i < 15:
            key = "P" + key[1:]
        if i not in done:
            print("Starting", i + 1, key, flush=True)
            data = payload(b)
            maximum = ProviderUsage(
                input_units=len(data.encode()) + 4096, output_units=128 * len(b) + 64
            )
            reserve = luna.cost_policy.cost_for(maximum)
            if spent + reserve > LIMIT:
                raise SystemExit("Pilot budget exhausted")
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
            with app.session_factory() as session, session.begin():
                hits = {
                    h[0]: h
                    for h in session.execute(
                        PostgresLexicalSearch._eligible_chunks(ctx, query).where(
                            ChunkRow.id.in_([p.chunk_id for _, _, _, p in b])
                        )
                    )
                }
                for _, _, source, p in b:
                    h = hits[p.chunk_id]
                    if (h[1], h[2], h[5], h[6]) != (
                        source.document_id,
                        source.document_version_id,
                        p.page,
                        p.text,
                    ):
                        raise SystemExit("Source changed")
                SqlAlchemyResearchRepository(session).add_request(ctx, request)
            attempt = str(request.id)
            append(out, signature=signature, batch=i, attempt=attempt, reserve=reserve)
            results, usage = luna.executor.execute(
                ctx,
                ProviderOperationAttempt(
                    correlation_id=request.id,
                    research_request_id=request.id,
                    processing_run_id=None,
                    operation=ProviderOperationKind.RERANKING,
                    provider="openai",
                    model=luna.model,
                    configuration_version=VERSION + "-keyed",
                    maximum_usage=maximum,
                    cost_policy=luna.cost_policy,
                ),
                partial(evaluate, luna.provider, data, len(b)),
                lambda x: x[1],
                lambda _: ProviderOperationErrorCode.UNAVAILABLE,
            )
            cost = luna.cost_policy.cost_for(usage)
            spent += cost
            grades = [
                dict(chunk_id=str(pair[3].chunk_id), score=g.score, reason=g.reason)
                for pair, g in zip(b, results, strict=True)
            ]
            append(
                out,
                signature=signature,
                batch=i,
                attempt=attempt,
                cost=cost,
                case=key,
                grades=grades,
                schema="keyed",
                input_tokens=usage.input_units,
                output_tokens=usage.output_units,
            )
            done[i] = grades
            print(i + 1, len(batches), key, spent, "micro-USD", flush=True)
        for result, (label, q, _, p) in zip(done[i], b, strict=True):
            if result["chunk_id"] != str(p.chunk_id):
                raise SystemExit("Recording mismatch")
            if label.startswith("P"):
                good += int(result["score"] == 3)
            if str(p.chunk_id) + q in negatives:
                bad += int(result["score"] != 0)
        if (i == 14 and good < 14) or bad:
            raise SystemExit("Review controls before proceeding")
    print("Completed", spent, "micro-USD", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--confirm-public-synthetic", action="store_true")
    args = parser.parse_args()
    digest, batches, negatives = panel()
    print("Batches:", len(batches), "pairs including controls:", sum(map(len, batches)), flush=True)
    if not args.execute:
        return
    if not args.confirm_public_synthetic:
        parser.error("requires a reviewed public or synthetic archive")
    if Path("/evaluation") != REPOSITORY_ROOT:
        cmd = docker_command(DEFAULT_PROFILE, "outputs/challenge-runs", ())
        cmd = cmd[: cmd.index("scripts.run_portfolio_evaluation")]
        i = cmd.index("run") + 1
        cmd[i:i] = ["--no-tty", "--interactive=false"]
        subprocess.run(
            [*cmd, "scripts.luna_panel", "--execute", "--confirm-public-synthetic"],
            cwd=REPOSITORY_ROOT,
            stdin=subprocess.DEVNULL,
            check=True,
        )
        return
    os.umask(0o077)
    settings = load_api_settings(env_file=None)
    if settings.environment != "development" or settings.research_profile != "m1-5-citable-units":
        raise ValueError("requires local development")
    app = build_api_container(settings)
    try:
        with (ROOT / f"{VERSION}.jsonl").open("a+") as out:
            run(app, out, digest, batches, negatives)
    finally:
        app.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        print(type(exc).__name__, Path(frame.filename).name, frame.name, frame.lineno, flush=True)
        raise SystemExit(1) from None
