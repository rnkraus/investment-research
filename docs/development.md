# Development guide

Setup, local operation, diagnostics, verification, and maintenance for Investment Research
Archive. Start at the [project overview](../README.md) for product capabilities and architecture,
or the [portfolio guide](./14-m1-5-portfolio.md) for recorded evaluation evidence and a safe demo.

Commands start from the repository root unless a section explicitly specifies `backend/` or
changes directory. Do not run them from `docs/`. This is a local single-user environment, not a
public deployment. Only approved public or synthetic documents may reach live providers.

## Prerequisites

- Node.js 24
- pnpm 11.28.7
- Python 3.14
- uv 0.12.7 or newer within the 0.12 release line
- Docker with Docker Compose

The pinned package-manager and runtime versions are also recorded in `package.json`, `.nvmrc`, `.python-version`, and `backend/pyproject.toml`.

## Install

Install the frontend dependencies from the repository root:

```shell
pnpm install --frozen-lockfile
```

Install the backend dependencies:

```shell
cd backend
uv sync --locked
cd ..
```

Backend dependency synchronization performs the configured fail-closed malware check against OSV and therefore requires the OSV service to be reachable.

Install the repository-managed Git pre-commit hook from the repository root:

```shell
uv run --project backend --locked pre-commit install
```

The hook invokes only local commands backed by `uv.lock` and `pnpm-lock.yaml`. It checks affected
backend, API-contract, and frontend files without rewriting them. CI executes the same hooks on all
tracked files, so skipping the local hook never skips the authoritative checks.

Create the local Docker Compose configuration on a fresh checkout only. The following commands
initialize empty secret files and must not be repeated over existing credentials:

```shell
cp .env.example .env
install -d -m 700 .secrets
install -m 600 /dev/null .secrets/postgres_password
install -m 600 /dev/null .secrets/redis_password
install -m 600 /dev/null .secrets/seaweedfs_admin_access_key
install -m 600 /dev/null .secrets/seaweedfs_admin_secret_access_key
install -m 600 /dev/null .secrets/seaweedfs_application_access_key
install -m 600 /dev/null .secrets/seaweedfs_application_secret_access_key
```

Keep the host-runtime and all four PostgreSQL entries, and replace the password placeholder in
`.env` with a local-only password. The file is ignored by Git and must never be committed. Docker
Compose and local database-capable backend processes require the complete PostgreSQL configuration;
an explicitly configured process environment variable takes precedence over the file.

Use a local editor or password manager to put exactly one non-empty value in each ignored secret
file. Do not include a variable name or surrounding quotes. Use distinct, random values with at
least 16 characters; never commit or reuse them outside local development. Normal Compose services
read PostgreSQL, Redis, and object-storage credentials only from their mounted secret files. Direct
values in the ignored `.env` are retained only for explicit host-side development or verification
tools and must match the corresponding secret file whenever they target the same disposable service.

The non-secret `*_SECRET_FILE` entries in `.env` select these source paths for Docker Compose.
Inside a container, Compose mounts the selected file under `/run/secrets`; the settings layer reads
the value there without placing it in the container environment or process arguments.

For the explicitly credentialed local M1 stack, create five more ignored files and put one
role-specific provider key in each using a local editor or password manager:

```shell
umask 077
touch .secrets/openai_query_api_key .secrets/pinecone_query_api_key
touch .secrets/openai_generation_api_key .secrets/openai_document_api_key
touch .secrets/pinecone_index_api_key
chmod 600 .secrets/openai_query_api_key .secrets/pinecone_query_api_key
chmod 600 .secrets/openai_generation_api_key .secrets/openai_document_api_key
chmod 600 .secrets/pinecone_index_api_key
```

`touch` and `chmod` leave any existing file contents untouched. Do not paste keys into shell
commands or terminal output.
Set `INVESTMENT_RESEARCH_PROVIDER_MONTHLY_BUDGET_MICRO_USD` to a positive amount up to `10000000`
(USD 10 per workspace and UTC month) and set the hostname-only
`INVESTMENT_RESEARCH_PINECONE_INDEX_HOST` in the ignored `.env`. Do not put the five provider keys
there for Compose: `compose.m1-live.yaml` mounts their files only into the process that needs each
key. The optional `*_SECRET_FILE` entries in `.env.example` select alternative source paths; the
default names above need no extra path configuration. Existing direct provider-key entries in a
host `.env` are not passed into containers by `--env-file`; move their values to the matching
ignored files if switching from host development to live Compose. Keep live-provider use limited to
approved public or synthetic material; this local single-user stack is not a public deployment.

`INVESTMENT_RESEARCH_RUNTIME_LOCATION=host` remains available for focused host-side tools and tests.
The web application, API, Celery worker, and parser run as Compose services. Compose supplies their
container-specific database, broker, S3, parser, and role-specific provider settings without
placing credential values in container environment variables.

## Run locally

Start the complete provider-backed local M1 runtime from the repository root:

```shell
docker compose --env-file .env -f compose.yaml -f compose.m1-live.yaml up --build --detach --wait
docker compose --env-file .env -f compose.yaml -f compose.m1-live.yaml ps
```

Compose waits for PostgreSQL, runs the reviewed one-shot migration to Alembic `head`, initializes the
SeaweedFS bucket, and starts the API, worker, and web application only after their required
dependencies are ready. It does not seed or delete business data during restart. Use the explicit
seed or reset commands below when deterministic synthetic workspaces are required. The base
`compose.yaml` remains the credential-free foundation for isolated tests; by itself it does not
configure a working M1 indexing worker.

