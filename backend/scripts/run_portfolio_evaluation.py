"""Collect fresh research contexts and optional validated answers from an opted-in local app."""

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

from sqlalchemy.exc import SQLAlchemyError

from investment_research.bootstrap import ApiContainer, build_api_container
from investment_research.modules.evidence.contracts import EvidenceValidationDecision
from investment_research.modules.research.contracts import (
    AnswerGenerationInput,
    QueryDecompositionMode,
    ResearchModel,
    ResearchRetrievalInput,
    UnvalidatedGeneratedAnswer,
)
from investment_research.settings import ApiSettings, load_api_settings
from scripts.evaluation_profiles import (
    DEFAULT_PROFILE,
    EvaluationProfileError,
    ResolvedEvaluationProfile,
    checked_repository_file,
    resolve_profile,
)
from scripts.portfolio_candidate_ranks import (
    candidate_evidence_ranks,
    read_ranked_candidates,
    score_ranked_candidates,
)
from scripts.portfolio_discovery import collect_discovery, discovery_commands
from scripts.portfolio_live_runtime import (
    LiveEvaluationError,
    RunBudget,
    RunBudgetExceededError,
    budget_for,
    code_digest,
    composition_for,
    inventory,
    inventory_digest,
    sources_for,
    validate_live_profile,
)
from scripts.portfolio_snapshots import (
    EvaluationSnapshot,
    RecordedPassage,
    RecordedSelection,
    RecordedSource,
    score_selection,
    settings_for,
)
from scripts.score_portfolio_retrieval import Case

MAX_RECORDED_CANDIDATE_BYTES = 20 * 1_024 * 1_024


def preview(resolved: ResolvedEvaluationProfile) -> dict[str, object]:
    validate_live_profile(resolved)
    research = sum(case.kind != "discovery" for case in resolved.cases)
    profile = resolved.profile
    decomposition_mode = profile.retrieval.effective_query_decomposition_mode
    return {
        "mode": resolved.profile.mode,
        "case_ids": [case.id for case in resolved.cases],
        "new_research_requests": research * resolved.profile.repetitions,
        "new_archive_searches": (len(resolved.cases) - research)
        * len(resolved.profile.archive.modes)
        * resolved.profile.repetitions,
        "generates_answers": resolved.profile.mode == "rag_live" and research > 0,
        "maximum_reserved_model_usd": resolved.profile.budget.max_spend_usd,
        "maximum_provider_calls": resolved.profile.budget.max_provider_calls,
        "query_decomposition_mode": decomposition_mode.value,
        "maximum_query_planning_attempts": (
            0
            if decomposition_mode is QueryDecompositionMode.OFF
            else min(research * profile.repetitions, profile.budget.max_provider_calls)
        ),
        "settings": settings_for(resolved).model_dump(mode="json"),
        "archive_modes": resolved.profile.archive.modes,
        "provider_calls_made": 0,
        "limitations": [
            "Pinecone database query charges are excluded from the model USD estimate; "
            "calls are capped.",
            "The call budget includes embeddings, dense queries, planning, reranking "
            "and answer/check attempts.",
            "Conservative reservations remain consumed after errors and can stop a run early.",
            "Execution creates research records in the local app; "
            "it does not import or reindex documents.",
            "Only reviewed public/synthetic archives may be used; "
            "raw local results must stay ignored.",
        ],
    }


def selection(
    case: Case,
    repetition: int,
    prepared: AnswerGenerationInput,
    sources: tuple[RecordedSource, ...],
) -> RecordedSelection:
    by_document = {source.document_id: source for source in sources}
    passages = []
    for item in prepared.sources:
        source = by_document.get(item.document_id)
        if source is None or source.document_version_id != item.document_version_id:
            raise LiveEvaluationError("context is outside the frozen current corpus")
        passages.append(
            RecordedPassage(
                chunk_id=item.chunk_id, source=source.alias, page=item.page_number, text=item.text
            )
        )
    return RecordedSelection(
        case=case.id,
        question=case.question,
        repetition=repetition,
        stage="final_generation_context",
        selected=tuple(passages),
    )


