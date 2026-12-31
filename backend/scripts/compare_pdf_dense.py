"""One fixed paired exact cosine trial. Default to a local cost preview."""

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from time import perf_counter, sleep
from uuid import UUID, uuid4

from investment_research.modules.evidence.contracts import BoundCandidate
from investment_research.modules.search.application import validate_embedding_response
from investment_research.modules.search.contracts import (
    M1_EMBEDDING_BATCH_LIMIT,
    M1_EMBEDDING_CHARACTER_LIMIT,
    M1_EMBEDDING_DIMENSIONS,
    EmbeddingInput,
    EmbeddingPurpose,
    EmbeddingRequest,
    EmbeddingResult,
)
from scripts import pdf_embedding_probe as probe
from scripts.compare_pdf_chunking import Rows, candidates, evaluate, paired_results
from scripts.pdf_comparison_corpus import (
    SCOPE,
    Question,
    _execute,
    cohort,
    fingerprint,
    paired_cohort,
    read_archive,
)

CORPUS = "9e2c374f7b1de58d832be7c568aeb9820f82c713e7d619aa99464b6ab7cee365"
QUESTIONS = "8ca2c3ff93ed64c5bfd6c2b8674e5586cf3d03d87b3cd423b177b6695b3a13fb"
type Batch = tuple[UUID | None, EmbeddingRequest]
type Vector = tuple[float, ...]
type Channel = Callable[[UUID | None, EmbeddingRequest], EmbeddingResult]


def batches(groups: dict[UUID | None, dict[str, UUID]]) -> list[Batch]:
    result: list[Batch] = []
    for run, texts in groups.items():
        pending: list[EmbeddingInput] = []
        size = 0
        for value, key in texts.items():
            if (
                len(pending) == M1_EMBEDDING_BATCH_LIMIT
                or size + len(value) > M1_EMBEDDING_CHARACTER_LIMIT
            ):
                result.append(
                    (
                        run,
                        EmbeddingRequest(
                            inputs=tuple(pending), embedding_config_version=probe.PROFILE
                        ),
                    )
                )
                pending = []
                size = 0
            purpose = EmbeddingPurpose.DOCUMENT if run else EmbeddingPurpose.QUERY
            pending.append(EmbeddingInput(input_id=key, text=value, purpose=purpose))
            size += len(value)
        if pending:
            result.append(
                (
                    run,
                    EmbeddingRequest(inputs=tuple(pending), embedding_config_version=probe.PROFILE),
                )
            )
    return result


def estimate(plan: list[Batch]) -> int:
    return sum(probe.PRICE.cost_for(probe.maximum(req)) for _, req in plan)


def unit(values: Vector) -> Vector:
    norm = math.hypot(*values)
    if not norm or not math.isfinite(norm):
        raise ValueError("invalid vector norm")
    return tuple(value / norm for value in values)


def rank(queries: list[Vector], vectors: list[Vector]) -> Rows:
    rows = []
    for query in queries:
        start = perf_counter()
        scores = [math.sumprod(query, v) for v in vectors]
        # Python sort is stable, so ties use the same ordinal as the lexical lanes.
        order = sorted(range(len(scores)), key=scores.__getitem__, reverse=True)[:20]
        rows.append((order, (perf_counter() - start) * 1000))
    return rows


class TrialStoppedError(RuntimeError):
    """Only contain fixed diagnostic codes, never provider messages or texts."""


class TransientBatchError(TrialStoppedError):
    """The probe booked the failed attempt and can accept another request."""


def running_container(service: str) -> str:
    """Resolve just one running service in the same project as the archive."""
    result = subprocess.run(
        ["docker", "compose", "ps", "--status", "running", "-q", service],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        timeout=20,
    )
    if result.returncode:
        raise TrialStoppedError("compose_lookup_failed")
    identifier = result.stdout.strip()
    if not identifier:
        raise TrialStoppedError("service_not_running")
    if not re.fullmatch(rb"[0-9a-f]{12,64}", identifier):
        raise TrialStoppedError("ambiguous_container")
    return identifier.decode("ascii")


