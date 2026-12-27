"""Private pipe for a paired benchmark. Runs inside the API or worker, never the parser."""

import os
import sys
from contextlib import closing
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import select, text

from investment_research.bootstrap import (
    ApiContainer,
    SecWorkerOptions,
    WorkerContainer,
    build_api_container,
    build_worker_container,
)
from investment_research.infrastructure.search.openai import (
    OPENAI_EMBEDDING_INPUT_MICRO_USD_PER_MILLION_TOKENS,
    OPENAI_EMBEDDING_MODEL,
)
from investment_research.modules.documents.domain import DocumentCategory
from investment_research.modules.operations.application import (
    ProviderCostPolicy,
    ProviderOperationAttempt,
)
from investment_research.modules.operations.domain import (
    ProviderOperationErrorCode,
    ProviderOperationKind,
    ProviderUsage,
)
from investment_research.modules.operations.persistence import ProviderOperationRow
from investment_research.modules.processing.application import M1_PROCESSING_PROFILE
from investment_research.modules.search.application import validate_embedding_response
from investment_research.modules.search.contracts import (
    EmbeddingPurpose,
    EmbeddingRequest,
    EmbeddingResult,
)
from investment_research.modules.search.ports import SearchProviderTransientError
from investment_research.settings import load_api_settings, load_worker_settings

PROFILE = M1_PROCESSING_PROFILE.embedding_config_version
PRICE = ProviderCostPolicy(OPENAI_EMBEDDING_INPUT_MICRO_USD_PER_MILLION_TOKENS, 0)
type ParserTrial = Literal["b22f", "b22l", "b22o", "b22o2", "b22r"]
# These trials may resend a transiently failed batch within the same ceiling.
RETRYING = ("b22o2", "b22r")
CAP = 170_000
HYBRID_CAP = 100_000
THREE_ARM_CAP = 260_000
RESTART_CAP = 220_000  # Leave 40,000 for the interrupted run, including its failed request.


def ceiling(hybrid: bool, parser_trial: ParserTrial | None) -> int:
    if parser_trial == "b22o2":
        return RESTART_CAP
    if parser_trial == "b22o":
        return THREE_ARM_CAP
    return HYBRID_CAP if hybrid and parser_trial is None else CAP


def maximum(request: EmbeddingRequest) -> ProviderUsage:
    return ProviderUsage(
        input_units=sum(len(i.text.encode()) for i in request.inputs), output_units=0
    )


def correlation_for(
    workspace: UUID,
    role: EmbeddingPurpose,
    *,
    hybrid: bool = False,
    pdf_only: bool = False,
    parser_trial: ParserTrial | None = None,
) -> UUID:
    if parser_trial is not None:
        if hybrid or pdf_only or parser_trial not in ("b22f", "b22l", "b22o", "b22o2", "b22r"):
            raise ValueError("profile")
        return uuid5(NAMESPACE_URL, f"paired-129-v1/parser-{parser_trial}-v1/{workspace}/{role}")
    if pdf_only and not hybrid:
        raise ValueError("profile")
    trial = "hybrid-pdf-only-1" if pdf_only else "hybrid-1" if hybrid else "dense-1"
    return uuid5(NAMESPACE_URL, f"paired-129-v1/{trial}/{workspace}/{role}")