def failure_types(error: BaseException) -> list[str]:
    """Keep only exception class names, never provider messages or request payloads."""
    names: list[str] = []
    current: BaseException | None = error
    while current is not None and len(names) < 6:
        names.append(type(current).__name__)
        current = current.__cause__
    return names


def collect_case(
    container: ApiContainer,
    resolved: ResolvedEvaluationProfile,
    sources: tuple[RecordedSource, ...],
    case: Case,
    repetition: int,
    *,
    include_passages: bool = False,
    diagnose_failure: bool = False,
    pointwise: bool = False,
) -> tuple[RecordedSelection | None, dict[str, object]]:
    profile = resolved.profile
    context = container.identity_context_provider.resolve()
    ids = {source.alias: source.document_id for source in sources}
    command = ResearchRetrievalInput(
        question=case.question,
        document_ids=(
            tuple(ids[alias] for alias in case.document_scope)
            if profile.scope == "catalog_documents"
            else ()
        ),
        generation_model=ResearchModel(profile.models.answer),
        support_model=ResearchModel(profile.models.evidence_check),
        decompose_query=profile.retrieval.decompose_query,
        query_decomposition_mode=profile.retrieval.query_decomposition_mode,
        rerank_with_luna=profile.reranking.strategy == "luna",
        luna_strategy="pointwise" if pointwise else None,
    )
    selected: RecordedSelection | None = None
    prepared_input: AnswerGenerationInput | None = None
    record: dict[str, object] = {"case": case.id, "repetition": repetition}

    def capture(prepared: AnswerGenerationInput) -> None:
        nonlocal prepared_input, selected
        selected = selection(case, repetition, prepared, sources)
        prepared_input = prepared

    def capture_rejection(
        proposal: UnvalidatedGeneratedAnswer, decision: EvidenceValidationDecision
    ) -> None:
        # The local journal explicitly opts into reasons omitted by normal serialization.
        findings = [
            finding.model_dump(mode="json") | {"support_reason": finding.support_reason}
            for finding in decision.findings
        ]
        record.update(
            rejected_proposal=proposal.model_dump(mode="json"),
            rejection=decision.model_dump(mode="json", exclude={"findings"})
            | {"findings": findings},
        )

    started = monotonic()
    try:
        if profile.mode == "retrieval_live":
            retrieval = container.retrieve_research_service.retrieve(context, command)
            services = container.answer_research_request_service.model_services
            if services is None:
                raise LiveEvaluationError("requested live model pair is unavailable")
            service = services[(command.generation_model, command.support_model)]
            capture(service.prepare_generation_input(context, retrieval))
            record["status"] = "retrieved"
        else:
            result = container.answer_research_request_service.answer(
                context,
                command,
                on_context=capture,
                on_rejection=capture_rejection,
            )
            record.update(status=result.answer.state.value, result=result.model_dump(mode="json"))
    except RunBudgetExceededError:
        raise
    except Exception as error:
        # Never print provider response bodies, connection URLs, credentials or exception messages.
        record.update(status="failed", exception_type=type(error).__name__)
        if diagnose_failure:
            record["failure_types"] = failure_types(error)
    record["elapsed_ms"] = round((monotonic() - started) * 1_000)
    if selected is not None:
        assert prepared_input is not None
        request_id = prepared_input.research_request_id
        candidates = None
        try:
            if include_passages:
                candidates = read_ranked_candidates(container, context, request_id, sources)
                ranks = None if candidates is None else score_ranked_candidates(case, candidates)
            else:
                ranks = candidate_evidence_ranks(container, context, request_id, case, sources)
        except LiveEvaluationError, SQLAlchemyError:
            record["candidate_diagnostics"] = "unavailable"
        else:
            selected = selected.model_copy(
                update={"candidate_evidence_ranks": ranks, "candidate_passages": candidates}
            )
        record["retrieval_score"] = score_selection(case, selected)
    record["manual_answer_review_required"] = True
    return selected, record