def command(
    service: str,
    hybrid: bool = False,
    pdf_only: bool = False,
    *,
    parser_trial: probe.ParserTrial | None = None,
) -> list[str]:
    return [
        "docker",
        "exec",
        "-i",
        running_container(service),
        "/app/.venv/bin/python",
        "-u",
        "-c",
        Path(probe.__file__).read_text(),
        f"--{service}",
        *([f"--parser-{parser_trial}"] if parser_trial else []),
        *(["--pdf-only"] if pdf_only else ["--hybrid"] if hybrid else []),
    ]


def startup_failure(result: subprocess.CompletedProcess[bytes]) -> str:
    # Exceptions during imports precede the probe's own exception handling.
    # Return only fixed categories and numeric exit codes, never raw subprocess output.
    details = ((result.stderr or b"") + result.stdout).lower()
    for marker, category in (
        (b"modulenotfounderror:", "missing_module"),
        (b"importerror:", "import_error"),
        (b"syntaxerror:", "syntax_error"),
        (b"executable file not found", "missing_executable"),
        (b"no such file or directory", "missing_file"),
        (b"permission denied", "permission_denied"),
        (b"not running", "service_not_running"),
        (b"no such container", "container_missing"),
        (b"unknown flag", "docker_arguments"),
        (b"traceback (most recent call last)", "python_startup_error"),
    ):
        if marker in details:
            return category
    return f"startup_exit_{result.returncode}"


def ready(service: str) -> str:
    role = EmbeddingPurpose.QUERY if service == "api" else EmbeddingPurpose.DOCUMENT
    return f"READY {SCOPE} {role} {probe.PROFILE} {probe.PRICE.input_micro_usd_per_million_units}"


def reason(line: str) -> str:
    code = line.strip().removeprefix("STOP ")
    if line.startswith("STOP ") and code in {
        "profile",
        "duplicate",
        "category",
        "cache_schema",
        "scope",
        "inactive",
        "cap",
        "allowance",
        "ValueError",
        "ValidationError",
        "OperationalError",
        "ProgrammingError",
        "RuntimeError",
        "RagConfigurationError",
        "ProviderBudgetExceededError",
        "OpenAIEmbeddingProviderConfigurationError",
        "SearchProviderTransientError",
        "SearchProviderConfigurationError",
        "SearchProviderContractError",
    }:
        return code
    return "unexpected_response" if line else "no_response"


def diagnose(
    *, hybrid: bool = False, pdf_only: bool = False, parser_trial: probe.ParserTrial | None = None
) -> dict[str, object]:
    # Scope the check to the two original trial identifiers, including interrupted calls.
    correlation = partial(
        probe.correlation_for, SCOPE, hybrid=hybrid, pdf_only=pdf_only, parser_trial=parser_trial
    )
    ids = ",".join(
        f"'{correlation(role)}'" for role in (EmbeddingPurpose.QUERY, EmbeddingPurpose.DOCUMENT)
    )
    raw = _execute(f"""
        BEGIN READ ONLY;
        SELECT json_build_object('reservations',count(*),
            'succeeded',count(*) FILTER (WHERE state='SUCCEEDED'),
            'failed',count(*) FILTER (WHERE state='FAILED'),
            'pending',count(*) FILTER (WHERE state='STARTED'),
            'recorded_micro_usd',coalesce(sum(actual_cost_micro_usd),0),
            'pending_micro_usd',coalesce(sum(reserved_cost_micro_usd)
                FILTER (WHERE state='STARTED'),0))
        FROM provider_operations WHERE workspace_id='{SCOPE}' AND correlation_id IN ({ids});
        ROLLBACK;
    """)
    totals = json.loads(raw)
    if not isinstance(totals, dict) or any(type(v) is not int or v < 0 for v in totals.values()):
        raise TrialStoppedError("invalid accounting result")
    checks = {}
    for service in ("api", "worker"):
        try:
            result = subprocess.run(
                [*command(service, hybrid, pdf_only, parser_trial=parser_trial), "--check"],
                cwd=Path(__file__).resolve().parents[2],
                input=b"",
                capture_output=True,
                timeout=60,
            )
        except subprocess.TimeoutExpired:
            checks[service] = "startup_timeout"
            continue
        except TrialStoppedError as error:
            checks[service] = str(error)
            continue
        line = result.stdout.decode(errors="replace").strip()
        if result.returncode == 0 and line == ready(service):
            checks[service] = "ready"
        elif line.startswith("STOP "):
            checks[service] = reason(line)
        else:
            checks[service] = startup_failure(result)
    return {"accounting": totals, "checks": checks, "live": False}