def run(
    app: ApiContainer | WorkerContainer,
    *,
    check: bool = False,
    document_cache: bool = False,
    hybrid: bool = False,
    pdf_only: bool = False,
    parser_trial: ParserTrial | None = None,
) -> None:
    if parser_trial and document_cache:
        raise ValueError("profile")
    query = isinstance(app, ApiContainer)
    cache = None
    if document_cache:
        if query:
            raise ValueError("scope")
        # The probe can also run against older uncached worker images.
        from investment_research.infrastructure.database.embedding_cache import (
            PostgresDocumentEmbeddingCache,
        )
        from investment_research.infrastructure.health import PostgreSQLReadinessProbe
        from investment_research.modules.search.embedding_cache import CacheScope, embed_documents

        if not PostgreSQLReadinessProbe(app.database_engine).is_ready():
            raise ValueError("cache_schema")
        cache = PostgresDocumentEmbeddingCache(app.session_factory)
    provider = (
        app.query_embedding_provider if isinstance(app, ApiContainer) else app.embedding_provider
    )
    executor = app.provider_operation_executor
    if (
        app.settings.environment != "development"
        or app.settings.runtime_location != "container"
        or provider is None
        or executor is None
        or provider.embedding_config_version != PROFILE
        or provider.model != OPENAI_EMBEDDING_MODEL
        or provider.client.max_retries != 0
    ):
        raise ValueError("profile")
    ctx = app.identity_context_provider.resolve()
    role = EmbeddingPurpose.QUERY if query else EmbeddingPurpose.DOCUMENT
    operation = (
        ProviderOperationKind.ARCHIVE_QUERY_EMBEDDING
        if query
        else ProviderOperationKind.DOCUMENT_EMBEDDING
    )
    correlation = correlation_for(
        ctx.workspace_id, role, hybrid=hybrid, pdf_only=pdf_only, parser_trial=parser_trial
    )
    with app.database_engine.connect() as db:
        # Keep a process-scoped lock across reservations. A second invocation must
        # stop even after an interrupted trial with a single charged batch.
        if not db.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": correlation.int % (2**63)}
        ) or db.scalar(
            select(ProviderOperationRow.id)
            .where(
                ProviderOperationRow.workspace_id == ctx.workspace_id,
                ProviderOperationRow.correlation_id == correlation,
            )
            .limit(1)
        ):
            raise ValueError("duplicate")
        print(
            f"READY {ctx.workspace_id} {role} {PROFILE} {PRICE.input_micro_usd_per_million_units}",
            flush=True,
        )
        if check:
            return
        allowance = int(sys.stdin.readline())
        if not 0 < allowance <= ceiling(hybrid, parser_trial):
            raise ValueError("allowance")
        for line in sys.stdin:
            owner, body = line.split(" ", 1)
            request = EmbeddingRequest.model_validate_json(body)
            if (
                request.embedding_config_version != PROFILE
                or any(i.purpose != role for i in request.inputs)
                or query != (owner == "-")
            ):
                raise ValueError("scope")
            run_id = None if query else UUID(owner)
            if run_id is not None and not db.scalar(
                text("""
                SELECT 1 FROM chunk_sets s JOIN documents d
                ON d.workspace_id=s.workspace_id AND d.current_version_id=s.document_version_id
                WHERE s.workspace_id=:workspace AND s.processing_run_id=:run AND s.is_active
                AND d.lifecycle_state='ACTIVE'
                """),
                {"workspace": ctx.workspace_id, "run": run_id},
            ):
                raise ValueError("inactive")

            def paid(req: EmbeddingRequest, owner_id: UUID | None = run_id) -> EmbeddingResult:
                nonlocal allowance
                usage = maximum(req)
                allowance -= PRICE.cost_for(usage)
                if allowance < 0:
                    raise ValueError("cap")
                return executor.execute(
                    ctx,
                    ProviderOperationAttempt(
                        correlation_id=correlation,
                        research_request_id=None,
                        processing_run_id=owner_id,
                        operation=operation,
                        provider="openai",
                        model=provider.model,
                        configuration_version=PROFILE,
                        maximum_usage=usage,
                        cost_policy=PRICE,
                    ),
                    lambda: validate_embedding_response(req, provider.embed(req)),
                    lambda value: value.usage,
                    lambda _: ProviderOperationErrorCode.UNAVAILABLE,
                )

            if cache is not None and run_id is not None:
                result = embed_documents(
                    cache,
                    CacheScope(ctx, run_id),
                    request,
                    provider="openai",
                    model=provider.model,
                    embed_missing=paid,
                )
            else:
                try:
                    result = paid(request)
                except SearchProviderTransientError:
                    if parser_trial not in RETRYING:
                        raise
                    # The controller owns the single retry counter across both roles.
                    print("TRANSIENT", flush=True)
                    continue
            print(result.model_dump_json(), flush=True)


def main() -> None:
    if os.environ.get("CI") or sys.stdin.isatty() or sys.stdout.isatty():
        raise ValueError("private pipe required")
    args = sys.argv[1:]
    check = args[-1:] == ["--check"]
    if check:
        args = args[:-1]
    document_cache = args[-1:] == ["--document-cache"]
    if document_cache:
        args = args[:-1]
    parser_trial: ParserTrial | None = None
    if args[-1:] == ["--parser-b22f"]:
        parser_trial = "b22f"
    elif args[-1:] == ["--parser-b22l"]:
        parser_trial = "b22l"
    elif args[-1:] == ["--parser-b22o"]:
        parser_trial = "b22o"
    elif args[-1:] == ["--parser-b22o2"]:
        parser_trial = "b22o2"
    elif args[-1:] == ["--parser-b22r"]:
        parser_trial = "b22r"
    if parser_trial:
        args = args[:-1]
    pdf_only = args[-1:] == ["--pdf-only"]
    hybrid = pdf_only or args[-1:] == ["--hybrid"]
    if hybrid:
        args = args[:-1]
    if args == ["--api"] and not document_cache:
        with closing(build_api_container(load_api_settings(env_file=None))) as api:
            run(api, check=check, hybrid=hybrid, pdf_only=pdf_only, parser_trial=parser_trial)
    elif args == ["--worker"]:
        settings = load_worker_settings(env_file=None)
        sec = None
        # Mirror create_worker_application without importing its Celery entry point.
        if settings.sec is not None and (
            settings.sec.mode == "pdf" or settings.sec.permits_html(settings)
        ):
            if settings.sec_category is None:
                raise ValueError("category")
            sec = SecWorkerOptions(
                settings.sec.client,
                DocumentCategory(settings.sec_category),
                settings.max_parser_request_bytes,
            )
        with closing(build_worker_container(settings, sec=sec)) as worker:
            run(
                worker,
                check=check,
                hybrid=hybrid,
                pdf_only=pdf_only,
                document_cache=document_cache,
                parser_trial=parser_trial,
            )
    else:
        raise ValueError("role")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        reason = type(error).__name__
        if type(error) is ValueError and str(error) in {
            "profile",
            "duplicate",
            "category",
            "cache_schema",
            "scope",
            "inactive",
            "cap",
            "allowance",
        }:
            reason = str(error)
        print("STOP " + reason, flush=True)
        raise SystemExit(1) from None