def collect(
    container: ApiContainer,
    resolved: ResolvedEvaluationProfile,
    budget: RunBudget,
    directory: Path,
    *,
    include_passages: bool = False,
) -> dict[str, object]:
    """Journal each result and retain partial failures; never turn markers into answer verdicts."""

    context = container.identity_context_provider.resolve()
    initial = inventory(container, context)
    initial_digest = inventory_digest(initial)
    sources = sources_for(resolved, initial)
    commands = discovery_commands(container, context, resolved)
    rows: list[RecordedSelection] = []
    observations = 0
    failed_observations = 0
    candidate_bytes = 0
    omitted_candidate_pools = 0
    manifest: dict[str, object] = {
        "schema_version": 1,
        "started_at": datetime.now(UTC).isoformat(),
        "plan": preview(resolved),
        "profile_sha256": hashlib.sha256(resolved.profile_bytes).hexdigest(),
        "catalog_sha256": hashlib.sha256(resolved.catalog_bytes).hexdigest(),
        "rag_config_sha256": hashlib.sha256(resolved.rag_bytes).hexdigest(),
        "code_sha256": code_digest(),
        "inventory_sha256": initial_digest,
        "status": "incomplete",
        "sources": [source.model_dump(mode="json") for source in sources],
        "source_original_hashes_verified": False,
        "capture_candidate_passages": include_passages,
        "observations": 0,
        "failed_observations": 0,
    }
    try:
        with (directory / "results.jsonl").open("x", encoding="utf-8") as journal:
            for repetition in range(1, resolved.profile.repetitions + 1):
                for case in resolved.cases:
                    if inventory_digest(inventory(container, context)) != initial_digest:
                        raise LiveEvaluationError("canonical inventory changed during execution")
                    if commands != discovery_commands(container, context, resolved):
                        raise LiveEvaluationError(
                            "discovery company bindings changed during execution"
                        )
                    modes = resolved.profile.archive.modes if case.kind == "discovery" else (None,)
                    for mode in modes:
                        budget.begin_case(case.id, repetition, mode)
                        row, record = (
                            collect_discovery(
                                container, sources, case, repetition, commands[(case.id, mode)]
                            )
                            if mode is not None
                            else collect_case(
                                container,
                                resolved,
                                sources,
                                case,
                                repetition,
                                include_passages=include_passages,
                            )
                        )
                        if row is not None and row.candidate_passages is not None:
                            size = sum(
                                len(item.model_dump_json(indent=2).encode("utf-8"))
                                for item in row.candidate_passages
                            )
                            if candidate_bytes + size > MAX_RECORDED_CANDIDATE_BYTES:
                                row = row.model_copy(update={"candidate_passages": None})
                                record["candidate_passages_omitted"] = "recording_size_limit"
                                omitted_candidate_pools += 1
                            else:
                                candidate_bytes += size
                        record["provider_usage"] = budget.current_usage().model_dump(mode="json")
                        journal.write(json.dumps(record, ensure_ascii=False) + "\n")
                        journal.flush()
                        observations += 1
                        if record["status"] == "failed":
                            failed_observations += 1
                        if row is not None:
                            rows.append(row)
                        if budget.exhausted:
                            raise RunBudgetExceededError("evaluation run budget exhausted")
            if inventory_digest(inventory(container, context)) != initial_digest:
                raise LiveEvaluationError("canonical inventory changed during execution")
            if commands != discovery_commands(container, context, resolved):
                raise LiveEvaluationError("discovery company bindings changed during execution")
            manifest["status"] = "completed"
    except RunBudgetExceededError:
        manifest["status"] = "budget_exhausted"
    except Exception as error:
        manifest.update(status="failed", exception_type=type(error).__name__)
    finally:
        manifest.update(
            observations=observations,
            failed_observations=failed_observations,
            provider_attempts=budget.attempts,
            provider_calls=budget.calls,
            reserved_model_cost_micro_usd=budget.reserved_micro_usd,
            provider_usage=budget.usage().model_dump(mode="json"),
            omitted_candidate_pools=omitted_candidate_pools,
            usage_by_case=[item.model_dump(mode="json") for item in budget.case_usage()],
            finished_at=datetime.now(UTC).isoformat(),
        )
        (directory / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        if rows:
            snapshot = EvaluationSnapshot(
                schema_version=1,
                catalog_sha256=hashlib.sha256(resolved.catalog_bytes).hexdigest(),
                code_sha256=str(manifest["code_sha256"]),
                recorded_versions={
                    "collector": "portfolio-live-v1",
                    **{
                        f"operation-{index}": str(item["config"])
                        for index, item in enumerate(budget.attempts)
                        if "config" in item
                    },
                },
                settings=settings_for(resolved),
                sources=sources,
                selections=tuple(rows),
            )
            (directory / "snapshot.json").write_text(snapshot.model_dump_json(indent=2) + "\n")
    return manifest


def execute(
    resolved: ResolvedEvaluationProfile, output: str, *, include_passages: bool = False
) -> dict[str, object]:
    validate_live_profile(resolved)
    destination = checked_repository_file(
        output + "/manifest.json", subtree="outputs", suffixes=(".json",)
    ).parent
    if destination.name == "outputs":
        raise LiveEvaluationError("choose a new run directory beneath outputs")
    if destination.exists():
        raise LiveEvaluationError("output directory already exists; choose a new run name")
    # Runtime loading is application-owned; never include settings/secrets in any output.
    settings = load_api_settings(env_file=None)
    needs_providers = any(case.kind != "discovery" for case in resolved.cases) or any(
        mode != "keyword" for mode in resolved.profile.archive.modes
    )
    if (
        settings.environment != "development"
        or settings.research_profile != "m1-5-citable-units"
        or (needs_providers and settings.query_providers is None)
    ):
        raise LiveEvaluationError("use the local development M1.5 API runtime with live providers")
    settings = ApiSettings.model_validate(
        settings.model_dump() | {"rag": resolved.rag, "local_model_failure_output": False}
    )
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    (destination / "profile.toml").write_bytes(resolved.profile_bytes)
    (destination / "catalog.json").write_bytes(resolved.catalog_bytes)
    (destination / "resolved.json").write_text(json.dumps(preview(resolved), indent=2) + "\n")
    budget = budget_for(resolved)
    container = None
    try:
        container = build_api_container(settings, options=composition_for(resolved, budget))
        return collect(container, resolved, budget, destination, include_passages=include_passages)
    except Exception as error:
        if not (destination / "manifest.json").exists():
            (destination / "manifest.json").write_text(
                json.dumps(
                    {
                        "status": "setup_failed",
                        "exception_type": type(error).__name__,
                        "provider_calls": budget.calls,
                        "reserved_model_cost_micro_usd": budget.reserved_micro_usd,
                    },
                    indent=2,
                )
                + "\n"
            )
        raise
    finally:
        if container is not None:
            container.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, default=DEFAULT_PROFILE)
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--confirm-public-synthetic", action="store_true")
    parser.add_argument("--include-passages", action="store_true")
    parser.add_argument("--output", help="New ignored run directory beneath outputs")
    args = parser.parse_args()
    try:
        resolved = resolve_profile(args.profile, case_ids=tuple(args.case))
        plan = preview(resolved)
        if not args.execute:
            print(json.dumps(plan, indent=2))
            return 0
        if not args.confirm_public_synthetic or not args.output:
            raise LiveEvaluationError(
                "execution requires public/synthetic confirmation and --output"
            )
        result = execute(resolved, args.output, include_passages=args.include_passages)
        print(
            json.dumps(
                {
                    key: result[key]
                    for key in (
                        "status",
                        "observations",
                        "failed_observations",
                        "provider_calls",
                        "reserved_model_cost_micro_usd",
                    )
                }
            )
        )
        return 0 if result["status"] == "completed" and result["failed_observations"] == 0 else 1
    except Exception as error:
        print(f"Evaluation stopped: {type(error).__name__}; details withheld.", file=sys.stderr)
        if isinstance(error, (LiveEvaluationError, EvaluationProfileError)):
            print(str(error), file=sys.stderr)
        if isinstance(error, (LiveEvaluationError, EvaluationProfileError, FileExistsError)):
            print(
                "Check the profile, supported research cases, runtime and unused output directory.",
                file=sys.stderr,
            )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
