# Backend Scripts

This directory contains small, reviewable development utilities. Scripts support the application but are not imported by runtime request handlers.

## Contents

| File                          | Responsibility                                                                           |
| ----------------------------- | ---------------------------------------------------------------------------------------- |
| `__init__.py`                 | Makes development commands importable for tests and `python -m` execution.               |
| `follow_up_validation.py`     | Checks experimental rewrites and returns content-free decision codes.                    |
| `follow_up_holdout.py`        | Validates the separate synthetic holdout and estimates routing with a local mock.          |
| `follow_up_live.py`           | Runs the opt-in, budgeted Luna trial on the pinned synthetic follow-up dataset.          |
| `follow_up_optimized.py`      | Compares revised local follow-up rules against earlier versions on both regressions.      |
| `follow_up_rules.py`          | Tests narrow period and issuer substitutions for offline variant C.                      |
| `follow_up_benchmark.py`      | Scores follow-up resolution variants offline on the frozen synthetic P2.5 benchmark.     |
| `docker_secrets.py`           | Creates portable read-only Compose secret files inside a private temporary directory.    |
| `compose_health.py`           | Requires an existing isolated service to become healthy within one bounded deadline.     |
| `export_openapi.py`           | Exports the FastAPI OpenAPI document or verifies that the committed snapshot is current. |
| `reset_local.py`              | Recreates only the fixed local Compose runtime after exact confirmation.                 |
| `seed_m0_0.py`                | Idempotently creates the two deterministic synthetic M0.0 workspaces.                    |
| `verify_backend.py`           | Runs all deterministic backend static checks and unit tests.                             |
| `verify_backend_images.py`    | Builds and exercises every backend image target in an isolated runtime.                  |
| `verify_m0_runtime.py`        | Proves the complete fixture journey through the production-shaped M0 runtime.            |
| `verify_m1_runtime.py`        | Verifies the isolated PDF and text fixture journey and browser acceptance.                |
| `verify_m1_provider_smoke.py` | Runs one explicit, bounded M1 external-provider compatibility smoke.                     |
| `plan_m1_5_live_baseline.py`  | Validates the approved M1.5 preflight and bounds sequential invocation reservations.      |
| `compare_m1_5_retrieval.py`   | Scores paired M1/RRF offline contexts from identical qualified lanes without answer-quality claims. |
| `compare_evidence_support.py` | Compares individual and batched support judgments on fixed synthetic inputs. |
| `m1_5_live_providers.py`      | Wraps existing provider ports with reservations and content-free usage records.          |
| `m1_5_live_diagnostics.py`    | Classifies failures using fixed categories and allowlisted adapter metadata only.        |
| `m1_5_local_output.py`        | Displays opt-in synthetic model proposals and decisions only in a local interactive terminal. |
| `m1_5_live_index.py`          | Owns a fresh bounded evaluation namespace and verifies scoped cleanup.                   |
| `m1_5_live_runner.py`         | Measures the frozen corpus through canonical M1 research and persisted-answer readback.  |
| `m1_5_live_runtime.py`        | Owns disposable PostgreSQL and role-specific provider clients for evaluation.            |
| `m1_5_live_settings.py`       | Loads only evaluation providers and budget, including existing local Compose secret files. |
| `verify_m1_5_live_baseline.py` | Defaults to free preflight; paid evaluation requires explicit execution and confirmations. |
| `verify_object_storage.py`    | Exercises SeaweedFS S3 contracts in an isolated internal Docker network.                 |
| `verify_parser_isolation.py`  | Exercises the final parser image, protocol, resources, and network isolation.            |
| `verify_ocr_isolation.py`     | Reads a synthetic scan through the real parser and OCR service and checks the isolation of the latter. |
| `compare_pdf_paths.py` and `pdf_path_probe.py` | Compare the PDF path of today with the new parts, from import to checked answer, in [disposable projects](../../eval/visual-evidence.md#whole-path-old-against-new). `--round 2` asks the [second set](../../eval/visual-evidence.md#second-round). `--live` needs separate approval. |
| `compare_company_search.py` | Counts the needed pages that the search finds with and without the [search of named companies](../../eval/visual-evidence.md#company-search). `--pypdf` uses the PDF path of the application today. `--luna` also compares which pages Luna selects. `--live` calls OpenAI and needs separate approval. |
| `verify_sec_html_import.py`   | Runs the [private SEC HTML acceptance](../../docs/17-sec-edgar-implementation-plan.md#blocks-6266--text-import-behind-the-activation-gate) in a disposable Compose project. |
| `sec_html_import_probe.py`    | Checks capture, reuse, retained text and purge inside the acceptance worker only. |
| `verify_sec_corpus.py` and `sec_corpus_fetch.py` | Collect a fixed sample of public filings with explicit approval and verify the [local SEC corpus](../../docs/17-sec-edgar-implementation-plan.md#block-67--local-sec-test-corpus) offline. |
| `compare_sec_corpus.py` | Run an approved isolated Chromium comparison on the saved originals. |
| `verify_paths.py`             | Runs deterministic checks for explicitly selected backend Python files.                  |
| `verify_postgres.py`          | Runs migrations, seeds, and integration tests in an isolated disposable PostgreSQL.      |
| `verify_queue_recovery.py`    | Proves stopped-Redis capture, outbox/worker-loss recovery, and synthetic-source cleanup. |
| `queue_expired_execution_probe.py` | Guarded container-only fixture for live-fence rejection and expired-run outbox recovery; invoked only by the queue verifier. |
| `verify_runtime_cleanup.py`   | Fails when runtime verification leaves a scoped Docker resource behind.                 |

The M1.5 evaluation commands, fixture provenance, output schema, and opt-in boundaries are
documented in the [corpus guide](../../fixtures/m1_5/README.md#opt-in-live-baseline). The live
runner is a development tool and reuses the synthetic integration fixture builders; normal
application request handlers never import it. Required CI uses deterministic test ports, not
live keys or paid calls.

Both live-plan commands accept `--retrieval-policy m1|rrf|rrf_rerank`, defaulting to M1. The runner resolves
that frozen profile into the canonical retrieval service and records its actual selector version
in the admission plan, v2 observations, and summary. Budgets, prompts, model choices, provider
permissions, and the application default are unchanged. Free preflight never loads keys; live
execution still requires explicit confirmations. Reranking additionally requires its dedicated key
and allowance confirmation; see the [reranking guide](#standalone-m15-reranking-configuration-preparation).
Separate live runs are not a paired snapshot
comparison. See the [live selector guide](../../fixtures/m1_5/README.md#live-selector-experiment).

The paired retrieval comparison uses the existing PostgreSQL verifier and optional
`INVESTMENT_RESEARCH_M1_5_RRF_COMPARISON_OUTPUT` path. Its integration test retrieves once per case
and supplies the same canonical lanes to the frozen M1 and RRF selectors. The scorer checks the
reviewed corpus, reports evidence availability and context-order changes, and never changes the
application default. Generation, support evaluation, provider cost, and browser behavior are not
measured. See the [paired comparison guide](../../fixtures/m1_5/README.md#paired-m1rrf-offline-comparison)
for the verified workflow, observations, and limitations.

The evidence-support comparison previews its budget without credentials by default. Its live
mode measures support judgments on fixed statements and citations.
[Benchmark commands](../../docs/development.md#compare-individual-and-batched-evidence-checks)

## Follow-up experiment baseline

The D1.3 and D1.4 follow-up results, including variants B, C, D, D-prime, C+, and E, were
produced against the production resolver at commit `7867636`. To reproduce them, check out that
commit; its scripts and ledgers belong together.

Since D1.5a, the production resolver contains the deterministic rules first evaluated as
variant E, with company names taken from the workspace's registered companies. Variant B
therefore changed meaning: it now runs the current production resolver without a company
directory, and C, D-prime, C+, and E build on it. Label every new report with its commit and
never compare it with historical B, C, or D-prime results without stating the baseline change.

The D1.3 veto experiment (`adaptive_follow_up.py`) and the veto variants D in the benchmark and
the live trial were removed in D1.5a. Every input their gate admitted is now resolved
deterministically, so they could no longer reach an adapter. Historical ledgers may still list
D attempts; the live runner reports them but cannot replay or extend them.

The requirements for a production rewrite remain: claim one operation per workspace and
submission key after replay and position checks, never dispatch on preview, history reads, or
retries, reserve the maximum cost in the provider ledger before dispatch with network I/O outside
any transaction, settle actual usage once including rejected output, recheck permissions, turn
position, and source availability before accepting a result, retain no raw model payload, and
create no turn for a clarification.

## Follow-up resolution benchmark

`follow_up_benchmark.py` compares follow-up resolution variants on the frozen synthetic cases in
[`fixtures/p2_5_follow_up`](../../fixtures/p2_5_follow_up/README.md). It never retrieves, calls a
provider, or reads keys. Each variant builds its own history: a proceeding turn is recorded with
its own search question and scope, and a clarification records nothing. Variant A sends the
question unchanged with the client's last filters; variant B is the current production resolver
without a company directory, with the preview's source-availability check. C adds limited
English pronoun, half-year and subject substitutions. Its directory lists the four synthetic
issuers and has no access to the expected answers. P is the production resolver with the
companies a workspace lookup would report, taken from the same synthetic directory; a unit test
holds its regression floor on both frozen datasets. The default comparison remains A,B. See the
[baseline change](#follow-up-experiment-baseline) before comparing with earlier reports.

```bash
cd backend && uv run python -m scripts.follow_up_benchmark --validate-only
```

```bash
cd backend && uv run python -m scripts.follow_up_benchmark --variants A,B,C,P
```

The second command writes `results.jsonl` (run metadata, one record per variant and turn, and
per-variant summaries) and `report.md` to a new directory under the gitignored
`output/follow-up-eval/`. Metrics cover intent resolution, clarifications, context inheritance,
filter preservation, unlicensed words, standalone regressions, provider calls, usage, and
latency. Running chats are listed separately and excluded before resolution. See the
[versioned scoring rules](../../fixtures/p2_5_follow_up/README.md#version-2-review-before-the-first-comparison)
for the reference checks and conditional expectations. Retrieval evidence coverage is reported as not measured, and mocked usage is labelled
simulated. Keep results out of tracked documentation.

## Opt-in synthetic Luna trial

The separate `follow_up_live` runner compares B and C with D-prime (Luna proposes wording after
C leaves an ambiguous reference). The historical runs also included the retired veto variant D.
It accepts only the reviewed v2 dataset digest. The trial sends the two synthetic questions
and instructions, without any archive access, answers, filters or reference labels.
It never runs from the application or CI.

From `backend/`, run `uv run --locked python -m scripts.follow_up_live` for preflight only.
The paid invocation requires an approved budget and the development Compose runtime:

```bash
uv run --locked python -m scripts.follow_up_live --execute --confirm-public-synthetic
```

The runner caps D-prime at sixteen dispatches. The reservation assumes
$0.10 input and $0.50 output per million tokens, with a conservative local input check
and 512 output tokens. Recheck rates before a new trial. The trial has its own $0.01
cap, independent of application billing. The default SDK retry count is overridden to zero.

Keep `output/follow-up-eval/live-d0d6eb984339/ledger.sqlite3` in place. Rerunning the
same command replays prior entries. A missing usage record stops the run and retains the
reservation. Check the provider before resuming. Unsettled entries fall back to clarification
on resume and cannot be billed again by the same ledger. Each completed report directory
contains `report.md`, `results.jsonl` and `attempts.jsonl`. Check the latter for original
call latency and unresolved charges before interpreting quality. Review accepted rewrites
manually. Lexical checks alone cannot prove semantic equivalence or retrieval quality.

### Separate holdout trial

From `backend/`, run `uv run --locked python -m scripts.follow_up_live --holdout` for preflight.
To execute the approved 50-case comparison with a development Docker runtime:

```bash
uv run --locked python -m scripts.follow_up_live --holdout --execute --confirm-public-synthetic
```

Only D-prime may dispatch. B, C and C+ stay offline. The limit is 12 calls with a combined
reservation of 5,472 micro-USD at the rates above, within the separate 10,000 micro-USD cap.
Keep `output/follow-up-eval/live-holdout-cba3dcb468ea/ledger.sqlite3` for replay. A different
fixture digest fails validation. The holdout shares no reservations with the original trial.

### Isolated diagnostic repeat

Run `uv run --locked python -m scripts.follow_up_live --holdout --diagnostic` from
`backend/` to preflight the five selected synthetic cases. Append
`--execute --confirm-public-synthetic` only for an approved new paid trial. Its five
reservations total at most 2,280 micro-USD at the rates above. Normal runs continue to
discard rejected wording.

This explicit opt-in retains up to 2,048 characters of each proposed rewrite, including
rejected text, in the ignored `output/follow-up-eval/diagnostic-cba3dcb468ea/` ledger.
Each completed diagnostic writes a local `diagnostics.jsonl` with the synthetic inputs,
reference, new proposal, validation outcome and usage. Keep the ledger for replay.
These new samples cannot recover prior model responses or establish a new benchmark score.

### Topic changes and diagnostics

For new D-prime attempts only, a self-contained question about a named issuer's disclosure
can proceed unchanged without contacting the adapter. Pinned sources, unresolved pronouns
and unavailable scope disable this shortcut. Existing reservations take precedence.
For a cross-year impact question, validation checks the prior subject and source year
before the impact phrase, then the requested target year and metric. Ordinary year
replacement still excludes stale years. These rules apply only to the offline trial.

Each new attempt records a content-free `reason` in the local ledger and
`attempts.jsonl`. The report groups these codes by variant. A model clarification
(`model_clarified`) differs from a local check such as `period_mismatch`, an incomplete
response, or a timeout. No rejected proposal text is retained. The ledger adds a nullable
column when opening older runs. Historical accepted proposals remain accepted. Other
settled entries without a recorded reason are marked `legacy_unknown`. Replay does not
re-evaluate old attempts or measure gains from a changed rule.

### Final offline comparison

From `backend/`, run `uv run --locked python -m scripts.follow_up_optimized`. This writes
separate regression reports for both known datasets under the ignored output directory.
E compares local rules for relative quarters, explicit year ranges, cross-period impact
questions and independent disclosures. It also distinguishes contextual “this” from timing
expressions such as “this year” and requests clarification for “the other one”. E uses no
provider. The former holdout informed these changes, so its score is a regression result.

The experimental validator normalizes a short list of punctuation variants while preserving
issuer and period checks. The revised D-prime prompt requires explicit issuer retention.
Existing paid entries match their original prompt fingerprint for replay. A replay cannot
measure the quality of the revised prompt. The experimental adapter does not run in the
production request path. Since D1.5a, production contains E's rules, and E's reports are
regression results against the [changed baseline](#follow-up-experiment-baseline).

## Contract flow

```mermaid
flowchart LR
    PYDANTIC[Pydantic contracts] --> FASTAPI[FastAPI OpenAPI]
    FASTAPI --> EXPORT[export_openapi.py]
    EXPORT --> JSON[generated/openapi.json]
    JSON --> TYPES[generated/schema.d.ts]
```

The script uses test settings, produces stable sorted JSON, and writes to `frontend/src/lib/api/generated/openapi.json` by default. Its `--check` mode does not rewrite the snapshot; it fails when the committed file is missing or stale.

Generated artifacts must not be edited manually. The complete command sequence is documented in the [development guide](../../docs/development.md#update-api-contracts).

## Seed flow

```mermaid
flowchart LR
    SETTINGS[Validated local settings] --> ENGINE[PostgreSQL engine]
    ENGINE --> TX[One transaction]
    FIXTURES[Deterministic workspace definitions] --> REPOSITORY[Workspace repository]
    TX --> REPOSITORY
    REPOSITORY --> WORKSPACES[(workspaces)]
```

The seed command uses the same local workspace identifier as the fixed M0.0 identity provider and
adds a second sanitized workspace for negative isolation tests. Repeated runs leave identical rows
unchanged. An existing deterministic identifier with different data aborts and rolls back the whole
seed transaction instead of overwriting data.

The Python module accepts validated host PostgreSQL configuration for isolated tooling. The normal
Compose workflow instead runs it through the short-lived `seed` image target and `tools` profile.
That container joins only the private backend network, receives only the PostgreSQL secret, and
starts only after the one-shot migration has reached `head`. The verified commands are documented
in the [development guide](../../docs/development.md#seed-or-reset-local-data).

## Safe local reset

```mermaid
flowchart LR
    COMMAND[reset_local.py from backend] --> VALIDATE[Validate repository and exact working directory]
    VALIDATE --> CONFIRM[Require exact fixed-project phrase]
    CONFIRM --> DOWN[Remove only fixed-project containers and volumes]
    DOWN --> UP[Rebuild and wait for the complete runtime]
    UP --> SEED[Run short-lived internal seed container]
```

`reset_local.py` deliberately accepts neither a Compose project name nor a filesystem deletion
target. It is fixed to the `investment-research-m0-0` project, requires the repository `backend/`
directory as the current working directory, checks repository markers, and requires the exact
confirmation phrase before invoking Docker. The destructive operation is limited to the named
Compose project's volumes. It then rebuilds the complete stack and uses the internal `seed`
container to restore only deterministic synthetic workspaces. A mismatched directory,
confirmation, missing Docker executable, or failed Compose command stops the workflow.

## Python verification

```mermaid
flowchart LR
    ALL[verify_backend.py] --> FORMAT[Ruff format check]
    PATHS[verify_paths.py<br/>selected files] --> FORMAT
    FORMAT --> LINT[Ruff lint]
    LINT --> TYPES[Mypy]
    TYPES --> UNIT[Applicable unit tests]
```

Both commands are read-only checks: they report formatting differences but never rewrite source
files. `verify_backend.py` checks the complete backend and runs all unit tests in up to six parallel
processes. It prints the full test output only of a process that failed. `verify_paths.py` accepts
one or more existing `.py` files inside the backend, removes duplicate paths, and passes only selected
`tests/**/test_*.py` modules to Pytest. It rejects missing, non-Python, and out-of-backend paths.

Run the complete deterministic backend check from `backend/`:

```shell
uv run --locked python -m scripts.verify_backend
```

For focused feedback while editing, provide both implementation and test files when applicable:

```shell
uv run --locked python -m scripts.verify_paths \
  src/investment_research/modules/evidence/persistence.py \
  tests/unit/test_evidence_persistence.py
```

Focused verification is not the final completion gate. Run the complete backend command after the
work block and the PostgreSQL command after persistence or migration changes.

## Isolated PostgreSQL verification

```mermaid
flowchart LR
    COMMAND[verify_postgres.py] --> DOCKER[Base Compose plus test-only override]
    DOCKER --> MIGRATE[Alembic upgrade]
    MIGRATE --> SEED[M0.0 seed]
    SEED --> TESTS[PostgreSQL integration tests]
    TESTS --> DRIFT[Alembic check]
    DRIFT --> CYCLE[Downgrade and upgrade]
    CYCLE --> CLEANUP[Remove container and volume]
```

The verification command selects an available loopback port, generates a random disposable
password, writes it to a read-only mode-`0444` Compose secret file inside a private mode-`0700`
temporary directory, and uses a unique Compose project name. The directory blocks access by other
host users while the file mode lets native-Linux Docker bind-mount the secret for non-root container
users with different UIDs. Normal `compose.yaml` publishes no PostgreSQL port and keeps the backend
network internal. `compose.test.yaml` adds a separate non-internal `host-test` network and one
loopback-only database port for host-driven Alembic and SQLAlchemy checks. It also selects the
credential-free `m0-regression` processing profile for both API capture and the worker, which stops
after `LEXICAL_READY`, only while the runtime environment is `test`. The M1 acceptance override
selects `m1` for both processes and supplies its deterministic dense index; normal M1 workers
require the configured embedding and dense-index providers. The PostgreSQL, object-storage,
queue-recovery, and complete-runtime verifiers load this override; normal startup and
container-only gates do not.
Cleanup runs after success, command failure, or test failure. It removes only resources owned by
that invocation and never targets the normal development database or its volume. The temporary
secret directory is removed when the command exits.

## Isolated object-storage verification

```mermaid
flowchart LR
    COMMAND[verify_object_storage.py] --> IMAGE[Locked non-root verification image]
    IMAGE --> COMPOSE[Unique PostgreSQL, Redis, and SeaweedFS Compose project]
    COMPOSE --> MIGRATE[Alembic migration and workspace seed]
    COMPOSE --> BOOTSTRAP[Private bucket bootstrap]
    BOOTSTRAP --> CONTRACTS[Direct S3 and isolation contracts]
    MIGRATE --> API[API capture and authorized original-open contract]
    CONTRACTS --> API
    API --> WRITE[Write persistence probe]
    WRITE --> RESTART[Restart storage services]
    RESTART --> READ[Read persistence probe]
    READ --> CLEANUP[Remove project, volumes, and test image]
```

Run the complete SeaweedFS gate from `backend/` with Docker running:

```shell
uv run --locked python -m scripts.verify_object_storage
```

The command generates disposable PostgreSQL and Redis passwords, administrator and application
storage credentials, a private bucket, a unique Compose project, and a unique verification image.
Direct S3 tests reach only the gateway through the internal `storage-data` network. A separately
confined API contract container joins that network and the project's backend network, captures a
synthetic PDF through `POST /api/v1/documents` and synthetic text through
`POST /api/v1/documents/text`, publishes their processing tasks to Redis, and reopens both immutable
originals through the authorized original endpoint.
SeaweedFS publishes no host port. Tests cover immutable conditional creation under concurrency,
checksum and byte integrity, open and cleanup, missing/foreign non-disclosure, workspace key scope,
least-privilege application credentials, and restart persistence. Runtime inspection also verifies
non-root users, dropped capabilities, `no-new-privileges`, read-only control-service filesystems,
unpublished storage ports, secret-file delivery, and control-plane network isolation.

The command does not load repository `.env` values. It migrates and seeds its own PostgreSQL volume;
generated secrets are mounted from read-only mode-`0444` files inside a private mode-`0700`
temporary directory, and their values never appear in displayed command arguments. Cleanup always
targets only that invocation's unique project, networks, volumes, contract container, verification
image, and temporary secret directory, including after a failed build or test.

## Parser-isolation verification

```mermaid
flowchart LR
    COMMAND[verify_parser_isolation.py] --> IMAGES[Build worker and parser images]
    IMAGES --> COMPOSE[Start Redis and parser on separate internal networks]
    COMPOSE --> INSPECT[Inspect user, mounts, capabilities, and resource limits]
    INSPECT --> NEGATIVE[Probe secret, filesystem, backend, and internet denial]
    NEGATIVE --> V1[Parse the frozen PDF through protocol v1]
    V1 --> V2[Parse canonical text through protocol v2 and verify exact slices]
    V2 --> LIMITS[Reject request and extracted-text limit violations]
    LIMITS --> CLEANUP[Remove project, volumes, images, and secret files]
```

Run the parser boundary gate from `backend/` with Docker running:

```shell
uv run --locked python -m scripts.verify_parser_isolation
```

The parser joins only the internal `parser` network; the worker is the sole bridge to the separate
backend and storage-data networks. Runtime inspection requires the declared non-root identity,
read-only root filesystem, dropped capabilities, `no-new-privileges`, exact CPU, memory, and process
limits, bounded temporary storage, no published ports, no application secrets, and no Docker socket
or repository mount. Active probes verify that `/app` is not writable, `/tmp` remains usable, and
connections to Redis and the external network fail. A worker-image probe must still parse the
repository-owned PDF through `POST /internal/v1/parse`, then parse canonical UTF-8 text through
`POST /internal/v2/parse` and verify every returned text slice against the source. Request-size and
extracted-text limits fail with typed, safe outcomes. The probe also uses the inactive PDFium
profile to parse, survey, render and mark the PDF. A damaged PDF must fail without stopping the
service. The unique Compose project and temporary
secrets are removed even when a check fails.

## Queue-recovery verification

```mermaid
flowchart LR
    COMMAND[verify_queue_recovery.py] --> STACK[Start isolated worker runtime]
    STACK --> PAUSE[Pause isolated worker and parser]
    PAUSE --> STOP[Stop only isolated Redis]
    STOP --> CAPTURE[Capture fixture with deferred legacy dispatch]
    CAPTURE --> RETAIN[Require unchanged pending intent across two repair passes]
    RETAIN --> RESTART[Restart Redis; reuse the retained capture]
    RESTART --> LOST[Drop accepted job before receipt and retry through outbox]
    LOST --> RECEIPT[Drop acknowledged job and require publication grace]
    RECEIPT --> REPAIR[Prepare and publish one recovery generation]
    REPAIR --> REPEAT[Require repeated repair to be a no-op]
    REPEAT --> RESUME[Resume isolated worker]
    RESUME --> CLAIM[Wait for PARSING claim]
    CLAIM --> KILL[Kill Celery pool worker]
    KILL --> REDELIVER[Broker redelivery]
    REDELIVER --> RECLAIM[Reclaim after lease expiry]
    RECLAIM --> READY[Require one LEXICAL_READY output]
    READY --> ADMIT[Commit permanent exclusion and receipt]
    ADMIT --> PURGE[Publish the same ID-only purge job twice]
    PURGE --> VERIFY[Require completed receipt and absent canonical source rows]
    VERIFY --> EXPIRED[Second fixture: reject live lease then repair expired execution]
    EXPIRED --> OUTPUT[Real worker: require one output and purge second fixture]
    OUTPUT --> TICK[Send one explicit content-free repair tick]
    TICK --> DONE[Observe exact worker-task completion; retain empty canonical archive]
    DONE --> BEAT[One due Beat step through bounded sender; no immediate repeat]
    BEAT --> MANUAL[Run one manual repair pass; retain canonical absence]
    MANUAL --> PERIODIC[Start M1 API and worker with default scheduler; check confinement]
    PERIODIC --> TWICE[Require two autonomous publications]
    TWICE --> OUTAGE[Stop Redis and require safe failure]
    OUTAGE --> RECOVER[Restart Redis; require new publication without scheduler restart]
    RECOVER --> HTTP[Stop Redis; upload PDF and text through normal API]
    HTTP --> PENDING[Require preserved originals and untouched pending intent]
    PENDING --> AUTO[Restart Redis; scheduler alone resumes processing]
    AUTO --> STABLE[Require SEARCHABLE and unchanged output after another tick]
    STABLE --> CLEANUP[Remove project, volumes, and test index]
```

Run the live Redis-outage, outbox-loss, worker-loss, and deletion gate from `backend/` with Docker
running:

```shell
uv run --locked python -m scripts.verify_queue_recovery
```

The command creates a unique Compose project with generated disposable credentials and does not
load repository `.env` values. It pauses the isolated worker and parser, stops that project's Redis,
and captures the frozen PDF through the real application container, explicitly deferring the legacy
post-commit dispatcher. Two bounded repair passes must report the broker unavailable while leaving
the run and its pending generation-zero intent unchanged, with no publication or execution attempts
consumed. After Redis restarts and is healthy, a second probe reuses the same scoped captured run;
there is no second upload, database timestamp/counter repair, or external credential change.
A test publisher first sends a real Redis job and then reports an uncertain acknowledgement before
a canonical receipt. The probe removes exactly one message from the isolated processing queue,
then uses `RepairOutboxService` to republish generation zero under its remaining attempt allowance.
It removes that acknowledged message too, requires a premature repair to do nothing, and advances
only an injected UTC clock past the unchanged 420-second grace. One bounded recovery generation
must publish while retaining the prior receipt and leaving processing state/counts unchanged.
Repeated repair is a no-op. No database timestamps, production policy, system clock, or monotonic
broker deadlines are changed; test retry jitter is zero. This simulates publication uncertainty,
not an actual publisher-process crash. Scheduler ticks and normal-runtime activation are not tested.
Only `LPOP` on the exact disposable processing queue is used; no database-wide Redis flush occurs.

The worker is then resumed and the verifier waits until it owns the canonical processing lease.
It asks Celery for the exact pool-process identifier and kills only that child process,
leaving the Celery main process alive to reject and redeliver the unacknowledged message. The parser
is resumed after the deliberately shortened disposable lease expires.

Success requires the redelivered task to reach `LEXICAL_READY` on its second canonical attempt with
exactly one expected set of structure blocks, chunks, and chunk-set output. The verifier then admits
deletion of that explicit document and publishes its purge job twice through the real Redis broker.
The worker must verify original-object absence in SeaweedFS before completing the receipt; the
verifier additionally requires the canonical document, versions, original metadata, processing
runs, structure blocks, chunk sets, and chunks to be absent. Unit tests separately prove duplicate
execution is harmless. This M0 fixture has no dense vectors, so the command does not exercise live
Pinecone deletion or mixed-document answer cleanup; the latter has PostgreSQL integration tests.
After the first purge, the worker is paused for a second synthetic source. The guarded
`queue_expired_execution_probe.py` helper requires the explicit internal verification flag,
container location, test environment, and M0 regression profile. It arranges an already mature
publication by injecting past fixture capture/publication clocks, not rewriting database history.
It claims a synthetic abandoned execution through the existing domain transition with a ten-second
test-only lease, removes its one queued message, and proves repair cannot bypass that live fence.
After actual UTC expiry within a bounded monotonic wait, the coordinator must prepare/publish one
new generation without changing the processing lease, attempt count, or old receipt. Repeated
repair is a no-op. The resumed real worker must reclaim on attempt two and produce exactly one
expected output. The first phase retains the actual worker-child crash test.

For the second purge the same guarded helper requires the exact synthetic document ID. It
commits one cleanup reservation and simulates worker loss before any external call. A test clock
checks the 420-second boundary. An unavailable Redis port must leave the publication unclaimed.
The probe then enables purge repair in its own transaction factory and sends the job through
the isolated Redis broker. After real worker cleanup the verifier requires two execution starts,
one publication claim and a cancelled outbox event with no active lease. The helper is mounted
read-only in the probe. Normal worker settings and scheduling remain unchanged.

After both purges, the verifier explicitly publishes one `outbox-repair-tick.v1` through Redis.
It requires successful completion of that exact registered worker task ID and checks that the
canonical source rows remain absent. Captured worker logs are inspected without printing them;
unrelated task successes do not qualify. This is an adapter execution check on an empty synthetic
archive, not proof of scheduled recovery, processing completion, or paid-provider behavior. No
Beat schedule or recurring sender is enabled. Existing application/database and real-broker tests
continue to own the actual due-work, receipt, scope, and exhaustion assertions.

Before the manual command, the verifier constructs the real dedicated Beat scheduler with
disposable schedule state, makes only that entry due, and requires a successful bounded Redis
publication without immediate repetition. It captures static publication events internally rather
than printing connection details. This proves one Beat scheduling/send step, not a separate
periodic process, its Compose isolation, or automatic end-to-end recovery after an outage.
No canonical timestamps/counters or system clock are changed.

The verifier then runs `python -m investment_research.repair_outbox` inside the isolated worker
container and requires exit `0`, followed by canonical absence checks for both purged fixtures.
This exercises the minimal database/broker settings loader, schema readiness, direct bounded
coordinator composition, safe report, and engine cleanup without relying on a scheduled tick.
It is an empty-archive command smoke check, not a new due-work recovery or paid-provider test.
The operator command's usage and exit semantics are in the
[delivery guide](../src/investment_research/modules/delivery/README.md#explicit-local-operator-command-2026-10-22).

After the controlled M0 fixtures are purged, the existing `compose.m1-acceptance.yaml` switches the
API and worker to the credential-free M1 PDF/text profile and deterministic test index. Starting
the API starts the default single scheduler from `compose.yaml`, without the former repair overlay.
`repair_scheduler_probe.py` checks actual non-root/read-only/capability/resource/tmpfs controls,
the sole read-only Redis secret mount, its environment allowlist, and the dedicated internal
network. Active checks permit Redis and deny source writes, database-IP/parser/storage/external
connections and extra secrets. Two independently scheduled publications must occur before a real
Redis stop produces a safe unavailable event. Redis is restarted in the probe's `finally` block;
a fresh publication must follow without replacing/restarting the scheduler. Both purged sources
must remain absent. Each event wait is bounded to ninety seconds, captured log reads to five
seconds, and the existing thirty-second cadence is not shortened. Every Redis restart uses
`compose start redis` plus `compose_health.py`, not version-dependent `start --wait`. The shared
helper requires the same existing container to become healthy within sixty seconds, with
five-second/remaining-budget inspection timeouts and no raw inspection output. Scheduler metadata
must retain its dedicated, broker-independent process healthcheck; that liveness check does not
replace publication, recovery, or canonical-output assertions.

`queue_http_recovery_probe.py` then stops only this project's Redis and uploads the frozen PDF and
synthetic text over its random loopback API port. It requires `202`/`CAPTURED`, byte-exact original
access, correct live/not-ready reporting, and unchanged pending generation-zero intent with zero
attempts. After a failed periodic tick, it restarts Redis in `finally` and waits up to ninety
seconds for both runs to become `SEARCHABLE`. Only the regular scheduler/worker may deliver them;
there is no manual publication, database update, policy/clock change, or process restart.
Both runs require one published event, one processing attempt, one chunk set, and the expected
chunk counts. After another real scheduled tick, output IDs and process IDs/restart counts must
remain unchanged. This checks one canonical effect, not exactly-once message delivery. Expected
transport/contract errors are static, without raw HTTP/database details. No paid provider is used.

Paused services are resumed during failure cleanup. Cleanup removes the unique project and its
volumes, including the acceptance index, after both success and failure. It never
requests deletion of documents in the normal local archive.

## Complete M0 runtime verification

```mermaid
flowchart LR
    COMMAND[verify_m0_runtime.py] --> STACK[Fresh PostgreSQL, Redis, SeaweedFS, parser, and worker]
    STACK --> MIGRATE[One-shot Alembic migration]
    MIGRATE --> SEED[Internal seed tool container]
    SEED --> CAPTURE[API capture publishes Celery job]
    CAPTURE --> READY[Worker reaches LEXICAL_READY]
    READY --> ANSWER[Validated answer and exact citation]
    ANSWER --> REPEAT[Repeat question reuses canonical evidence]
    REPEAT --> ORIGINAL[Open byte-identical original]
    ORIGINAL --> REFUSE[Insufficient-evidence control case]
    REFUSE --> LOGS[Scan captured logs for sensitive sentinels]
    LOGS --> CLEANUP[Remove project, volumes, and test image]
```

Run the complete automatic fixture journey from `backend/` with Docker running:

```shell
uv run --locked python -m scripts.verify_m0_runtime
```

The command combines `compose.yaml` with the test-only `compose.test.yaml`, creates a unique project,
generates disposable file-backed credentials, lets the one-shot migration container prepare the
database, runs the internal seed tool container, and sends the frozen public fixture through the
real API application, Celery worker, isolated parser, SeaweedFS, and PostgreSQL. The acceptance
container runs non-root with a read-only root filesystem and receives only the backend and
object-storage data networks. It never starts the M0.0 manual runner.

Success requires the answerable fixture question to return its validated statement and exact
page-two evidence twice. The second request must create a new research request while reusing the
same canonical evidence span. The original endpoint must return byte-identical PDF content, and the
unanswerable control question must return the insufficient-evidence terminal event. Live
`research.progress` and `research.context` events may precede these validated terminal events.
Context contains selected source passages, not generated claims or validated citations. Before cleanup, the
verifier captures the web, API, worker, and parser logs without displaying them and rejects any
injected credential marker, exact generated credential, or fixture evidence text. Failure
diagnostics redact those sentinels before printing logs. The command also reports observed startup,
upload-to-`LEXICAL_READY`, fixture-test, log-capture, and cleanup durations; these are measurements
of that run, not performance guarantees. The unique Compose project, its volumes, generated
secrets, and the uniquely tagged verification image are removed after success or failure.

## Complete M1 runtime verification

```mermaid
flowchart LR
    COMMAND[verify_m1_runtime.py] --> STACK[Fresh isolated M1 Compose stack]
    STACK --> API[Credential-free PDF and text API acceptance]
    API --> BROWSER[Playwright Chromium UI journeys]
    BROWSER --> PDF[Open immutable PDF at stored page]
    BROWSER --> TEXT[Verify and highlight exact text range]
    PDF --> LOGS[Scan logs for protected values]
    TEXT --> LOGS
    LOGS --> CLEANUP[Remove project, volumes, and acceptance image]
```

Run the complete M1 gate from `backend/` after installing the repository-pinned Playwright Chromium
build as documented in the [development guide](../../docs/development.md#verify-changes):

```shell
uv run --locked python -m scripts.verify_m1_runtime
```

The command extends the complete runtime proof to both M1 media types and the visible browser
contract. Its containerized acceptance client first proves processing, retrieval, validated answers,
stable evidence identifiers, original bytes, repeatability, safe insufficiency, and prompt-injection
refusal through the same-origin web proxy. The host Playwright process then receives only the random
loopback web origin and operates the rendered interface; the disposable Compose secret-file paths
are not added to its environment. The PDF journey verifies the stored physical page and the text
journey verifies the Unicode-code-point range, exact text, and checksum before accepting the
highlight. API, browser, or log-safety failures all enter the same scoped `finally` cleanup path.

For an explicitly browser-free local check, run:

```shell
uv run --locked python -m scripts.verify_m1_runtime --skip-browser
```

This mode retains the same isolated Compose stack, HTTP PDF/text acceptance, log-safety checks,
and scoped cleanup. It neither discovers pnpm nor launches Playwright. It explicitly reports the
skipped browser gate and does not replace full M1 acceptance. CI still uses the default complete
command above; no required gate is disabled.

CI follows the parser-isolation, queue-recovery, and complete-runtime checks with:

```shell
python3 -m scripts.verify_runtime_cleanup
```

This standard-library-only command inventories Docker containers, networks, volumes, and temporary
acceptance images for the verification prefixes owned by those checks. It never removes resources
or matches the normal local Compose project. A match therefore exposes a cleanup regression instead
of concealing it. The CI step uses `always()` so the inventory also runs after an earlier verification
failure; unit tests separately force the failure path and prove that the verifier still enters its
scoped cleanup.

## Backend image verification

```mermaid
flowchart LR
    COMMAND[verify_backend_images.py] --> BUILD[Build API, migration, seed, worker, parser]
    BUILD --> METADATA[Check target metadata and secret absence]
    METADATA --> RUNTIME[Run minimal non-root smoke tests]
    RUNTIME --> POSTGRES[Create isolated PostgreSQL and Redis]
    POSTGRES --> MIGRATE[Run migration image to head]
    MIGRATE --> REPEAT[Run migration image again]
    REPEAT --> API[Start API image]
    API --> HEALTH[Check Docker health, /health, and /ready]
    HEALTH --> CLEANUP[Remove images, container, network, and volume]
```

Run the complete image gate from `backend/` with Docker running:

```shell
uv run --locked python -m scripts.verify_backend_images
```

The command builds the `api`, `migration`, `seed`, `worker`, and `parser` targets from the committed
lockfile.
For every target it verifies the declared non-root user, exact entry point, expected healthcheck,
minimal runtime contents, read-only application source for the runtime user, and the absence of
forbidden credential names from image configuration and build history.

It then creates a uniquely named PostgreSQL and Redis Compose project with random disposable
passwords, runs the migration image twice to prove both schema creation and idempotency, and starts
the API only after those runs succeed. PostgreSQL and Redis receive their values through read-only
mode-`0444` secret files inside a private mode-`0700` temporary directory. The API receives its
database and broker URLs only through the child process environment, must become healthy, and must
return the exact public liveness and readiness responses. Displayed commands contain
environment-variable names but never their values. Cleanup removes only the resources, temporary
image tags, and secret directory owned by that invocation, including after a failed build or runtime
check.

## Standalone M1.5 reranking configuration preparation

`load_evaluation_reranking_settings` in `m1_5_live_settings.py` is a separate host loader used only
by the opt-in evaluation CLI, not normal API composition. Its default monthly request limit is zero:
it returns `None` before reading local configuration or credentials. Positive limits require
explicit boolean Starter-allowance and public/synthetic-content confirmations before file access.
The local workspace/UTC-month limit is 0–500; it does not measure account-wide remaining allowance.
The owner must confirm sufficient allowance before each live comparison.

The validated `RerankingProviderSettings` freezes BGE, the existing no-truncation configuration,
the `pinecone-starter-bge-included-v1` admission policy, and a 1–20-second deadline. This policy
does not approve paid-plan use, prove the account tariff, or guarantee zero billed cost. The
[current pricing page](https://www.pinecone.io/pricing/), checked on 2026-10-09, lists 500 monthly
BGE requests included in Starter; the model/operation admission and local guard remain separate.
The evaluator uses a six-request limit in both its retained run reservations and its disposable
workspace's canonical operation ledger. Failed attempts count; empty eligible input skips the call.
The unchanged USD 0.80 OpenAI ceiling and USD 5.00 workspace/month safeguard remain in force.
The zero monetary reranking policy applies only to the explicitly confirmed included Starter
allowance. It is not a generic price or approval for billable reranking. Reported `rerank_units`
are stored separately from token counts, with requested/returned model and per-call elapsed time.
The current profile expects one rerank unit per bounded request; unexpected usage halts the run.
Unknown usage remains unknown, and no automatic retry or fallback is added.

Only `INVESTMENT_RESEARCH_PINECONE_RERANK_API_KEY` or its `_SECRET_FILE` reference is loaded.
References reuse the existing ignored `.secrets` host-file validation. Direct and file forms
conflict, and missing keys never fall back to query/index credentials. Existing provider settings
and normal API/worker/parser loaders are unchanged. The example file shows commented placeholders;
do not enable or configure a new credential merely to run normal tests.

From `backend/`, inspect the credential-free plan:

```shell
uv run --locked python -m scripts.verify_m1_5_live_baseline \
  --retrieval-policy rrf_rerank \
  --answer-policy citable_units \
  --support-policy document_attribution
```

After offline checks and separate owner approval, the live form is:

```shell
uv run --locked python -m scripts.verify_m1_5_live_baseline \
  --execute \
  --retrieval-policy rrf_rerank \
  --answer-policy citable_units \
  --support-policy document_attribution \
  --answer-model gpt-5.6-terra \
  --support-model gpt-5.6-terra \
  --max-spend-usd 0.80 \
  --confirm-public-synthetic \
  --confirm-pinecone-starter \
  --confirm-reranking-allowance \
  --output ../outputs/m1_5/rrf-rerank-terra-terra-v1.json
```

Use a new output filename for each invocation. Keep the corpus, answer/support models, source-unit
and support policies, local-output mode, and spending ceiling identical in a paired `rrf` run;
change only `--retrieval-policy` and the output path. Optional local model output retains its
existing local-terminal/non-CI restrictions. Tests use deterministic ports, not paid providers.
The live command has not yet established hosted model compatibility or a quality improvement.

## M1 provider compatibility smoke

`verify_m1_provider_smoke.py` is an optional live-provider compatibility check. It is never part of
normal pull-request or push CI and never replaces deterministic correctness tests. Run it only with
the approved public-synthetic fixture manifest, a Pinecone Starter index with the frozen M1
configuration, and separate least-privilege document-indexing and generation credentials:

```shell
INVESTMENT_RESEARCH_OPENAI_DOCUMENT_API_KEY='<configured outside the repository>' \
INVESTMENT_RESEARCH_OPENAI_GENERATION_API_KEY='<configured outside the repository>' \
INVESTMENT_RESEARCH_PINECONE_INDEX_API_KEY='<configured outside the repository>' \
INVESTMENT_RESEARCH_PINECONE_INDEX_HOST='<configured outside the repository>' \
uv run --locked python -m scripts.verify_m1_provider_smoke \
  --manifest ../fixtures/m1/manifest.yaml \
  --confirm-public-synthetic \
  --confirm-pinecone-starter
```

The runner accepts only the exact repository manifest and frozen fixture digests. It embeds one
approved passage, writes one temporary vector, requires one supported answer for the approved
answerable question, and requires an explicit insufficient-evidence result for the approved control
question. Every generated statement must cite an exact range in the approved passage and pass a
separate support-evaluation call. Before each provider call, the runner reserves a conservative
request, token, vector, and USD allowance and stops before any frozen manifest ceiling would be
exceeded.

The runner writes no source text to Pinecone metadata, uses a unique workspace namespace, deletes
that complete namespace in `finally`, verifies that the vector is absent, closes all provider
clients, and prints only safe aggregate counts, maximum reserved spend, and cleanup status.
Visibility and deletion checks pass the remaining 30-second deadline to each Pinecone fetch and
reject a confirmation that arrives after that deadline.
Provider responses, fixture text, identifiers, hosts, and credentials are not logged.

GitHub's separate `M1 provider smoke` workflow exposes the same operation only through manual
dispatch with both confirmation inputs enabled. Configure repository secrets
`M1_OPENAI_DOCUMENT_API_KEY`, `M1_OPENAI_GENERATION_API_KEY`,
`M1_PINECONE_INDEX_API_KEY`, and `M1_PINECONE_INDEX_HOST` before a run. Keep this workflow
non-required for untrusted pull requests.