@contextmanager
def channel(
    service: str,
    allowance: int,
    hybrid: bool = False,
    pdf_only: bool = False,
    *,
    document_cache: bool = False,
    parser_trial: probe.ParserTrial | None = None,
) -> Iterator[Channel]:
    with subprocess.Popen(
        [
            *command(service, hybrid, pdf_only, parser_trial=parser_trial),
            *(["--document-cache"] if document_cache else []),
        ],
        cwd=Path(__file__).resolve().parents[2],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
    ) as process:
        writer, reader = process.stdin, process.stdout
        if writer is None or reader is None:
            raise RuntimeError("pipe unavailable")
        handshake = reader.readline().strip()
        if handshake != ready(service):
            raise TrialStoppedError(f"{service} preflight {reason(handshake)}")
        print(allowance, file=writer, flush=True)

        def invoke(owner: UUID | None, request: EmbeddingRequest) -> EmbeddingResult:
            print(owner or "-", request.model_dump_json(), file=writer, flush=True)
            line = reader.readline()
            if parser_trial in probe.RETRYING and line.strip() == "TRANSIENT":
                raise TransientBatchError(f"{service} transient error")
            if not line or line.startswith("STOP "):
                raise TrialStoppedError(f"{service} embedding {reason(line)}")
            return EmbeddingResult.model_validate_json(line)

        yield invoke
        writer.close()
        if process.wait(timeout=30):
            raise TrialStoppedError(f"{service} shutdown")


