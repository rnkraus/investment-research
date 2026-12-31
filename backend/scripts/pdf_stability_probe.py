"""One fixed Luna pointwise trial. Only grade the four approved local pools."""

import json
import os
import sys
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from traceback import extract_tb
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import TypeAdapter

from investment_research.bootstrap import ApiContainer, build_api_container
from investment_research.infrastructure.generation.openai_luna_reranker import OpenAILunaReranker
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.research.luna_reranking import (
    POINTWISE_CONFIG,
    AccountedLunaReranker,
    PointwiseGrades,
    _groups,
)
from investment_research.modules.search.contracts import (
    M1_CONTEXT_CHARACTER_LIMIT,
    M1_CONTEXT_CHUNK_LIMIT,
    SelectedRetrievalCandidate,
)
from investment_research.modules.search.domain import RetrievalOrigin
from investment_research.settings import load_api_settings
from scripts import pdf_answer_probe as ranking
from scripts import pdf_product_probe as product

VERSION = "pdf-luna-stability-a137-v1"
FROZEN = "6db49e659ff08b6f77c5b1d8fc8ee5d467c1e9227f5f8027aea8a06d189ee4bc"
ARMS = ("1A57-baseline", "1A57-preview", "2A70-baseline", "2A70-preview")
ROUNDS = 5
CAP = 360_000
MAX_CALLS = 60


class Pool(product.Strict):
    question: str
    hits: list[product.Hit]


POOLS = TypeAdapter(dict[str, Pool])


def verify(raw: bytes) -> dict[str, Pool]:
    pools = POOLS.validate_json(raw)
    if (
        sha256(
            json.dumps(POOLS.dump_python(pools, mode="json"), sort_keys=True).encode()
        ).hexdigest()
        != FROZEN
    ):
        raise ValueError("unapproved input")
    return pools


def candidates(
    app: ApiContainer, ctx: WorkspaceContext, pool: Pool
) -> tuple[SelectedRetrievalCandidate, ...]:
    parts = iter(product.sources_for_hits(app, ctx, pool.hits))
    result = []
    for i, hit in enumerate(pool.hits, 1):
        members = [next(parts) for _ in hit.blocks]
        first = members[0]
        if hit.separators != "\n" * (len(members) - 1):
            raise ValueError("member boundary")
        result.append(
            SelectedRetrievalCandidate(
                chunk_id=first.structure_block_id,
                document_id=first.document_id,
                document_version_id=first.document_version_id,
                structure_block_id=first.structure_block_id,
                source_locator_kind=first.source_locator_kind,
                page_number=first.page_number,
                text="\n".join(m.text for m in members),
                origin=RetrievalOrigin.DENSE,
                raw_score=0.0,
                rank=i,
                selection_rank=1,
            )
        )
    return tuple(result)


@dataclass(frozen=True)
class Condition:
    name: str
    question: str = field(repr=False)
    items: tuple[SelectedRetrievalCandidate, ...] = field(repr=False)
    payloads: tuple[tuple[str, int], ...] = field(repr=False, init=False)

    def __post_init__(self) -> None:
        groups = _groups(self.question, self.items)
        if not groups or sum(n for _, n in groups) != len(self.items):
            raise ValueError("group coverage")
        object.__setattr__(self, "payloads", tuple(groups))


def plan(app: ApiContainer, ctx: WorkspaceContext, pools: dict[str, Pool]) -> list[Condition]:
    originals = [
        Condition(name, pools[name].question, candidates(app, ctx, pools[name])) for name in ARMS
    ]
    a, b = originals[:2]
    if (
        a.question != b.question
        or a.items[0] != b.items[0]
        or any(c.payloads[0][1] != 20 for c in (a, b))
    ):
        raise ValueError("target mismatch")
    controls = []
    for condition in (a, b):
        target, *rest = condition.items[:20]
        for label, items in (("reverse", (target, *reversed(rest))), ("last", (*rest, target))):
            control = Condition(condition.name + "-" + label, condition.question, items)
            if len(control.payloads) != 1:
                raise ValueError("split control")
            controls.append(control)
    if sum(len(c.payloads) for c in originals) + len(controls) > MAX_CALLS // ROUNDS:
        # Keep the fixed-position pair if long source text needs extra groups.
        controls = [c for c in controls if c.name.endswith("-reverse")]
    return originals + controls


