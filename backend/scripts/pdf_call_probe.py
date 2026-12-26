"""One private A.13.9 question pair. Production Luna selection and evidence checks."""

import os
import sys
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
from traceback import extract_tb
from typing import Literal

from pydantic import Field

from investment_research.bootstrap import ApiContainer, build_api_container
from investment_research.infrastructure.generation.openai_luna_reranker import OpenAILunaReranker
from investment_research.modules.identity.application import FixedLocalIdentityContextProvider
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import ProviderOperationAttempt
from investment_research.modules.research.luna_reranking import POINTWISE_CONFIG
from investment_research.settings import load_api_settings
from scripts import pdf_answer_probe as ranking
from scripts import pdf_product_probe as product
from scripts import pdf_stability_probe as stability
from scripts.pdf_packed_probe import PackedReplay

VERSION = "pdf-call-a139-min1-v1"
CAP = 150_000
MAX_CALLS = 12
# Pin the reviewed pair after the authorized offline capture. Refuse all
# real payloads until the question and both candidate sequences are fixed.
FROZEN: str | None = None
KEY = "2A70"
ARMS: tuple[Literal["baseline"], Literal["preview"]] = ("baseline", "preview")


class Pair(product.Trial):
    cases: list[product.Case] = Field(min_length=2, max_length=2, repr=False)

    @property
    def version(self) -> str:
        return VERSION

    def verify(self, ctx: WorkspaceContext) -> None:
        if (
            ctx.workspace_id != self.workspace
            or [c.layout for c in self.cases] != list(ARMS)
            or any(c.key != KEY for c in self.cases)
            or self.cases[0].question != self.cases[1].question
        ):
            raise ValueError("unexpected pair")


class AnswerBudget(product.Budget):
    def admit(self, attempt: ProviderOperationAttempt) -> None:
        if self.calls >= 4:
            raise ValueError("answer call limit")
        super().admit(attempt)


def pair(raw: bytes) -> tuple[Pair, dict[str, stability.Pool]]:
    if FROZEN is None or sha256(raw).hexdigest() != FROZEN:
        raise ValueError("unapproved pair")
    pools = stability.POOLS.validate_json(raw)
    if tuple(pools) != ARMS or any(not 2 <= len(p.hits) <= 40 for p in pools.values()):
        raise ValueError("invalid pools")
    ctx = FixedLocalIdentityContextProvider().resolve()
    cases = [
        product.Case(key=KEY, layout=name, question=pools[name].question, hits=pools[name].hits[:2])
        for name in ARMS
    ]
    trial = Pair(workspace=ctx.workspace_id, cases=cases)
    trial.verify(ctx)
    return trial, pools


def run(app: ApiContainer, raw: bytes) -> None:
    trial, pools = pair(raw)
    replay = PackedReplay(app, trial)
    trial.verify(replay.ctx)
    replay.budget = AnswerBudget(replay.owner)
    svc = replay.service()
    executor = app.provider_operation_executor
    gen = app.luna_answer_generator_provider
    if not gen or not executor or POINTWISE_CONFIG != "openai-gpt-6-luna-pointwise-v1":
        raise ValueError("profile")
    conditions = [
        stability.Condition(name, p.question, stability.candidates(app, replay.ctx, p))
        for name, p in pools.items()
    ]
    groups = sum(len(c.payloads) for c in conditions)
    bound = sum(ranking.grade_bound(body) for c in conditions for body, _ in c.payloads)
    quota = executor.reservation_service.reranking_usage(replay.ctx, datetime.now(UTC))
    if not quota or quota[0] + groups > quota[1] or groups + 4 > MAX_CALLS or not 0 < bound < CAP:
        raise ValueError("limits")
    for case in trial.cases:
        replay.prepare(svc, case)
    adapter = OpenAILunaReranker(gen.client.with_options(max_retries=0), ranking.MODEL.value)
    ranking.account_trial(app, replay.ctx, replay.owner, VERSION, CAP, CAP, live=True)
    replay.live = True
    product.emit(
        dict(
            status="ready",
            version=VERSION,
            groups=groups,
            minimum_score=1,
            generation=svc._generation_profile.model_dump(mode="json"),
            validation=svc._validation_profile.model_dump(mode="json"),
        )
    )
    ranked = []
    spent = calls = 0
    for case, condition in zip(trial.cases, conditions, strict=True):
        grades, kept, cost = stability.score_condition(
            app, replay.ctx, replay.owner, adapter, condition, groups - calls, bound - spent
        )
        calls += len(condition.payloads)
        spent += cost
        product.emit(
            dict(status="ranking", layout=case.layout, grades=grades, kept=kept, cost=cost)
        )
        hits = [pools[case.layout].hits[i].model_copy(update={"grade": grades[i]}) for i in kept]
        if any(h.grade < 1 for h in hits):
            raise ValueError("below cutoff")
        ranked.append((case, hits))
    replay.budget.limit = CAP - spent
    for case, hits in ranked:
        if not hits:
            product.emit(dict(status="abstention", layout=case.layout))
            continue
        selected = product.Case(key=KEY, question=case.question, layout=case.layout, hits=hits)
        _, payload, _ = replay.prepare(svc, selected)
        result = replay.evaluate(svc, selected, sha256(payload.encode()).hexdigest())
        product.emit(dict(status="case", result=result))
    product.emit(
        dict(
            status="complete",
            calls=calls + replay.budget.calls,
            booked_micro_usd=spent + replay.budget.cost,
        )
    )


if __name__ == "__main__":
    if (
        os.environ.get("CI")
        or sys.argv[1:] != ["call-live"]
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