For **New document → SEC EDGAR** discovery, use the following full start instead.
Set the project contact as described in [local SEC website capability](04-security-and-operations.md#local-sec-website-capability).
Keep both overlays on subsequent recreations to preserve the provider profile and SEC browsing.
Do not skip the migration dependency when updating an older stack. The API checks the exact
database revision before the website can start.

```shell
docker compose -f compose.yaml -f compose.m1-live.yaml -f compose.sec-website.yaml up --build --detach --wait
```

This enables metadata search only. Opening the panel reads local availability.
Submitting a search or selecting a company can contact EDGAR through the backend.
The website cannot import SEC documents in this mode.

### Local SEC HTML import

Use the HTML overlay in place of the discovery or PDF overlay. Keep it on
subsequent starts. New documents are [sorted into categories](#document-categories).

```shell
docker compose -f compose.yaml -f compose.m1-live.yaml -f compose.sec-html.yaml up --build --detach --wait
```

Open **New document → SEC EDGAR**. If the worker has just started, wait for
the next 30-second delivery check and choose **Check again**. Verify **PDF · HTML**
and the HTML limit (at most 4 MiB) before selecting documents. **Confirm import**
authorizes retrieval and budgeted indexing, which may incur provider charges.
After processing, use **Search archive** for HTML passages. Chat still uses
PDF and pasted text. Local HTML originals cannot be opened in the browser.

### Local SEC HTML chat

For an existing workspace, use the same Compose files and project name for
each update. Each locally built service owns a distinct image tag, including
the four SeaweedFS roles and the scheduler and worker. Compose adds service
labels even to builds from identical Dockerfiles. Sharing a tag can replace
the storage containers during an unrelated rebuild and temporarily fail the
API's bucket readiness check.

When upgrading from the shared tags, let active jobs finish and stop the
workspace before the first rebuild. Keep the existing named volumes. The
new tags require a one-time container replacement. Subsequent unchanged
builds can reuse the running services. Storage or configuration changes can
still require a planned restart.

For a local M1.5 workspace containing approved public material, add the chat
overlay last. This allows selected text from SEC filings to reach the configured
ranking, answer and support providers. Questions can incur charges.

```shell
docker compose -f compose.yaml -f compose.m1-live.yaml -f compose.sec-html.yaml -f compose.sec-chat.yaml up --build --detach --wait
```

Wait for **Searchable**, then select or focus a filing in **Documents** and ask a
question. All-document searches also include eligible filings. Citations open
a text excerpt. For a table value, they also show its row, column and unit if the table
states them [with certainty](adr/0032-assign-sec-table-values.md). A document read before
parser v3.12 needs **Preview reprocessing** and **Confirm reprocessing** first. For a paragraph that names no
year, they show the [line above that names its period](adr/0033-show-period-line-of-sec-paragraphs.md)
if one is certain. Pictures are
outside this scope. Omit the final overlay and recreate the stack to return to archive-only
access. HTML citation routes are unavailable while chat access is off.

### Local SEC notice review

Use a distinct owner-managed key restricted to Responses writes for Luna
in `.secrets/openai_sec_notice_api_key`. The Compose file path override is
`INVESTMENT_RESEARCH_OPENAI_SEC_NOTICE_API_KEY_SECRET_FILE`. Never reuse
the chat or embedding credential. Keep the existing M1.5 API running for
the monthly reservation. Run the offline gates from the repository root.

```sh
(cd backend && .venv/bin/python -m scripts.verify_postgres && .venv/bin/python -m scripts.verify_sec_html_import --offline)
```

Only with explicit SEC and paid approval, run the following once. The
disposable worker imports Caterpillar EX-99.1 (0000018230-26-000052,
sequence 2) and checks search coverage, reader labels and purge. No paid
embeddings. A technical research entry in the existing local API ledger
reserves at most USD 0.01 under the evaluation reranking operation.
Only aggregate usage returns to that ledger. The disposable ledger uses
the processing-owned operation. Stop on failure and reconcile any missing
receipt before requesting a new approval.

```sh
(cd backend && .venv/bin/python -m scripts.verify_sec_html_import --notice-live)
```

After successful gates and explicit activation approval, drain pending
imports and start the local stack with migration 0042.

```sh
docker compose -f compose.yaml -f compose.m1-live.yaml -f compose.sec-html.yaml -f compose.sec-chat.yaml -f compose.sec-notices.yaml up --build --detach --wait
```

New eligible runs use the [v6 policy](adr/0025-sec-html-chunk-mapping.md#step-10--local-v6-notice-review) and can send one bounded public window with filing metadata
to Luna. The worker charges the shared monthly budget. Omit the final
overlay to return new runs to v4. Existing snapshots remain unchanged.

### Document categories

The category helps to find documents in the list. SEC documents get theirs automatically:

| SEC document | Category |
| --- | --- |
| 10-K, 20-F | Annual report |
| 10-Q | Quarterly report |
| EX-99 with quarterly or annual results in its title | Earnings release |
| EX-99 that calls itself a presentation | Investor presentation |
| Other EX-99 press releases | Press release |
| 8-K, 6-K, other exhibits, EX-99 without a clear sign, EX-99 as PDF | Regulatory filing |

[Fixed rules](../backend/src/investment_research/modules/sec/categories.py) read the title and
text of an EX-99 HTML exhibit when its text is stored for the first time. No model is called. After
that only the owner changes a category, in the document details. Uploads start as **Other**.

Earlier imports all have the category that is now called **Earnings release**. List the changes for
these SEC documents first. `--apply` saves them. Since the old default was not marked, the list also
contains documents for which the owner chose this category. Nothing is downloaded, processed again or
sent to a provider.

```shell
docker exec investment-research-m0-0-api-1 /app/.venv/bin/python -m investment_research.assign_sec_categories
```

An application version from before these categories cannot read the new values. Run the same command
with `--restore-legacy` before starting such a version. It sets every newer category to **Earnings
release** and does not remember the previous one.

### Titles of SEC documents

HTML filings get a short title when their text is stored.
[Fixed rules](../backend/src/investment_research/modules/sec/titles.py) make it without a model:

| SEC document | Title below the company |
| --- | --- |
| 10-Q | Quarter of the company's fiscal year, such as "Q3 FY2027 Quarterly Report". If the text does not show it, the end of the quarter. |
| 10-K, 20-F | Report and end of its period, such as "Annual Report · fiscal year ended Jan 25, 2026" |
| EX-99 with results | Quarter and "Results", such as "Q1 FY2027 Results" |
| EX-99 presentation | "Investor Presentation", with its quarter if the cover names one |
| Other EX-99 | Its own headline without the company at the start. A long one keeps its main statement, such as "Prices $5.25 Billion of Senior Secured Notes". |
| 8-K | Topics of its item numbers, such as "Results and Company Update" |
| Other exhibits | Name of the contract, such as "First Supplemental Indenture" |
| 6-K and unclear documents | No short title. The title by form and month stays. |

The list of a company shows the title with form and date below it. The open document, search results
and sources show ticker, filing date, title and form, such as "CDRG · 2026-12-07 · Material
Agreement · 8-K". The list of changes shows both names.

Earlier imports get their titles with a command. It lists the changes first. `--apply` saves them.
Repeat it after a change of the rules. Names that the owner gave stay. Nothing is downloaded,
processed again or sent to a provider.

```shell
docker exec investment-research-m0-0-api-1 /app/.venv/bin/python -m investment_research.assign_sec_titles
```

### Retry processing

If a document was saved but the embedding provider rejected the request, correct
the worker configuration first. Open the document title under **Documents** or
reopen the completed SEC import. Choose **Retry processing** on the failed item.
This may incur embedding charges. The next scheduler tick normally starts delivery
within 30 seconds. Wait for **Searchable**. No new upload or filing download is
needed. After a connection failure, check status before taking further action.

When you open a document under **Processing failed**, its details and sidebar
entry stay visible through indexing and completion. Close the document to
return to the filtered list. A newly searchable document is then visible under
**Searchable** or **All statuses**.

The button appears only for [eligible failures](17-sec-edgar-implementation-plan.md#8143--retry-processing).
A confirmed formatting retry can start a new extraction for eligible v3.5–v3.11
CSS failures. The current parser must independently pass publication checks.
Keep the review overlay enabled when upgrading reviewed layouts. Retry limits,
partial provider success and unknown outcomes still block recovery.

### Background repair

The base stack now includes one broker-only repair scheduler. Starting the API also starts this
dependency; a full `up` starts it normally. Every thirty seconds it sends a content-free wake-up
signal and the worker checks canonical outbox intent. After an ordinary Redis outage, eligible
captured work resumes without another upload or manual database changes. Existing execution,
delivery, provider-budget, and exhaustion limits still apply; recovery is not unlimited retry.
The scheduler receives only the Redis secret and runs on its own internal network. Its local
`investment_research.scheduler_health` check inspects only the init-supervised scheduler process,
without loading settings or contacting Redis. This explicit liveness check also supports Compose
versions that reject a disabled inherited healthcheck during `up --wait`. Do not scale it above
one. Process liveness is not proof of successful scheduling or healthy processing. The former
`compose.m2-repair.yaml` is an optional compatibility overlay, no longer required to enable repair.
Worker-only development commands that deliberately omit the API must also start `scheduler` if
periodic repair is wanted. No new secret files or paid test calls are required by scheduling.

### Default M1.5 source-ID research

M1.5 is the default for the provider-backed live Compose stack and for host API startup with
complete query and generation provider configuration. It uses RRF, source-unit IDs, and
document-attribution support. Credential-free development and frozen M0/M1 acceptance adapters
retain their existing profiles. With the live stack above already running, rebuild and restart
only the API:

```shell
docker compose --env-file .env -f compose.yaml -f compose.m1-live.yaml up --build --detach --wait api
```

An explicit `INVESTMENT_RESEARCH_RESEARCH_PROFILE=m1` in the process environment or the
owner-managed `.env` still overrides the default. Remove that old override or set it to
`m1-5-citable-units` when using the normal website. The live overlay forwards the non-secret
selection only to the API. The model selects short,
request-local source handles such as `u1` instead of copying quotes or long UUIDs. The server maps
them to its unchanged internal IDs, resolves their exact original ranges, and
still validates every claim. All four answer/support model pairs and the existing monthly budget
remain available. Existing `SEARCHABLE` sources need no upload, migration, or reindexing merely
because the research profile changes. Worker and parser behavior is unchanged.

`INVESTMENT_RESEARCH_COMPANY_SEARCH=true` in the owner-managed `.env` also searches the companies
named in a question, as described in
[ADR-0031](./adr/0031-search-companies-named-in-the-question.md). It is off by default and needs the
`m1-5-citable-units` profile. Restart the API with the command above after changing it. Companies
are recognized by their registered name and ticker. Reranking then usually takes four calls per
question instead of two and uses more of the monthly budget and request limit.

Use the existing website to ask one answerable question about an approved public/synthetic PDF and
one about pasted text. Open each citation: the PDF must open at the correct physical page and the
text viewer must highlight the exact original range, including repeated text. Normal provider
charges apply to these owner-run checks; selecting the profile does not start a paid model request.
Raw diagnostics remain off unless the separate local-only override below is explicitly enabled.
The owner approved local default adoption on 2026-10-12 to avoid accidental quote-copying starts.
That choice is not a new quality measurement or full milestone acceptance; historical observations
and remaining quality gates stay in the [M1.5 plan](./13-m1-5-rag-quality-plan.md).

If source-unit preparation exceeds a bound, the website reports `RESEARCH_CONTEXT_LIMIT` with
a fixed suggestion to narrow the question or select a single document. Inspect the content-free
diagnostic without enabling raw model output:

```shell
docker compose --env-file .env -f compose.yaml -f compose.m1-live.yaml logs --since 15m --no-color api \
  | grep '"event":"research.context_limit.exceeded"'
```

The event includes the HTTP request ID, `limit_kind`, `observed_value`, and `limit_value`, never
source text or credentials. Kinds are `source_count`, `context_characters`, `unit_count`, and
`input_metadata`. The unit counter records the first rejected unit, not the total possible units;
metadata counters are conservative input-accounting units, not measured provider tokens. This
diagnostic does not raise limits or silently discard evidence. Rebuild both API and web when
updating to this error-contract version so the web client recognizes the new code.

To explicitly select the retained M1 comparison policy without changing or deleting archive data:

```shell
INVESTMENT_RESEARCH_RESEARCH_PROFILE=m1 \
  docker compose --env-file .env -f compose.yaml -f compose.m1-live.yaml up --detach --wait api
```

The API writes one structured JSON completion or failure event per HTTP request at the configured
`INVESTMENT_RESEARCH_LOG_LEVEL`. It generates the correlation identifier on the server and returns
it in the `x-request-id` response header and safe JSON error envelope. Request bodies, query strings,
raw unmatched paths, headers, credentials, exception messages, and traceback text are excluded from
these application events.

A failed statement-support check shows an **Unverified statement** warning above the
affected claim. Expanding it shows the reason and the reviewed passages. The local
source-ID profile uses one batched support call. The other claims keep their validated citations when the canonical recheck
confirms the same result. The supported subset receives partial coverage.
Saved chats retain support warnings separately from validated content. Incognito keeps
them only in memory. Default logs exclude the proposed text and checker explanations.
If no claim passes, the UI shows only warnings and the stored outcome remains rejected.
Source eligibility, provider and schema failures still use the failure card.

For explicitly approved public or synthetic documents, the separate local override enables raw
provider output in logs. To watch the terminal logs:

```shell
docker compose --env-file .env -f compose.yaml -f compose.m1-live.yaml -f compose.m1-local-diagnostics.yaml up --build --detach --wait api
docker compose --env-file .env -f compose.yaml -f compose.m1-live.yaml -f compose.m1-local-diagnostics.yaml logs --follow api
```

Look for `local.model_failure_output` with `role` (`answer`, `statement_support`, or
`evidence_validation`), `model`, and `output_text`. For `answer` with `quote_not_found`, the nested
JSON identifies the first missing model-proposed `exact_text`, its `retrieval_candidate_id`, and
zero-based `statement_ordinal` and `evidence_ordinal`. It does not include the candidate's source
text; the quote remains unverified until it matches that source exactly. For `evidence_validation`,
the nested JSON has the proposed rendering, rejected statements and proposed citation text, and
failed validation findings. A `STATEMENT_SUPPORT` failure marks a claim the checker did not
accept as fully supported. The browser receives the bounded request diagnostics described above
and displays the support reason when available. Raw log output is capped at 100,000 characters
and may contain source text. Do not use this override with private documents
or in CI, staging, or public deployments; do not paste raw output into tickets or chats. Connection
failures without a model response have no output text to show. Docker may retain these logs after
the request. After debugging, restart without the override to disable the output:

```shell
docker compose --env-file .env -f compose.yaml -f compose.m1-live.yaml up --build --detach --wait api
```

Research may make several bounded provider calls before its first response event. It streams safe
progress events while work continues; statements and citations follow only after validation. The
local Next.js rewrite allows up to 120 seconds for the complete request instead of its previous
30-second default. If the web
container reports a proxy disconnect, the API may still finish after the browser has received an
error; do not immediately repeat a paid request without checking its outcome. The research UI shows
a safe HTTP or connection explanation and any available request ID. See the
[frontend API boundary](../frontend/src/lib/api/README.md) for the error-handling contract.

Open the web application at <http://127.0.0.1:3000>. Only the web service publishes a host port.
Compose passes `INVESTMENT_RESEARCH_WEB_PORT` to both Next.js and FastAPI.
When running Next.js on the host on a different port, set the same value
for both processes and start Next.js on that port. Use the same loopback
address throughout a browser session. A mismatched Host or Origin returns
HTTP 403 before the API rewrite.

Use `docker compose ps api` to check the API container's health. Inside the container,
`/health` reports whether the API process is running. The internal readiness
endpoint `/ready` returns `200` only when PostgreSQL is reachable and its
Alembic revision exactly matches the schema required by this API version, Redis accepts the Celery
broker connection, and the configured S3 bucket is accessible. A failed readiness check returns only
`503 {"status":"not_ready"}` and never exposes dependency or error details.

The web application presents the automatic processing states and no longer exposes the temporary
M0.0 runner command. Its non-root, read-only Distroless container reaches only the API through the
frontend network. Browser API requests remain same-origin; PostgreSQL, Redis, object storage, and
the parser are not reachable from the web container.

In the provider-backed runtime, the research form offers independent answer-generation and
evidence-check model selections. Both prefer GPT-6 Luna when available. See
[current model selection](11-m1-contracts.md#current-model-selection) for fallback behavior
and API defaults. Provider credentials stay server-side.

Research starts with **Luna pointwise** when Luna reranking is enabled and **Standard**
otherwise. New and reopened chats start with **AI-assisted** follow-ups. Both reranking
and eligible rewrites can incur provider charges. See the
[conversation contract](11-m1-contracts.md#conversation-turns-and-stored-history)
for the difference between saved preview and incognito resolution.

The research form is available without a new upload: its default searches eligible saved documents
in the local workspace. The paginated catalog opens saved originals independently of a question and
allows selecting 1–100 documents. Research requires every selected source to be `SEARCHABLE`;
queued, Text extracted, failed, or unprocessed sources are selectable for permanent deletion only.
Parsing and Indexing block selection. The backend refuses the whole deletion batch if work has
started, including a leased Text extracted run even after lease expiry; completed Text extracted
output with no lease and unclaimed queued runs are allowed. Historical embedding/index configuration
does not block deletion of completed text extraction. Hiding the list preserves selection. **Clear selection** and
unchecking the last document clear company and author or username filters and restore
all eligible documents within any remaining date bounds. Focus stars are preserved.
Refreshing in selected scope clears the selection and blocks submission until the user
selects documents again or explicitly switches to all documents. **Delete selected**
requires a second irreversible-deletion confirmation under [ADR-0019](adr/0019-permanent-local-document-deletion.md).
The page tracks cleanup in the background for up to five minutes with five seconds between checks,
without blocking research. If tracking stops, an explicit stale-count warning offers a manual check
that resumes tracking. Reloading does not stop accepted cleanup, but does not rediscover the batch.
See the [archive workflow](../frontend/src/features/archive/README.md#permanent-local-deletion)
for confirmation, uncertain outcomes, and retry behavior. Version management remains later work.
After a frontend code change, rebuild the Compose web image with the `up --build` command above
before checking the served website.

Use the documented complete automatic M0 fixture verification below to exercise the containerized
web application, its same-origin API proxy, API capture, Redis/Celery delivery, SeaweedFS, isolated
parsing, research, citation resolution, original access, and the insufficient-evidence case
together. The final local verification and hosted `Complete M0 runtime` CI gate passed; M0 is
complete. The complete M1 runtime verification instructions appear below.

All browser requests use the same-origin Next.js API boundary. The original and citation endpoints
recheck the server-owned workspace, active document version, validation state, byte count, and
checksum before returning source content; the browser never receives workspace credentials or
connects directly to PostgreSQL.

For frontend development with the provider-backed stack, stop the Compose web service
and explicitly publish FastAPI on loopback for the host Next.js process. Wait for
active requests to finish first because changing ports recreates the API container.

```shell
docker compose --env-file .env -f compose.yaml -f compose.m1-live.yaml stop web
docker compose --env-file .env -f compose.yaml -f compose.m1-live.yaml -f compose.api-local.yaml up --detach --wait api
pnpm dev
```

The override defaults to `127.0.0.1:8000`. If you change `INVESTMENT_RESEARCH_API_PORT`,
set `INVESTMENT_RESEARCH_API_ORIGIN` for the host Next.js process to the matching HTTP
loopback URL. Direct host tools such as the expansion pilot's optional collection mode
also require the override on their expected port. The queue recovery verifier adds it
automatically for its isolated HTTP probe.

After stopping `pnpm dev`, restore the web-only stack by omitting the override.
Recreate the API even if a previous container still publishes its port.

```shell
docker compose --env-file .env -f compose.yaml -f compose.m1-live.yaml up --detach --wait api web
```

Stop the Compose stack without deleting its named volumes:

```shell
docker compose --env-file .env -f compose.yaml -f compose.m1-live.yaml down
```

### Optional local LangSmith tracing

Use this overlay only with a local archive containing approved public or synthetic demo data.
It sends technical API traces to the EU LangSmith endpoint in a project-based workspace under
`investment-research-local`. It does not attach questions, answers, prompts, source passages,
or archive record IDs. Research and readiness do not wait for LangSmith.

With an EU LangSmith key scoped to the demo workspace, write the key to the ignored
`.secrets/langsmith_api_key` file. From the repository root, recreate the live API with the
additional overlay:

```shell
docker compose --env-file .env -f compose.yaml -f compose.m1-live.yaml \
  -f compose.langsmith.yaml up --build --detach --wait api
```

Run a demo question and open the `research.answer` trace in the LangSmith project. Expand it
to inspect retrieval, context preparation, generation, and evidence checking. On
`research.retrieve`, `retrieval.filter.*` shows the explicit document count, which other filter
types were active, and the temporal mode. Where company priority is evaluated,
`company_priority.*` shows why it was applied or skipped, the number of preferred candidate
documents, and the number of company matches when known. A zero explicit document count means
no document selection was supplied. Filter values such as names, dates, and IDs stay local.
Use the [evaluation report](../eval/README.md#review-retrieval-ranks) for
the underlying passages and per-stage ranks.

To disable the export, rerun the same Compose command without `-f compose.langsmith.yaml`.

For a host-run development API, the same opt-in uses
`INVESTMENT_RESEARCH_LANGSMITH_API_KEY`. Existing `OTEL_EXPORTER_OTLP_*` settings disable this
integration and emit a technical warning because the SDK could otherwise merge additional
export destination settings or headers.

## Verify changes

The source field rename to `username` requires the API, worker and web to be rebuilt together
using the normal Compose startup command. Migration `0023_source_username` only renames the
captured and edited fields; values, validation and column types stay unchanged.

For reproducible, opt-in retrieval-only or full-RAG research experiments, see
[evaluation profiles and fresh research collection](../eval/README.md#run-a-new-research-evaluation).
The repository-root `pnpm eval:preview`, `pnpm eval:run`, `pnpm eval:report` and
`pnpm eval:compare` commands provide the [short workflow](../eval/README.md#short-workflow-commands).
The default preview makes no provider calls; paid execution requires explicit confirmation and
separate run limits. Generated contexts, answers and manifests stay under ignored `outputs/`.
New recordings also capture provider-reported tokens and estimated usage costs per case and
role/model. Reports distinguish these estimates from conservative reservations, unknown usage
after failures and excluded Pinecone database charges. Historical runs remain unchanged.

### Local HTTP security checks

Run these checks from the repository root with Docker available and the pinned
Chromium installed. Stop any existing Next.js development server for this
checkout first. The development check starts its own server on loopback port
53101 and uses a synthetic HTTP fixture on 53102. Both ports must be free.

```shell
pnpm --filter @investment-research/frontend exec playwright test --config playwright.dev.config.ts
uv run --directory backend --locked python -m scripts.verify_queue_recovery
uv run --directory backend --locked python -m scripts.verify_m0_runtime
uv run --directory backend --locked python -m scripts.verify_m1_runtime
```

Queue recovery checks the opt-in API port. M0 covers the page and API proxy
with foreign authorities. M1 checks the running web and API bindings and
executes the Chromium write tests. Do not use `--skip-browser` for this gate.
See the [local HTTP boundary](04-security-and-operations.md) for the policy.

### Local checks before pushing or merging

After installing dependencies, run one command from the repository root.

| Command | Scope |
| --- | --- |
| `pnpm --silent check` | Validate the pre-commit configuration, run all hooks on tracked files, then run frontend tests and build. |
| `pnpm --silent check:full` | Run the same checks, then verify Docker connectivity, PostgreSQL, backend images, object storage, parser and OCR isolation, offline SEC HTML import, queue recovery, M0 and M1 runtime journeys and cleanup. |

The hooks cover backend formatting, lint, types and unit tests, OpenAPI, and
frontend formatting, lint and types. Stage new files to include them in Git-based
hooks. The full run requires a running Docker engine and Playwright Chromium
(see installation below). Neither command runs paid smoke tests.

Both commands stop on the first failure and exit nonzero. At the end, they list the
time of each step. The backend unit tests run in up to six processes, one test file
in exactly one of them. Tests must therefore not depend on another test file.
The last line is green
on success or red with the failed step. The short forms `pnpm check` and
`pnpm check:full` run the same checks, but pnpm can append its own lifecycle
error after the red line. Use `--silent` to suppress that footer. GitHub Actions
also checks clean installs, Dockerfiles and Compose configuration separately.

Run `node --test scripts/check.test.mjs` to test the runner without Docker.

### Individual checks

Run the frontend checks from the repository root:

```shell
pnpm format
pnpm lint
pnpm typecheck
pnpm test
pnpm build
```

Run every configured pre-commit hook manually from the repository root:

```shell
uv run --project backend --locked pre-commit run --all-files --show-diff-on-failure
```

Run the backend checks from `backend/`:

```shell
uv run --locked python -m scripts.verify_backend
```

For focused feedback while editing, pass one or more backend Python files. Pytest runs only for
selected `test_*.py` files:

```shell
uv run --locked python -m scripts.verify_paths \
  src/investment_research/modules/evidence/persistence.py \
  tests/unit/test_evidence_persistence.py
```

With Docker running, execute the complete PostgreSQL verification in an automatically created and
removed disposable environment:

```shell
cd backend
uv run --locked python -m scripts.verify_postgres
```

Verify the SeaweedFS S3 contracts in a separate internal Docker environment. The command creates a
migrated disposable PostgreSQL database, generates disposable credentials, captures and reopens an
original through the real API contract, checks concurrency, isolation, permissions, and restart
persistence, and removes its unique containers, networks, volumes, and verification image:

```shell
uv run --locked python -m scripts.verify_object_storage
```

Verify the pinned non-root backend image targets from `backend/`. This command builds the API,
migration, seed, worker, parser, and OCR targets, checks their runtime contents and image metadata,
starts the API against a freshly migrated disposable PostgreSQL database, verifies `/health` and
`/ready`, and removes all resources it created:

```shell
uv run --locked python -m scripts.verify_backend_images
```

Verify the parser's final runtime boundary from `backend/`. This command starts an isolated parser
and Redis, inspects container restrictions, actively checks denied secret, filesystem, backend, and
external-network access, parses the frozen PDF through the worker-to-parser protocol, verifies safe
limit failures, and removes its disposable resources:

```shell
uv run --locked python -m scripts.verify_parser_isolation
```

Verify the optional OCR service in the same way. The worker reads a synthetic scan through the
real parser and OCR service. Damaged and hostile images must not stop the service:

```shell
uv run --locked python -m scripts.verify_ocr_isolation
```

The OCR libraries belong to the dependency group `ocr`. `uv sync` does not install them locally.

Verify the complete automatic M0 fixture journey from `backend/`. The command creates a fresh
disposable runtime with random loopback ports and credentials, starts the containerized web, API,
worker, parser, PostgreSQL, Redis, and SeaweedFS services, and runs a credential-free acceptance
client attached only to the frontend network. That client loads the web page and sends every upload,
status, research, evidence, and original request through the same-origin web proxy. It waits for
Celery and the isolated parser to reach `LEXICAL_READY`, verifies the validated answer, exact
citation, original bytes, and insufficient-evidence response. It also verifies that a synthetic
PDF close to the 25 MiB upload limit can be captured, processed, and downloaded byte-for-byte.
The command removes every resource it created:

```shell
uv run --locked python -m scripts.verify_m0_runtime
```

The local Compose stack gives the API an 80 MiB and the worker a 32 MiB private `/tmp` for the
default 25 MiB upload limit. The API can hold the multipart upload, its verified copy, and the
S3 adapter's checksum spool. The single-concurrency worker spools one verified original. If you
raise `INVESTMENT_RESEARCH_MAX_UPLOAD_BYTES`, size `INVESTMENT_RESEARCH_API_TMPFS_SIZE` for three copies
and `INVESTMENT_RESEARCH_WORKER_TMPFS_SIZE` for one, with headroom within each container's memory
budget. Recreate the API, worker, and parser to apply a changed upload limit. Rebuild the web image
as well so the same-origin proxy can buffer the configured upload plus multipart framing.

Verify the complete credential-free M1 PDF and pasted-text journeys from `backend/`. Before the
first local run, install the Chromium build pinned to the repository's Playwright version from the
repository root:

```shell
pnpm --filter @investment-research/frontend exec playwright install chromium
```

Then run the complete gate with Docker available:

```shell
uv run --locked python -m scripts.verify_m1_runtime
```

The M1 verifier creates a fresh isolated Compose project with random loopback ports and disposable
credentials. It first exercises PDF and pasted-text capture, processing, lexical and deterministic
dense retrieval, answer validation, citation resolution, byte-identical originals, repeatability,
safe insufficiency, and prompt-injection refusal through the same-origin HTTP boundary. Playwright
then drives the visible Chromium interface through both media journeys, opens the validated PDF at
its stored physical page, and highlights the exact verified pasted-text range. The required run uses
credential-free deterministic provider implementations and incurs no OpenAI or Pinecone spend. It
scans application logs for protected values and removes its containers, networks, volumes, and
uniquely tagged acceptance image after success or failure.

The pasted-text browser journey opens the first incognito citation against the isolated
API and verifies the original text. It then starts a separate saved chat, checks the
citation, confirms a year-specific follow-up without supporting evidence, reopens both
turns, and resets the next interpretation without submitting it. The fixture has no
answer for the projected year. A separate routed test in `conversations.spec.ts` covers a
supported follow-up with a new citation. It also exercises lost admission and replay with
the same submission key, draft and source isolation when switching chats, and access to
the final source above the composer in a 24-turn conversation.

The M1 verifier runs every Playwright spec in `frontend/e2e/`. Specs that answer API calls with
synthetic routed responses, such as `research-output-modes.spec.ts` for prompt export and
sources-only, can also run against a local web server alone. Start `pnpm dev` in `frontend/`, then
run from the repository root:

```shell
pnpm --filter @investment-research/frontend test:browser e2e/research-output-modes.spec.ts
```

Each Playwright invocation writes to `frontend/test-results/run-<runner-pid>/`.
CI HTML reports use `frontend/playwright-report/run-<runner-pid>/`. This keeps
concurrent runs from clearing each other's recordings. Use the trace path printed
by the failing run. By default, `--last-failed` follows the most recently
finished run. To retain separate retry lists, pass a different
`--last-failed-file` to each invocation and reuse that path for its retry.

### Time the steps of a search

This command shows which step of an archive search is slow. It needs the running local stack, only
reads the database and calls no provider. Keyword hits stand in for the vector search, so the
times of OpenAI and Pinecone are missing. Run it from the repository root after rebuilding the API:

```shell
docker compose exec -T api /app/.venv/bin/python - < backend/scripts/search_speed_check.py
```

For queries above 300 ms, it also prints their names and the plan of the slowest one. Plans leave
out conditions, because these contain search words. To time other questions, add them in quotes
after the `-`.

On 2027-01-01 it found that PostgreSQL expected one row instead of the whole archive and chose a
slow join order. The archive held 160 documents and about 16,500 searchable passages. The
application now fixes the join order for these reads. One run each for the IREN question:

| Step | Before | After |
| --- | ---: | ---: |
| Check the archive hits of the vector search | 2,970 ms | 8 ms |
| Choose passages, including the page search | 11,127 ms | 138 ms |
| All steps | 14.3 s | 0.35 s |

A research question with Luna pointwise runs this search twice, before and after grading. Only the
second run adds the headings and the next pages of tables. The check takes up to eight tables from
the keyword hits for these two steps, because it does not grade passages.

On the same day, a question whose selected passages included six tables took 114 s. The read of
their next pages had the same slow join order and took 107 s. With the fixed join order, the same
query took 44 ms.

### Compare individual and batched evidence checks

From `backend/`, preview the comparison and its estimated upper cost bound:

```shell
uv run --locked python -m scripts.compare_evidence_support
```

The comparison uses seven fixed statements in three groups. Quotes and attribution prefixes
come from the pinned, reviewed synthetic M1.5 catalog. The same inputs go to the current
contextual support adapter individually and in batches. The report lists expected and observed
judgments, total provider-call time, token counts, and estimated charges for each variant.

To explicitly authorize a live Luna run, provide the existing host secret file and a spend
ceiling in USD. The command calls OpenAI using public synthetic inputs.

```shell
INVESTMENT_RESEARCH_OPENAI_GENERATION_API_KEY_SECRET_FILE=.secrets/openai_generation_api_key \
  uv run --locked python -m scripts.compare_evidence_support \
  --execute --confirm-public-synthetic --max-spend-usd 0.08
```

The spend ceiling uses the repository's configured model prices and conservative request
reservations. The script checks the full reservation before loading the key. Treat latency
and judgment agreement in this small sample as observations.

## Seed or reset local data

The normal Compose startup migrates the database automatically but intentionally does not seed
business data. With the stack running, create the two deterministic synthetic M0.0 workspaces from
the repository root through the short-lived internal tool container:

```shell
docker compose --env-file .env --profile tools run --build --rm --no-deps seed
```

Repeated seed runs are safe: identical workspaces remain unchanged, while conflicting data under a
deterministic seed identifier aborts without being overwritten.

To remove only the fixed local Compose project's PostgreSQL and SeaweedFS volumes, rebuild the
complete runtime, and restore the synthetic seed, run the guarded reset from `backend/`:

```shell
cd backend
uv run --locked python -m scripts.reset_local
```

The command validates the repository and working directory and proceeds only after the exact
displayed confirmation phrase is entered. It cannot accept an arbitrary project name or deletion
path. The reset permanently deletes data in the named local project's volumes; it does not target
other Compose projects. Do not use it for shared or production data.

For a non-destructive schema, seed, drift, and migration-cycle proof against a disposable database,
run `uv run --locked python -m scripts.verify_postgres` from `backend/`.

CI runs the deterministic frontend and backend checks, migrates an empty PostgreSQL 17 service,
applies the synthetic seed, runs all PostgreSQL integration tests, checks metadata drift, and proves
the reviewed migration can downgrade to base and upgrade back to head. A separate image job validates
the Dockerfile and Compose configuration, then builds and exercises every backend target through the
same disposable API-readiness gate used locally. The processing-runtime job exercises the
credential-free parser boundary and real Celery/Redis recovery after forced pool-worker loss in
separate disposable Compose projects with generated credentials and automatic cleanup. It then
runs the complete automatic fixture journey through capture, processing, research, exact evidence,
repeated-answer evidence reuse, original access, and the insufficient-evidence control case. The
journey scans captured application logs for injected credentials and fixture evidence text. An
`always()` final step fails the job if any scoped verifier container, network, volume, or temporary
acceptance image remains. Configure the stable `Complete M0 runtime` check as required in branch
protection; workflow YAML cannot enforce that repository setting.

API startup requires the repository-owned `config/rag.toml`. Compose mounts it read-only at
`/config/rag.toml`; standalone API image checks, object-storage API contract containers, and the
one-off queue-recovery capture/deletion probes must provide the same read-only configuration.
The regular worker, parser, and migration containers do not need it. Missing or invalid
configuration remains a startup error rather than silently selecting defaults. Compose policy
tests accept omitted false-valued JSON fields but still reject enabled host-path creation.

Set `[generation].statement_evidence_limit` in `config/rag.toml` to tune M1.5 citation selection.
It accepts integers from 1 to 10 and defaults to 5. Restart the API after editing the value.
The provider schema, prompt, and server-side source-unit resolver use the same setting.

The M0/M1 runtime journeys validate the additive `research.context` event separately from the
accepted answer sequence. They require scoped, schema-valid context before accepted answers,
reject duplicate or late context and mismatched request IDs, and retain unexpected events so the
existing strict answer/citation assertions still fail on incompatible streams.

Browser deletion tests require an empty focused selection to remain non-queryable after cleanup
admission; switching back to archive-wide research must be explicit. Workspace tests operate the
visible import labels and derive diagnostic quote offsets from Unicode code-point lengths.

## Update API contracts

FastAPI routes and their Pydantic models define the contracts. Keep the
default application snapshot separate from the optional SEC routes. The
SEC export reads route definitions without starting workers or connecting
to EDGAR. Its two HTML evidence routes require isolated HTML acceptance.
Do not edit files under `frontend/src/lib/api/generated/` manually.

Regenerate both snapshots and their TypeScript declarations from the repository root.

```shell
cd backend
uv run --locked python -m scripts.export_openapi
uv run --locked python -m scripts.export_openapi --sec
cd ..
pnpm --filter @investment-research/frontend contracts:generate
```

Verify both snapshots and the corresponding declarations independently.

```shell
cd backend
uv run --locked python -m scripts.export_openapi --check
uv run --locked python -m scripts.export_openapi --sec --check
cd ..
pnpm --filter @investment-research/frontend contracts:check
```

## Dependency and image maintenance

The following security checks depend on external registries and are currently run manually:

```shell
pnpm audit
pnpm audit signatures
cd backend
uv audit --locked
```

Versions and digests are maintained in the package manifests, lockfiles, and
`backend/Dockerfile` and `frontend/Dockerfile`. The frontend builder uses Corepack and pinned pnpm;
its unused npm/npx installation is removed. Project audits do not cover the package manager's own
bundled packages or operating-system packages, so review builder and final runtime images separately.

Backend runtime images omit pip, its command-line entry points, and the optional ensurepip bootstrap
package. Dependencies are installed by uv during the build; rebuild the image to change them. The
builder and host development environments keep their existing tools.

The seven-day npm release-age policy and strict peer checks remain enabled. An exception for one
security release does not approve other versions or tools. Updating npm packages or Docker images
does not update an already-installed local Node.js runtime; keep the Node 24 installation current.

Parser dependency updates must keep the active processing profiles aligned with the installed
parser version. Rebuild the API, worker, and parser together. Existing processing runs retain their
recorded parser version; do not relabel an older run to bypass a version mismatch.

The approved `pypdf==7.4.2` exception admits artifacts before 2026-12-20 UTC to address
the [ASCII85Decode memory limit](https://github.com/py-pdf/pypdf/security/advisories/GHSA-rv89-cpj4-746j)
as well as the earlier CMap fixes. Retain the seven-day default for other packages.
Drain queued parsing work before switching versions. Old runs with published chunks can
retry eligible indexing failures using those chunks. A pending parse bound to another version of the
same library cannot run under the new version. Never overwrite the recorded version.
New PDFs use PDFium. pypdf stays installed for waiting runs and the
[way back](18-pdfium-activation-plan.md#5-work-blocks).

For new PDF pages the adapter separates adjacent digits when the second text run is
smaller and raised in the same axis-aligned text frame. Apply spacing only if the
visitor output reproduces the complete plain page text. Count added spaces toward the
extraction limit before producing page-relative source ranges. This rule cannot identify
all footnotes, including marks already merged into one run. Exercise it with
`tests/unit/test_pdf_financial_text.py` during parser upgrades.

See [dependency and container verification](./security-verification.md) for dated results,
verification methods, and limitations. Detailed open-finding notes stay local and outside version
control. The public summary is historical evidence, not a current clean bill of health or approval
to ignore findings. Do not commit raw scanner/test logs, credentials, private endpoints, full
prompts, or private document content.

## Current architecture

- `frontend/` contains the Next.js, TypeScript, and Tailwind CSS web application.
- `backend/` contains the shared FastAPI, Celery worker, parser, and application package and tests.
- `backend/Dockerfile` provides reproducible non-root API, Celery worker, and private parser and
  OCR targets.
- `compose.yaml` provides PostgreSQL, authenticated Redis, the Celery worker, the credential-free
  parser, the API, and internally isolated SeaweedFS master, volume, filer, S3 gateway, and one-shot
  bucket bootstrap services. PostgreSQL has no normal host port and the backend network is internal.
  The API alone bridges the loopback-facing frontend network to backend and storage-data; the worker
  alone bridges backend, storage-data, parser, and the optional OCR service, which only the profile
  `image-text` starts. `compose.test.yaml` adds a separate test-only
  bridge and loopback database port for isolated host-driven verification. `compose.m1-live.yaml`
  adds the approved live M1 provider configuration, role-scoped secret mounts, and a dedicated
  outbound network for the worker's OpenAI and Pinecone calls. The parser stays on its internal
  network; this outbound network is not a domain allowlist.
- `.secrets/` is an ignored local source directory for Compose secret mounts; it is not application
  configuration, a production secret manager, or a place for shared credentials.
- The API lifecycle owns one SQLAlchemy engine and session factory. Module repositories use the
  reviewed Alembic-managed PostgreSQL schema and caller-owned transaction boundaries.

## Project documentation

The compact project specifications are the sources of truth:

- [Product scope](./01-product-scope.md)
- [System design](./02-system-design.md)
- [Domain model](./03-domain-model.md)
- [Security and operations](./04-security-and-operations.md)
- [Delivery plan](./05-delivery-plan.md)
- [Future features](./06-future-features.md)
- [M0.0 architecture flows](./07-m0-0-architecture-flows.md)
- [M0.0 implementation plan](./08-m0-0-implementation-plan.md)
- [M0 implementation plan](./09-m0-implementation-plan.md)
- [M1 implementation plan](./10-m1-implementation-plan.md)
- [M1 contract freeze](./11-m1-contracts.md)
- [M1.5 RAG quality proof plan](./13-m1-5-rag-quality-plan.md)
- [M1.5 portfolio evidence and demo](./14-m1-5-portfolio.md)
- [M2 implementation plan (draft)](./12-m2-implementation-plan.md)

Accepted architectural decisions are recorded in [`docs/adr/`](./adr/).