def score_condition(
    app: ApiContainer,
    ctx: WorkspaceContext,
    owner: UUID,
    adapter: OpenAILunaReranker,
    condition: Condition,
    calls: int,
    bound: int,
) -> tuple[list[int], list[int], int]:
    """Grade exactly the planned groups and retain the product's selection order."""
    executor = app.provider_operation_executor
    if (
        not executor
        or len(condition.payloads) > calls
        or sum(ranking.grade_bound(p) for p, _ in condition.payloads) > bound
    ):
        raise ValueError("unplanned call")
    positions = {c.chunk_id: i for i, c in enumerate(condition.items)}
    if len(positions) != len(condition.items):
        raise ValueError("duplicate candidate")
    grades: list[int] = []
    pending = iter(condition.payloads)
    spent = attempts = 0

    def grade(body: str, count: int) -> PointwiseGrades:
        nonlocal attempts, spent
        limit = ranking.grade_bound(body)
        if next(pending, None) != (body, count) or attempts >= calls or spent + limit > bound:
            raise ValueError("unplanned call")
        attempts += 1
        result = adapter.grade(body, count)
        cost = ranking.PRICE.cost_for(result.usage)
        if not 0 <= cost <= limit:
            raise ValueError("usage")
        spent += cost
        grades.extend(result.scores)
        return result

    ranker = AccountedLunaReranker(adapter, executor, ranking.MODEL.value, ranking.PRICE, grade)
    selected = ranker.pointwise(
        ctx,
        owner,
        condition.question,
        condition.items,
        chunk_limit=M1_CONTEXT_CHUNK_LIMIT,
        character_limit=M1_CONTEXT_CHARACTER_LIMIT,
        minimum_score=1,
    )
    if selected is None or len(grades) != len(condition.items) or next(pending, None):
        raise ValueError("incomplete")
    return grades, [positions[c.chunk_id] for c in selected], spent


def run(app: ApiContainer, raw: bytes) -> None:
    pools = verify(raw)
    ctx = app.identity_context_provider.resolve()
    generator = app.luna_answer_generator_provider
    executor = app.provider_operation_executor
    if (
        app.settings.environment != "development"
        or app.settings.runtime_location != "container"
        or app.settings.research_profile != "m1-5-citable-units"
        or not executor
        or not generator
        or generator.model != ranking.MODEL
        or POINTWISE_CONFIG != "openai-gpt-6-luna-pointwise-v1"
    ):
        raise ValueError("profile")
    conditions = plan(app, ctx, pools)
    calls = ROUNDS * sum(len(c.payloads) for c in conditions)
    bound = ROUNDS * sum(ranking.grade_bound(p) for c in conditions for p, _ in c.payloads)
    quota = executor.reservation_service.reranking_usage(ctx, datetime.now(UTC))
    if calls > MAX_CALLS or not quota or quota[0] + calls > quota[1] or not 0 < bound <= CAP:
        raise ValueError("limits")
    owner = uuid5(NAMESPACE_URL, f"{VERSION}/{ctx.workspace_id}")
    ranking.account_trial(app, ctx, owner, VERSION, bound, CAP, live=True)
    adapter = OpenAILunaReranker(generator.client.with_options(max_retries=0), ranking.MODEL.value)
    product.emit(
        dict(
            status="ready",
            version=VERSION,
            planned=calls,
            maximum=bound,
            groups={c.name: [n for _, n in c.payloads] for c in conditions},
        )
    )
    spent = attempts = 0

    def run_condition(condition: Condition, turn: int) -> None:
        nonlocal attempts, spent
        grades, _, cost = score_condition(
            app, ctx, owner, adapter, condition, calls - attempts, bound - spent
        )
        spent += cost
        attempts += len(condition.payloads)
        product.emit(
            dict(
                status="grades",
                turn=turn,
                name=condition.name,
                scores=grades,
                cost=cost,
            )
        )

    # Cycle the starting condition so one layout does not always go first.
    for turn in range(ROUNDS):
        for condition in conditions[turn:] + conditions[:turn]:
            run_condition(condition, turn)
    if attempts != calls:
        raise ValueError("call count")
    product.emit(dict(status="complete", calls=attempts, booked_micro_usd=spent))


if __name__ == "__main__":
    if (
        os.environ.get("CI")
        or sys.argv[1:] != ["stability-live"]
        or sys.stdin.isatty()
        or sys.stdout.isatty()
    ):
        raise SystemExit(2)
    try:
        with closing(build_api_container(load_api_settings(env_file=None))) as app:
            run(app, sys.stdin.buffer.read(2_000_000))
    except Exception as error:
        frame = extract_tb(error.__traceback__)[-1]
        product.emit(
            dict(
                status="failed",
                category=type(error).__name__,
                module=os.path.basename(frame.filename),
                line=frame.lineno,
            )
        )
        raise SystemExit(1) from None
