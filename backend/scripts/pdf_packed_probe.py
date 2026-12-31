"""One A.13 trial. Run only inside the disposable API process with a private pipe."""

import os
import sys
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from traceback import extract_tb
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy.orm import Session

from investment_research.bootstrap import ApiContainer, build_api_container
from investment_research.infrastructure.evidence.postgresql import (
    PostgresCanonicalEvidenceSourceReader,
)
from investment_research.modules.documents.domain import DocumentCategory
from investment_research.modules.evidence.contracts import (
    FULFILLMENT_VALIDATION,
    BoundCandidate,
    BoundMember,
    CanonicalEvidenceSource,
    EvidenceValidationProfile,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.research.citable_unit_contracts import CitableAnswerGenerationInput
from investment_research.modules.research.contracts import CanonicalCandidateSource
from investment_research.settings import load_api_settings
from scripts import pdf_answer_probe as ranking
from scripts import pdf_product_probe as product

VERSION = "pdf-only-product-a13-min1-v1"


class Pairs(product.Trial):
    @property
    def version(self) -> str:
        return VERSION


ROLLOUT_DIGEST = "cc53674654fe0079e8c58e2597be7f88dddd7fd8671ce3e666d3ed2ab6f0ee1f"


class RolloutPairs(Pairs):
    @property
    def version(self) -> str:
        return "pdf-a17-report-v1-fulfillment-v1"


class Recheck(product.Trial):
    """Fixed A.13.4 selections. No new grades, embeddings or active index."""

    @property
    def version(self) -> str:
        return "pdf-only-product-a134-min1-v1"

    def verify(self, ctx: WorkspaceContext) -> None:
        super().verify(ctx)
        if self.minimum_score != 1 or any(
            h.separators != "\n" * (len(h.blocks) - 1)
            or (len(h.blocks) > 1 and (c.layout == "baseline" or h.page is None))
            for c in self.cases
            for h in c.hits
        ):
            raise ValueError("unexpected replay layout")


def hit(passage: ranking.Passage, grade: int) -> product.Hit:
    first = passage.refs[0]
    blocks = list(dict.fromkeys(r.block for r in passage.refs))
    if (
        passage.separators != "\n" * (len(blocks) - 1)
        or (passage.page is None and len(blocks) != 1)
        or any((r.version, r.run) != (first.version, first.run) for r in passage.refs)
    ):
        raise ValueError("invalid passage")
    return product.Hit(
        document=passage.document,
        version=first.version,
        run=first.run,
        blocks=blocks,
        page=passage.page,
        digest=passage.digest,
        separators=passage.separators,
        grade=grade,
    )


def ordered(trial: ranking.Trial) -> list[tuple[ranking.Arm, Literal["baseline", "preview"]]]:
    pairs: list[tuple[ranking.Arm, Literal["baseline", "preview"]]] = []
    for i in range(len(product.KEYS)):
        for preview in (bool(i % 2), not bool(i % 2)):
            pairs.append(
                (trial.arms[i + len(product.KEYS) * preview], "preview" if preview else "baseline")
            )
    return pairs


class JoinedReader(PostgresCanonicalEvidenceSourceReader):
    """Use the active first chunk as temporary retrieval FK, never as the entire quote."""

    def __init__(
        self,
        db: Session,
        validation: bool,
        selected: dict[UUID, tuple[product.Hit, CanonicalCandidateSource]],
    ) -> None:
        super().__init__(
            db,
            include_pdf_table_units=True,
            include_transcript_context=True,
            include_document_attribution=validation,
        )
        self.selected = selected

    def get_source(
        self, context: WorkspaceContext, retrieval_run_id: UUID, retrieval_candidate_id: UUID
    ) -> CanonicalEvidenceSource | None:
        original = super().get_source(context, retrieval_run_id, retrieval_candidate_id)
        if original is None or retrieval_candidate_id not in self.selected:
            return original
        selection, candidate = self.selected[retrieval_candidate_id]
        if (
            original.document_id != selection.document
            or original.document_version_id != selection.version
            or original.processing_run_id != selection.run
            or original.structure_block_id != selection.blocks[0]
            or original.chunk_text != original.structure_block_text
            or original.chunk_id != candidate.chunk_id
            or original.html_binding is not None
            or not selection.page
        ):
            raise ValueError("changed parent")
        members: list[BoundMember] = []
        offset = 0
        unit = original.table_unit_header
        for index, key in enumerate(selection.blocks):
            block = self.get_structure_block(context, key)
            if (
                block is None
                or block.workspace_id != context.workspace_id
                or block.document_version_id != selection.version
                or block.processing_run_id != selection.run
                or block.page_number != selection.page
                or block.source_locator_kind != original.source_locator_kind
                or (members and block.ordinal != members[-1].block.ordinal + 1)
            ):
                raise ValueError("changed member")
            turns = (
                self._transcript_context(block)
                if original.document_category == DocumentCategory.TRANSCRIPT
                else ()
            )
            members.append(BoundMember(index, offset, block, turns))
            offset += len(block.text) + 1
            unit = unit or self._pdf_table_unit_header(block)
        body = "\n".join(m.block.text for m in members)
        if body != candidate.text or sha256(body.encode()).hexdigest() != selection.digest:
            raise ValueError("changed text")
        return original.model_copy(
            update=dict(
                chunk_text=body,
                html_binding=BoundCandidate(candidate, tuple(members)),
                transcript_contexts=(),
                table_unit_header=unit,
            )
        )


class PackedReplay(product.Replay):
    selected: dict[UUID, tuple[product.Hit, CanonicalCandidateSource]]

    def member_ranges(self, data: CitableAnswerGenerationInput) -> dict[str, object]:
        return {
            str(item.block.id): [
                dict(block=str(block.id), offset=offset, length=len(block.text))
                for offset, block in item.blocks()
            ]
            for item in data.catalog.sources
        }

    def select_sources(self, case: product.Case) -> list[CanonicalCandidateSource]:
        expanded = iter(product.sources(self.app, self.ctx, case))
        self.selected = {}
        result = []
        for candidate in case.hits:
            parts = [next(expanded) for _ in candidate.blocks]
            first = parts[0]
            if case.layout == "preview" and candidate.page is not None:
                first = first.model_copy(update={"text": "\n".join(p.text for p in parts)})
                self.selected[first.retrieval_candidate_id] = (candidate, first)
            elif len(parts) != 1:
                raise ValueError("unexpected packing")
            result.append(first)
        return result

    def reader(self, db: Session, *, validation: bool) -> JoinedReader:
        return JoinedReader(db, validation, self.selected)


def run(app: ApiContainer, trial: ranking.Trial, live: bool, *, rollout: bool = False) -> None:
    if rollout and sha256(trial.model_dump_json().encode()).hexdigest() != ROLLOUT_DIGEST:
        raise ValueError("unapproved candidate pools")
    rank = ranking.Experiment(app, trial)
    if not rank.pointwise or product.KEYS != ranking.KEYS:
        raise ValueError("profile")
    # Use the first ungraded hits only to exercise both catalog paths before spending.
    pairs = ordered(trial)
    preview = (RolloutPairs if rollout else Pairs)(
        workspace=trial.workspace,
        cases=[
            product.Case(
                key=a.key, layout=label, question=a.question, hits=[hit(p, 0) for p in a.pool[:2]]
            )
            for a, label in pairs
        ],
    )
    replay = PackedReplay(app, preview)
    preview.verify(replay.ctx)
    rank.version = preview.version
    rank.owner = uuid5(NAMESPACE_URL, f"{rank.version}/{rank.context.workspace_id}")
    if rank.owner != replay.owner:
        raise ValueError("owner")
    svc = replay.service()
    if rollout:
        accounting = svc._statement_support_accounting
        if (
            accounting is None
            or accounting.model != product.MODEL
            or svc._generation_profile.prompt_version != "m1-5-citable-units-en-answer-prompt-v28"
            or svc._validation_profile.validation_config_version
            != "m1-5-document-attribution-batch-validation-v12-gpt-6-luna"
        ):
            raise ValueError("answer profile drift")
        svc._validation_profile = EvidenceValidationProfile(
            validation_config_version=FULFILLMENT_VALIDATION
        )
        svc._statement_support_accounting = replace(
            accounting,
            configuration_version=FULFILLMENT_VALIDATION,
            input_overhead_units=accounting.input_overhead_units + 2048,
        )
    rank.preflight(False)
    for case in preview.cases:
        replay.prepare(svc, case)
    product.emit(
        dict(
            status="ready",
            version=preview.version,
            minimum_score=1,
            groups=rank.planned_groups,
            cap=rank.cap,
            generation=svc._generation_profile.model_dump(mode="json"),
            validation=svc._validation_profile.model_dump(mode="json"),
        )
    )
    if not live:
        return
    rank.preflight(True)
    replay.live = True
    selections = []
    for arm, layout in pairs:
        positions, grades, elapsed = rank.rank_positions(arm, minimum_score=1)
        selections.append((positions, grades))
        product.emit(
            dict(
                status="ranking",
                key=arm.key,
                layout=layout,
                grades=grades,
                kept=positions,
                elapsed_ms=elapsed,
            )
        )
        if rank.calls > 96 or rank.booked > rank.cap:
            raise ValueError("ranking limit")
    # Answer only after all grades are fixed and charged.
    # The service already holds bound callbacks to this specific budget instance.
    replay.budget.limit = min(product.LIMIT, rank.cap - rank.booked)
    for (arm, layout), (positions, grades) in zip(pairs, selections, strict=True):
        if not positions:
            product.emit(dict(status="abstention", key=arm.key, layout=layout))
            continue
        hits = [hit(arm.pool[pos], grades[pos]) for pos in positions]
        if any(h.grade < 1 for h in hits):
            raise ValueError("score")
        case = product.Case(key=arm.key, layout=layout, question=arm.question, hits=hits)
        _, payload, _ = replay.prepare(svc, case)
        result = replay.evaluate(svc, case, sha256(payload.encode()).hexdigest())
        product.emit(dict(status="case", result=result))
    product.emit(
        dict(
            status="complete",
            calls=rank.calls + replay.budget.calls,
            ranking_micro_usd=rank.booked,
            booked_micro_usd=rank.booked + replay.budget.cost,
        )
    )


def main() -> None:
    if (
        os.environ.get("CI")
        or sys.stdin.isatty()
        or sys.stdout.isatty()
        or sys.argv[1:]
        not in (
            ["check"],
            ["live"],
            ["answers-check"],
            ["answers-live"],
            ["rollout-check"],
            ["rollout-live"],
        )
    ):
        raise SystemExit(2)
    try:
        raw = sys.stdin.buffer.read(16_000_000)
        with closing(build_api_container(load_api_settings(env_file=None))) as app:
            if sys.argv[1].startswith("answers-"):
                PackedReplay(app, Recheck.model_validate_json(raw)).run(
                    sys.argv[1] == "answers-live"
                )
            else:
                run(
                    app,
                    ranking.Trial.model_validate_json(raw),
                    sys.argv[1] in ("live", "rollout-live"),
                    rollout=sys.argv[1].startswith("rollout-"),
                )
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


if __name__ == "__main__":
    main()