def compare_dense(
    layouts: tuple[list[BoundCandidate], ...],
    questions: list[Question],
    *,
    live: bool,
    hybrid_rows: list[Rows] | None = None,
    pdf_only: bool = False,
    document_cache: bool = False,
    parser_owners: dict[UUID, UUID] | None = None,
    parser_trial: probe.ParserTrial | None = None,
) -> dict[str, object]:
    # Only reuse identical inputs of the same role and processing run.
    if len(layouts) != (3 if parser_trial in ("b22o", "b22o2") else 2):
        raise ValueError("unexpected comparison arm count")
    if (parser_owners is None) != (parser_trial is None):
        raise ValueError("unbound parser comparison")
    if parser_owners is not None and (pdf_only or document_cache or hybrid_rows is None):
        raise ValueError("invalid parser comparison")

    def owner_for(c: BoundCandidate) -> UUID:
        if parser_owners is not None:
            return parser_owners[c.source.document_version_id]
        return c.members[0].block.processing_run_id

    groups: dict[UUID | None, dict[str, UUID]] = defaultdict(dict)
    query_ids = [groups[None].setdefault(q.case.question, uuid4()) for q in questions]
    chunk_ids = [
        [groups[owner_for(c)].setdefault(c.source.text, uuid4()) for c in chunks]
        for chunks in layouts
    ]
    hybrid = hybrid_rows is not None
    if pdf_only and not hybrid:
        raise ValueError("PDF comparison requires both lanes")
    cap = probe.ceiling(hybrid, parser_trial)
    plan = batches(groups)
    total = estimate(plan)
    query_budget = estimate([b for b in plan if b[0] is None])
    worker_budget = total - query_budget
    retries = 0
    if parser_trial in probe.RETRYING:
        # Separate pipes have separate allowances. Reserve the worst case on
        # both channels, but never send more than two extra batches in total.
        retries = 2
        margin = retries * max((estimate([b]) for b in plan), default=0)
        query_budget += margin
        worker_budget += margin
        total = query_budget + worker_budget
    report: dict[str, object] = {
        "policy": "paired-exact-cosine-v1",
        "profile": probe.PROFILE,
        "dimensions": M1_EMBEDDING_DIMENSIONS,
        "questions": len(questions),
        "layout_vectors": list(map(len, layouts)),
        "unique_inputs": sum(len(g) for g in groups.values()),
        "batches": len(plan),
        "maximum_micro_usd": total,
        "cap_micro_usd": cap,
        "activation": "blocked",
        "provider_cost_micro_usd": 0,
        "live": live,
        "answer_numeric_accuracy": None,
        "unsupported_claims": None,
    }
    if not live:
        return report
    if not 0 < query_budget < total <= cap or os.environ.get("CI"):
        raise ValueError("live gate")
    print(f"Planned {len(plan)} batches, maximum {total} micro-USD", file=sys.stderr, flush=True)
    vectors = {}
    cost = 0
    start = perf_counter()
    open_channel = (
        partial(channel, parser_trial=parser_trial) if parser_owners is not None else channel
    )
    legacy_hybrid = hybrid and parser_owners is None
    with (
        open_channel("api", query_budget, legacy_hybrid, pdf_only) as api,
        open_channel(
            "worker", worker_budget, legacy_hybrid, pdf_only, document_cache=document_cache
        ) as worker,
    ):
        for i, (owner, request) in enumerate(plan, 1):
            send = worker if owner else api
            while True:
                try:
                    result = validate_embedding_response(request, send(owner, request))
                    break
                except TransientBatchError:
                    if not retries:
                        raise
                    retries -= 1
                    print(
                        f"Retrying batch {i}, {retries} retries left", file=sys.stderr, flush=True
                    )
                    sleep(10 if retries else 30)
            cost += probe.PRICE.cost_for(result.usage)
            if cost > total:
                raise ValueError("invalid cost")
            for v in result.vectors:
                vectors[v.input_id] = unit(v.values)
            if i % 50 == 0 or i == len(plan):
                print(f"Embedded batches {i}/{len(plan)}", file=sys.stderr, flush=True)
    if parser_trial in probe.RETRYING:
        report["extra_attempts"] = 2 - retries
    report["embedding_seconds"] = round(perf_counter() - start, 3)
    report["provider_cost_micro_usd"] = cost
    queries = [vectors[key] for key in query_ids]
    results = []
    for i, layout in enumerate(layouts):
        rows = rank(queries, [vectors[key] for key in chunk_ids[i]])
        if hybrid_rows is not None:
            hybrid_rows.append(rows)
        else:
            results.append(evaluate(layout, questions, bool(i), rows))
    if hybrid_rows is not None:
        return report
    return report | paired_results(results[0], results[1])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--paired-129", required=True, action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live-approved-170000", action="store_true")
    mode.add_argument(
        "--diagnose", action="store_true", help="Check reservations and startup without embedding"
    )
    parser.add_argument(
        "--document-cache",
        action="store_true",
        help="Reuse document vectors in PostgreSQL for an approved live trial",
    )
    args = parser.parse_args()
    if args.document_cache and not args.live_approved_170000:
        parser.error("--document-cache requires an approved live capture")
    if args.diagnose:
        print(json.dumps(diagnose(), indent=2))
        return
    versions, questions = cohort()
    selected = paired_cohort(versions, questions)
    docs = read_archive(selected)
    if (
        fingerprint(docs) != CORPUS
        or hashlib.sha256("".join(q.case.model_dump_json() for q in questions).encode()).hexdigest()
        != QUESTIONS
    ):
        raise ValueError("changed cohort")
    old = [c for d in docs for c in candidates(d, False)]
    new = [c for d in docs for c in candidates(d, True)]
    result = compare_dense(
        (old, new), questions, live=args.live_approved_170000, document_cache=args.document_cache
    )
    if args.live_approved_170000 and fingerprint(read_archive(selected)) != CORPUS:
        raise ValueError("changed archive")
    print(json.dumps({"corpus": CORPUS, **result}, indent=2))


if __name__ == "__main__":
    try:
        main()
    except TrialStoppedError as failure:
        raise SystemExit(f"Dense trial stopped ({failure}). Do not retry.") from None
    except subprocess.CalledProcessError:
        raise SystemExit(
            "Local archive unavailable. Check Docker. Do not retry a paid run."
        ) from None
    except Exception as error:
        raise SystemExit(f"Dense trial stopped ({type(error).__name__}). Do not retry.") from None
