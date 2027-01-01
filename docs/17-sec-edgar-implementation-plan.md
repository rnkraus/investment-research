# P3.1 — SEC EDGAR client and manual filing import

**Status:** The [website discovery flow](#8789--website-discovery) supports
opt-in issuer and filing searches, [document selection](#810--document-selection),
[explicit confirmation](#811--import-confirmation),
[import progress](#812--import-progress),
[selective recovery](#813--recent-imports-and-selective-recovery) and
[archive integration](#814--archive-integration). [Local HTML import](#8141--local-html-archive-import)
and [HTML chat](#8142--local-sec-html-chat) are separate local opt-ins.
The standard runtime keeps SEC access off.
The [Step 10 closeout](#step-10--stabilization) supersedes earlier implementation
notes. Local P3.1 text acceptance passed on `545fc621`. Earlier measurements are
historical and do not authorize a new live run or product activation.

**Goal:** Find a company, choose a filing or an individual exhibit, import it into
the current workspace and open the exact passage cited by a research answer.

The [product roadmap](16-product-roadmap.md#phase-3) defines scope. At the start of
each step, review the existing code, decide how to implement that step and agree on
the first work block and its checks. Leave later design choices open. Follow the
[repository workflow](../AGENTS.md#implementation-step-order) and verify each step
before moving on.

## Steps

| Step | Goal | Completion check |
| --- | --- | --- |
| 1. Scope and service boundaries | Map company lookup, filing discovery and manual import onto existing services. Identify the reads a future MCP server can reuse. | Walk through a 10-Q and a 6-K exhibit from selection to citation. Record ownership, missing capabilities and decisions needed before coding. |
| 2. SEC access | Establish reliable access to approved SEC endpoints. Verify current [SEC fair-access guidance](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data) before live use. | Synthetic tests cover an identifying user agent, shared rate limits, caching, bounded retries and failure handling. |
| 3. Company lookup | Resolve a ticker or company name to an SEC Central Index Key (CIK). | Test exact, ambiguous and unknown matches. Never silently choose between issuers. |
| 4. Filing discovery | Browse recent and historical submissions for 10-K, 10-Q, 8-K, 20-F and 6-K. List primary documents and exhibits, including EX-99.1 and EX-99.2. | Filter by form and date. Verify each exhibit belongs to the correct filing and can be selected independently. |
| 5. Manual import | Prove capture and provenance with synthetic PDFs and exercise bounded HTML transport separately. | Preserve CIK, accession, form, document identity, filing date and available period. Distinguish publication from import. Verify scoped retries without duplicate processing. Record live transport results separately under block 4.16. |
| 6. HTML text | Bind versioned Selectolax text blocks to immutable originals under ADR-0024. | Prove isolation and exact block replay. Verify a real HTML import in a disposable stack under block 4.16. |
| 7. Research and citations | Make eligible imported documents searchable through the shared research path. | Open a citation at the exact source passage in a safe view. Verify that deleted, foreign and temporally ineligible sources cannot enter new answers. |
| 8. Website | Add SEC EDGAR to the existing document import flow. | Select a company, filing and individual documents. Confirm import, inspect progress and handle duplicates or errors without losing selection. |
| 9. Acceptance | Verify the complete desktop workflow and document its limits. | Pass the scenarios below and the existing PDF and pasted-text regression checks. Record results and open limitations. |
| 10. Stabilization | Protect business text, budget final requests, update recovery and align verification. | Pass the full runtime suite and record the current profile replay separately. |

## Step 1 — Browse first, import selected documents

In **New document → SEC EDGAR**, search by ticker or name, confirm the issuer,
filter by form and date, then expand a filing. Each primary document and exhibit
has its own checkbox. Selections can span filings. Show the selected count and
enable **Import selected** only when at least one document is selected.

```mermaid
sequenceDiagram
    participant UI as Website
    participant API as FastAPI
    participant SEC as SEC service
    participant DB as PostgreSQL
    participant Worker as Celery worker
    participant EDGAR as SEC.gov
    participant Archive as Document capture
    UI->>API: Search issuers or browse filings
    API->>SEC: Request metadata
    SEC->>EDGAR: Read issuer, filing or exhibit metadata on cache miss
    EDGAR-->>SEC: Metadata
    SEC-->>API: Matching records
    API-->>UI: Results and selectable documents
    UI->>API: Import selected document identifiers
    API->>SEC: Validate selection in the trusted workspace
    SEC->>DB: Commit job, ordered items and filing outbox intents
    SEC-->>API: Import ID
    API-->>UI: 202 Accepted with import ID
    loop Each filing delivered through the outbox and broker
        Worker->>DB: Claim pending filing work
        Worker->>SEC: Resolve pending selections under one filing budget
        SEC->>EDGAR: Check metadata on miss and read a fresh index
        SEC-->>Worker: Verified documents or filing error
        opt Filing verified
            Worker->>DB: Record unavailable formats without fetching originals
            loop Each pending document with an enabled format
                Worker->>DB: Reserve scoped source or check existing binding
                alt Compatible retained source
                    Worker->>DB: Link verified issuer and record existing capture
                else Reservation acquired
                    Worker->>SEC: Download verified original
                    Worker->>Archive: Capture original with scoped source claim
                    Archive->>DB: Commit capture, source, item and processing intent together
                    Archive-->>Worker: Document and processing identifiers
                else Contention or conflict
                    Worker->>DB: Defer busy item or report source conflict
                end
            end
        end
        Worker->>DB: Persist progress or bounded retry
    end
    opt Reopen after reload
        UI->>API: List recent imports
        API->>DB: Read open jobs first within the workspace
        API-->>UI: Import IDs, labels, timestamps and counts
    end
    UI->>API: Poll import status by ID
    API->>DB: Read workspace-scoped progress
    API-->>UI: Ordered item outcomes and processing status
```

Browsing, previewing, checking boxes and cancelling create no archive entries,
processing jobs or embeddings. A bounded metadata cache is allowed. Only explicit
confirmation starts import. Reject empty selections and verify each identifier
against the filing server-side. Never accept arbitrary download URLs.

| Responsibility | Existing boundary and remaining decision |
| --- | --- |
| Issuer lookup | The SEC service resolves the public CIK. [Companies](../backend/src/investment_research/modules/companies/README.md) owns local company identities. Decide how to link them in step 3. Browsing never creates a local company. |
| Filing discovery | Share read-only issuer, filing and document lookups with the future MCP adapter. Keep import outside its tool set. |
| Capture | Reuse [document capture](../backend/src/investment_research/modules/documents/README.md) and its durable processing intent. Define provenance and concurrent retry handling in step 5. |
| Processing and evidence | Existing capture supports PDF and pasted text. Apply the block 4.15 isolation and evidence gates before enabling SEC HTML. Only eligible, searchable documents enter research. |

### Walkthroughs to verify during implementation

- **10-Q:** Select the primary report only. Import it, wait for searchable status,
  ask about a narrative passage and open its exact citation. Verify that a
  neighboring table cannot supply an inferred period or unit. For a table value, compare
  the shown row, column and unit with the original table.
- **6-K:** Select only EX-99.2. Leave the cover document and EX-99.1 unchecked.
  Import the exhibit, ask about its contents and reopen the same passage from
  saved history. Retrying the selection must not duplicate the exhibit or embeddings.

## Step 2 — SEC access

### Block 2.1 — Metadata client

The [read interface](../backend/src/investment_research/modules/sec/__init__.py)
supports the SEC [ticker and exchange directory](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data)
and [submissions by CIK](https://www.sec.gov/search-filings/edgar-application-programming-interfaces).
The [HTTPS adapter](../backend/src/investment_research/infrastructure/sec.py) builds
fixed GET targets, pads positive CIKs to ten digits and rejects redirects.
These JSON endpoints expect an object of at most 16 MiB. The directory and recent
filing parsers validate the corresponding records before caching.

`SecClientSettings` requires a contact email for the identifying User-Agent.
Connect and read timeouts default to 5 and 10 seconds. No application startup
configuration or new credentials are required. [Synthetic tests](../backend/tests/unit/test_sec_http.py)
exercise the transport without contacting EDGAR.

### Block 2.2 — Shared request admission

Each HTTPS attempt needs an atomic Redis `SET NX PX` reservation before connecting.
Both SEC hosts share one key across workspaces. All callers must use the same Redis
database and supply a synchronous client with bounded connection and socket timeouts.
The caller owns the Redis connection pool.

The 201 ms slot spaces admissions at most five per rolling second while Redis retains
the key. The extra millisecond accounts for clock granularity. A failed HTTP attempt
keeps its slot. Block 4.9.1 bounds waiting for a busy slot. Missing Redis,
connection errors and unexpected replies block access without a local fallback.
Redis state loss can reset the current slot. This limits admission times, not arrival
times at the SEC.

[Deterministic tests](../backend/tests/unit/test_sec_admission.py) cover contention,
time boundaries and outages. The [isolated queue check](../backend/scripts/verify_queue_recovery.py)
also verifies contention and expiry configuration with two real Redis connections.

### Block 2.3 — Retries and shared backoff

The client allows two retries by default (`max_retries` from 0 to 2). Every attempt
needs fresh admission. Transport timeouts, connection failures such as resets and
incomplete HTTP reads consume attempts. Wait one second before the first retry and
two before the second. Redis failures, invalid metadata, redirects and permanent
HTTP errors such as 403 and 404 stop the call.

HTTP 408, 429, 500, 502, 503 and 504 extend the same Redis slot atomically, even
on the final attempt. The longer pause wins. Accept [Retry-After](https://www.rfc-editor.org/rfc/rfc9110.html#section-10.2.3)
as seconds or an HTTP date, with a one-day ceiling. A 429 triggers at least
ten minutes of shared backoff following the [SEC access policy](https://www.sec.gov/about/privacy-information).
Return the HTTP error immediately when the wait would exhaust the budget.

The monotonic budget (`total_timeout_seconds`, default 15, range 1–120) covers all
attempts and waits for one resource. Block 4.9.2 also bounds the service operation.
Cap socket timeouts by the remaining budget and check between
body reads. Reject late results. Blocking DNS, Redis and in-progress socket operations
can delay return beyond the deadline. The budget does not cancel those operations.
See [offline retry tests](../backend/tests/unit/test_sec_retries.py).

### Block 2.4 — Bounded public metadata cache

The [Redis cache](../backend/src/investment_research/infrastructure/sec_cache.py)
holds public SEC metadata and transient discovery checkpoints. It uses a versioned namespace separate from
workspace records, processing jobs and the admission key. Each attempt checks
the cache before admission, within the original time budget. A hit during shared
backoff needs no HTTP request and does not refresh the expiry.

| Resource | Lifetime | Payload limit |
| --- | --- | --- |
| Ticker and exchange directory | 24 hours | One 2 MiB entry |
| Recent filings and manifest | 15 minutes | 16 issuer slots of 896 KiB, shared with history |
| Validated history projections | 24 hours per file | Within the same issuer slot |
| Filing search checkpoints (block 4.9.4) | 15 minutes | 8 slots of 256 KiB each |

The 18 MiB payload ceiling leaves room for the broker in the shared 128 MiB
Redis instance. Redis overhead is additional. Block 4.10 supersedes per-file
modulo placement. Validate directory rows against the field count and issuer
projections against the requested CIK and descriptor.

Invalid entries and read failures count as misses. Fresh access still requires
Redis admission. Only successful, structurally valid responses are eligible for
storage. Oversized cache candidates within the HTTP limit and failed writes
leave the current result usable. See [cache tests](../backend/tests/unit/test_sec_cache.py).

### Block 2.5 — Configuration and acceptance

Only an explicit call to [load_sec_client_settings](../backend/src/investment_research/settings.py)
reads `INVESTMENT_RESEARCH_SEC_CONTACT_EMAIL` from the process or, when unset,
from the local repository-root `.env`. The client sends `Investment Research`
followed by the configured address as its User-Agent. Use only a synthetic address
in tests. No contact is required to start the API, worker or scheduler.

Use `open_sec_client(queue, settings)` as a context manager with the existing
validated queue configuration. It owns a pool of up to eight connections to the
shared Redis database, with two-second connection and socket timeouts and no
driver retries. Leaving the context closes the pool even when a request fails.
Loading settings alone never starts a request.

- [Offline composition tests](../backend/tests/unit/test_sec_runtime.py) cover
  invalid configuration, a 503 followed by a successful retry, a cache hit and
  cleanup after failure. The backend and frontend checks passed locally.
- [Queue recovery verification](../backend/scripts/verify_queue_recovery.py)
  runs in the existing isolated Compose CI job with synthetic HTTP responses.
  Verify that a Redis outage blocks HTTPS, a shared cooldown permits only cache
  hits and two independently opened clients reuse one issuer response. Require
  the SEC confirmation line and successful completion of the full verifier.
  Retain the full verification output in CI for direct confirmation.
- Keep live EDGAR checks separate and opt-in. Before any live test, confirm the
  shared Redis check, review current SEC access rules and supply an authorized
  contact. No live SEC probe or application endpoint is enabled by this block.

## Step 3 — Company lookup

### Block 3.1 — Issuer and listing validation

The [SEC contracts](../backend/src/investment_research/modules/sec/contracts.py)
separate the issuer (CIK and name) from its listing (ticker and nullable exchange).
These immutable public records carry no local company ID. A CIK is a positive
integer or one to ten ASCII decimal digits, normalized to ten digits for directory
entries and submissions requests. Names and symbols use the existing company
normalization rules.

The [directory parser](../backend/src/investment_research/modules/sec/directory.py)
matches columns by name and preserves every association, including multiple
listings for one CIK. Additional named columns are allowed. Reject the entire
snapshot on invalid structure or row data so that a dropped row cannot make an
ambiguous match appear unique. Invalid cached snapshots count as misses. Invalid
fresh responses fail without a cache write. See [directory tests](../backend/tests/unit/test_sec_directory.py).

### Block 3.2 — Grouping

Group by CIK alone. Collapse identical ticker/exchange pairs and retain distinct
listings. Equal names or tickers across CIKs do not merge issuers. For one CIK,
reject conflicting normalized names before caching. Choose the lexicographically
first spelling among case variants for provider-order independence.
See [grouping tests](../backend/tests/unit/test_sec_grouping.py).

### Blocks 3.3 and 3.4 — Search and resolution

The [lookup rules](../backend/src/investment_research/modules/sec/lookup.py) rank
exact CIK, ticker and issuer name ahead of ticker prefix, name prefix and literal
name substring. Break ties by case-folded name and CIK. Ticker comparisons require
ASCII. Each issuer appears once. Return up to 20 issuers by default (limit 1–100)
and report the full count.

Resolution considers all exact matches before limiting display results. One distinct
CIK yields `RESOLVED`. Multiple CIKs yield `AMBIGUOUS`, even across match types.
Partial matches alone yield `NOT_FOUND`. Provider failures remain errors.
See [lookup tests](../backend/tests/unit/test_sec_lookup.py).

### Block 3.5 — Shared service and verification

The [company service](../backend/src/investment_research/modules/sec/application.py)
accepts a `SecMetadataReader` and exposes `search_companies` and `resolve_company`
with a `SecCompanyQuery`. It reads the public directory only. It never writes
workspace companies or fetches individual filings. The reader owns cache freshness.

[Offline service tests](../backend/tests/unit/test_sec_company_service.py) exercise
the HTTP adapter with synthetic responses and simulated Redis, including reuse
across clients. Backend and frontend checks passed. Live directory compatibility
and interactive search performance remain unverified. Website integration belongs
to step 8 and the read-only MCP adapter to P3.5.

## Step 4 — Filing discovery

### Block 4.1 — Filing, document and filter contracts

The [immutable records](../backend/src/investment_research/modules/sec/contracts.py)
pair the issuer CIK with the dashed accession number. Its prefix may belong to a
filing agent. Keep the filing date separate from the optional reporting date and
timezone-aware acceptance time. The five supported forms exclude amendments.
An empty form filter includes all five. Date bounds are inclusive and the page
limit defaults to 25 (range 1–100).

Document candidates carry their own sequence and single-component filename.
The form or exhibit type determines the role. Only HTML and PDF candidates with
unknown or positive size are marked selectable. This hint cannot authorize import.
The index reader must still verify membership and the primary filename against
the filing. Import must verify the original content separately.
See [offline contract tests](../backend/tests/unit/test_sec_filing_contracts.py).

### Block 4.2 — Recent submissions

The [submissions parser](../backend/src/investment_research/modules/sec/submissions.py)
checks the requested CIK and requires aligned arrays throughout `filings.recent`,
including additional columns. It preserves provider order and skips out-of-scope
forms without shifting row indices. Missing, null or empty optional report dates,
acceptance timestamps and primary document descriptions become absent values.
Dates use YYYY-MM-DD and acceptance timestamps require an explicit offset or Z.

A malformed supported filing invalidates the response. The cache treats an invalid
entry as a miss and rejects invalid fresh responses before storage. An empty list
of supported filings is valid. See [synthetic tests](../backend/tests/unit/test_sec_submissions.py).

### Block 4.3 — Historical submissions

The [batch iterator](../backend/src/investment_research/modules/sec/filings.py)
returns recent filings first. Each subsequent advance reads at most one file from
`filings.files`, newest end date first, skipping ranges outside the inclusive
query window. An empty batch can precede more data. Only normal exhaustion means
completion. Propagate errors to the caller. Row filtering, global sorting and
pagination belong to block 4.4.

The [SEC submissions API](https://www.sec.gov/search-filings/edgar-application-programming-interfaces)
advertises historical files by date range. Accept only issuer-matched names of
the form `CIK##########-submissions-NNN.json` (001–999). Rebuild the fixed
`data.sec.gov/submissions/` target and reuse the existing admission and retry
budget per file within the shared service budget. Check column alignment, total
row count and filing dates against the manifest. Cache the supported rows with their full file descriptor because
history responses lack the recent response's issuer envelope.

Within one traversal, collapse identical supported filings by issuer and accession.
Reject conflicting metadata. [Offline tests](../backend/tests/unit/test_sec_history.py)
cover overlap, cache collisions, path validation and failed reads. Live file
naming and historical payload compatibility remain unverified.

### Block 4.4 — Filtered filing pages

[`list_filings`](../backend/src/investment_research/modules/sec/filings.py)
matches any selected form within the inclusive filing date range. Order by
filing date and then accession number, both descending. Read overlapping
history files through the last page item's date, including ties. Stop early
once the page order is settled and at least one further match is known.
Sparse filters can require all relevant files. No total count is computed.

Pass `next_cursor` as `after` to resume strictly after the last returned item.
The cursor binds the issuer, unordered form selection and date bounds. Page
size may change between ordinary pages. An interrupted scan uses the separate
continuation in block 4.9.4. The fingerprint detects filter mismatches and grants no
authority. Each request reads available metadata independently. Refresh from
the first page to see newer filings or corrections. See the [pagination
tests](../backend/tests/unit/test_sec_filing_pages.py).

### Block 4.5 — Filing index and exhibits

`filing_documents(filing)` builds a fixed HTTPS index path under
`www.sec.gov/Archives/edgar/data/` from the issuer CIK and accession. It shares
request admission, retries and deadlines with JSON reads. Each call fetches
the index directly (UTF-8 HTML, at most 2 MiB). No HTML is cached.

The [index parser](../backend/src/investment_research/modules/sec/filing_index.py)
reads the Document Format Files table without executing scripts or following
links. It requires the expected primary form and filename. Document links must
match one archive directory, the requested accession and the displayed filename,
including when wrapped in a recognized inline XBRL viewer path. See block 4.8.4
for joint filings. Reject duplicate sequences or filenames.
Return candidates in sequence order, preserving distinct exhibits of the same
type. Exclude graphics, the full submission text and the separate Data Files table.

The [offline tests](../backend/tests/unit/test_sec_filing_index.py) use synthetic
6-K, 10-Q and joint 10-K examples.

### Block 4.6 — Shared filing service

[SecFilingService](../backend/src/investment_research/modules/sec/application.py)
exposes read operations for future API and MCP adapters.

- `list_filings` returns the filtered page without requesting a filing index.
- `list_filing_documents` checks the issuer, accession and filing date against
  recent submissions and every historical file covering that day. It uses
  the confirmed filing to read the index and includes unsupported candidates
  with their selection status.
- `resolve_document` delegates to `resolve_documents` (block 4.11) for a single
  selection. It repeats those checks and reads the index again. It requires
  a selectable entry matching the sequence, filename and document type together.
  The result contains the filing and document metadata supplied by the reader.

An unconfirmed or unsupported selection raises `SecSelectionError`. Provider
errors and inconsistent metadata remain `SecAccessError` failures. The result
does not authorize an import. Step 5 owns workspace checks, explicit confirmation
and original download. See [service tests](../backend/tests/unit/test_sec_filing_service.py).

### Block 4.7 — Offline discovery acceptance

The [discovery tests](../backend/tests/unit/test_sec_discovery.py) exercise the
company and filing services with the production HTTP adapter, synthetic HTTP
responses and simulated Redis. The existing backend CI verifier runs them with
the unit suite. The scenarios cover all five forms, pagination into history,
selection of a recent 10-Q primary document and independent selection of each
historical 6-K exhibit (EX-99.1 and EX-99.2).

The tests check metadata-only requests, repeated index validation, unsupported
formats, a substituted filing and cache hits during shared backoff. They guard
against capture, embedding and answer generation during discovery. Stopping
after browsing models cancellation at the service boundary. Website cancellation
and original import remain unverified.

### Block 4.7.1 — Submissions issuer normalization

Normalize the requested and returned CIKs to ten digits before comparison.
Accept equivalent positive integers and ASCII digit strings with or without
leading zeros. Missing, invalid or mismatched issuer values raise `SecAccessError`
before cache writes. Invalid cached responses count as misses. The [regression
tests](../backend/tests/unit/test_sec_submissions.py) cover both cache paths
using synthetic submissions.

### Block 4.8.1 — Opt-in EDGAR diagnostics

The [one-off Compose profile](../compose.sec-live.yaml) mounts the
[probe](../backend/scripts/verify_sec_live.py) read-only and writes only to
the ignored `tmp/sec-live/` directory. Create that directory with write access
for the container user (UID 65532). Compose passes the configured contact and
the existing Redis credential to the container. Keep the shared Redis service
on the application's Compose project. No API, database or AI credentials are needed
by the probe. The base Compose configuration still requires its usual settings.

The CLI requires `--live` and rejects a nonempty `CI` variable. Before block 4.8.2,
confirm the Redis check, contact and current SEC access policy, verify container
startup with `--help` and obtain approval for live access. A run allows up to
30 admitted HTTP attempts including retries, with a 180-second budget for starting
requests and waiting. Blocking operations can overrun the budget. The shared
admission key remains unchanged. HTTP 403/429, exhausted slot waits and
gate failures stop the run. Individual format errors allow independent checks
to continue.

- Check ticker associations and independently fetch submissions for NVIDIA,
  Nebius, IREN, ASML, JPMorgan and Eversource. Sample one available history file
  per issuer and two for JPMorgan. This samples files rather than traversing
  every historical page.
- Use recent NVIDIA, IREN and ASML form rows plus fixed public 6-K controls for
  Nebius and ASML and one joint 10-K under two CIKs. Fixed controls test index
  parsing independently and cannot authorize imports. No original is requested.
- Start each run with an isolated namespace. For each JSON case, load once and immediately
  measure a second cache-only read. A miss is a warning. Index HTML stays uncached.
  Remove only this run's keys on exit. Existing TTLs bound abandoned keys.
- Each run directory contains bounded, untrusted HTTP 200 bodies as `.bin` files
  and a `report.json`. Keep raw files local. Do not execute or render them.
  Cold times include transport, waits, recording and adapter validation.
  HTTP times include connection setup. Wait times cover slot waits and retry sleeps.
  Parse times measure post-fetch checks, including independent index replay.
  Submissions parsing is included in cold time. Warm times include cache
  validation. Issuer byte counts measure the encoded field alone, excluding
  hash metadata and the manifest lookup string. A missing field reports zero.

Exit codes are 0 for completion with no failures (warnings allowed), 1 for
case failures and 2 for a controlled stop or configuration error. The
[offline tests](../backend/tests/unit/test_sec_live_probe.py) use simulated
HTTP and Redis. Normal CI must never invoke the live CLI.

### Block 4.8.3 — Historical filings without a primary filename

Only in historical submissions, map an explicit empty `primaryDocument` string
to `None` for supported forms. Keep the filing in filtered, paginated results.
Missing columns, nulls and unsafe names still invalidate the response. Recent
submissions continue to require a valid filename.

Derive `SecFiling.is_selectable` from the presence of the filename. Disable
expansion for unavailable filings. The service rejects both index listing and
document selection with `SecSelectionError` before requesting the index.
The HTTP adapter also refuses to build an index path for such filings.
Individual document eligibility still requires separate index validation.
See the [history tests](../backend/tests/unit/test_sec_history.py) and
[service tests](../backend/tests/unit/test_sec_filing_service.py).

### Block 4.8.4 — Joint filings and archive directories

Request the index under the issuer CIK verified through submissions. Require all
linked rows of the Document Format Files table, including excluded graphics, to
agree on one canonical archive directory and accession. If its CIK differs from
the issuer, verify both against explicit `(Filer)` company headers on the same
page. The displayed CIK must match the EDGAR company link. Other roles and
unrelated links cannot establish membership. Fail before returning any documents
if verification fails.

Keep the requested issuer in `SecFilingDocument.cik`. The normalized
`archive_cik` is server-derived path metadata, excluded from caller selections
and document identity. Never follow index links. Revalidate the index when
resolving a selection. Step 5 must construct the original path from verified
metadata. The discovery tests do not establish original download availability.

### Block 4.9.1 — Bounded slot waits

One Redis Lua script reserves the existing shared key with `SET NX PX` or
returns its remaining lifetime via `PTTL`. Only a successful reservation returns
zero. Round an occupied key with zero milliseconds left up to one millisecond.
Reject missing expiries, invalid replies and Redis errors before opening HTTPS.

For a remaining lifetime of 1–201 ms, sleep for that interval and retry admission
within the original request deadline. Recheck the JSON cache first. Slot waits
consume no transport retries, even when retries are disabled. Bound contention
to one second per HTTP attempt, including repeated losses to other callers.
Report longer shared pauses immediately as `SecRateLimitedError`. A slot wait
that would exhaust the request deadline raises `SecDeadlineError`. Existing
HTTP retry delays and shared backoff extensions still apply.

### Block 4.9.2 — Shared service operation budgets

Each public company or filing service call opens a reader scope with a monotonic
deadline and an HTTP attempt counter. Configure these on `SecClientSettings` via
`operation_timeout_seconds` (default 10, range 1–120) and `max_operation_requests`
(default 20, range 1–100). Independent calls share the Redis pool and admission
key but have separate budgets. Nested scopes on the bound reader reuse its budget.
Direct diagnostic reads retain their individual resource limits and the live
probe's separate run limits.

Submissions, historical files and index verification within a call inherit the
earlier of the operation deadline and each resource deadline. Cache access,
admission, retry delays, transport and local processing count toward elapsed
time. Reject late results, including service-side processing after the final
read. Blocking operations can still delay return.

Charge each admitted HTTP attempt before connecting, including failed connections
and retries. Cache hits remain available within the deadline even after the last
attempt. Fail before reserving another slot on a cache miss. Preserve the final
provider or transport failure and shared backoff without sleeping for an
unavailable retry. See block 4.9.3 for exhaustion and failure handling.
See the [offline budget tests](../backend/tests/unit/test_sec_operation_budget.py).

### Block 4.9.3 — Distinguish operation limits from failures

Only `SecOperationBudgetError` identifies local operation exhaustion. Filing
discovery uses its reason for interruptions covered by block 4.9.4.
Index verification and document resolution must always finish successfully.

| Condition | Error | Operation limit reason |
| --- | --- | --- |
| Shared deadline limits a read or expires during local processing | `SecOperationDeadlineError` | `time_budget` |
| Cache miss requires another HTTP attempt after the last allowed attempt | `SecRequestLimitError` | `request_budget` |
| Individual resource deadline is earlier or tied | `SecDeadlineError` | None |
| HTTP failure, including 403, 404 and 429 | `SecHttpError` with status | None |
| Transport failure, including socket timeout and truncated body | `SecTransportError` | None |
| Shared admission unavailable or blocked | `SecAdmissionError` or `SecRateLimitedError` | None |
| Invalid or conflicting provider metadata | `SecAccessError` | None |

Choose the limiting deadline before starting I/O, even if a blocking call
returns after both deadlines. A known HTTP or transport failure stays visible
when the remaining time cannot accommodate a retry or the retry sleep overruns.
Apply required shared backoff even on the last attempt. A failed Redis gate
still blocks access. Never infer exhaustion from exception text or from the
clock after a provider failure.

### Block 4.9.4 — Replayable filing search continuations

Use `open_sec_filing_service` to share a bounded Redis pool between metadata
reads and the [checkpoint store](../backend/src/investment_research/infrastructure/sec_continuations.py).
Services constructed without a store propagate budget errors. The service has
no website or MCP route yet.

| Page status | Meaning | Next request |
| --- | --- | --- |
| `complete` | All relevant files exhausted | None |
| `more_available` | At least one further match is known | Pass `next_cursor` as `after` |
| `incomplete` | A history read hit the operation budget | Pass only `continuation_cursor` with the same filters and page size |

An incomplete page identifies `time_budget` or `request_budget` and returns
the safe prefix described in block 4.9.5. Never infer completion from item count.
The [scan](../backend/src/investment_research/modules/sec/filings.py) preserves
the original page boundary, first unread file position, up to limit plus one
candidates, and per-accession row digests for conflict detection. On resume,
read submissions under a fresh budget and compare the normalized supported
recent rows and full history manifest with the saved digest. Rebuild paths from
validated metadata. Previously read history bodies are not fetched again.
Changes invisible to the cached manifest cannot be detected until a fresh scan.

The Redis store rotates through eight slots using one fixed counter. Each
checkpoint has a 900-second TTL. The opaque token binds a slot to the digest
of a random nonce and the serialized state. Reads neither consume a token nor
extend its TTL. Overwrite, expiry, invalid tokens or a changed snapshot require
a restart. A changed filter or page size cannot resume the saved search.
Checkpoints grant no document access or import authority. Store no raw provider
responses, workspace records or credentials. Keep tokens out of logs.

Only an interrupted history read can create a checkpoint. Propagate the budget
error if a resumed operation makes no progress. Report storage failure or
oversized state explicitly and never issue a token for an unsuccessful write.
Checkpoint persistence follows the interrupted operation and can add Redis
latency. See the [offline tests](../backend/tests/unit/test_sec_continuations.py)
and the cross-connection expiry check in the isolated queue verifier.

### Block 4.9.5 — Stable partial results

History descriptors are sorted by descending end date. When a history read
hits a local operation limit, the first unread file bounds the latest possible
filing date across all remaining files. Emit only matching candidates strictly
newer than that bound. Hold the entire boundary day because an unseen accession
can precede another filing on that day. This assumes an unchanged, accurate
manifest. Reject inconsistent metadata on discovery.

Append each successful response once. A replay of the same request replaces
that response. Resume with the original page size. The checkpoint retains
only pending candidates (remaining capacity plus one lookahead), digests for
all seen accessions, and the count already emitted in the current page.
Older checkpoints default to zero emitted. The original filter and exclusive
page boundary stay fixed so the history file offset remains valid.

When a full page is safe but no further match is known, return `incomplete`
and continue with fresh page capacity. Completion can then return zero items.
Issue `next_cursor` only after a further match is proven. Compare the concatenated
results with uninterrupted discovery in the
[continuation tests](../backend/tests/unit/test_sec_continuations.py).

### Block 4.9.6 — Integrated search and load checks

The [synthetic load tests](../backend/tests/unit/test_sec_search_load.py) run
through the filing service, HTTP adapter, cache and Redis continuation adapter
with in-memory HTTP responses, a simulated Redis gate and a virtual clock.
The existing backend unit job runs them through `scripts.verify_backend`.

- Search 73 history files of 2,000 rows each with sparse and absent 10-K
  matches. The 4.6 MB synthetic response fits after projection. Expect one
  recent read, 73 distinct history reads and three continuations across
  operations of 20, 20, 20 and 14 HTTP attempts. A warm filter change needs
  zero requests. After 15 minutes only recent metadata needs refreshing.
  Check all HTTP targets, per-operation limits, rolling admission spacing and
  ordered results. These are deterministic checks, not network latency estimates.
- Exhaust the time budget during a slot wait. Resume from the first unread file
  and preserve same-day order. Confirm that a saved search survives a simulated
  Redis outage and provider cooldown while its checkpoint remains available.
- The [isolated queue verifier](../backend/scripts/verify_queue_recovery.py)
  uses two concurrent searches with independent Redis pools, a shared admission
  key and synthetic SEC transport. Each must return its own partial result,
  resume through a new pool and replay the token from cache. The existing CI
  queue-recovery job exercises this path. Run `uv run --locked python -m
  scripts.verify_queue_recovery` from `backend/` with Docker available.
  Require a zero exit status for the entire check.

### Block 4.10 — Compact issuer cache

The [HTTP adapter](../backend/src/investment_research/infrastructure/sec.py)
validates each provider response once. The reader returns typed recent filings
and an ordered manifest, or a batch bound to one exact history descriptor.
The [codec](../backend/src/investment_research/infrastructure/sec_codec.py)
stores versioned UTF-8 JSON with a SHA-256 corruption check. Revalidate cached
records and identity on read. Omit unsupported forms, unused columns, repeated
issuer identifiers and absent optional values. A validated empty batch counts
as a hit. Fetch history lazily and preserve the original order of supported rows.

The [issuer cache](../backend/src/investment_research/infrastructure/sec_issuer_cache.py)
uses 16 Redis hashes and an access counter. Allocate a free slot first, then
replace the least recently used issuer. The payload budget includes the encoded
recent field, the manifest lookup string and all encoded history fields.
A history write that would overflow the budget leaves existing fields intact.
Recent metadata takes priority on refresh. Old v1 submission slots are ignored
and can occupy additional memory until their original 15-minute expiry.

- Each successful recent publication assigns a new generation. Atomic Lua
  checks the generation observed before HTTP and merges history fields without
  replacing unrelated entries. A lost race cannot invalidate the caller's
  already validated response. No network request holds a cache lock.
- Redis field expiry keeps each lifetime independent. A hit never renews it.
  Require a fresh recent field and matching generation to use history. Retain
  unexpired fields across refresh only for identical CIK, file number, start,
  end and count. Drop removed or changed descriptors. This comparison cannot
  detect corrections within an unchanged descriptor until field expiry.
- The continuation digest covers normalized 10-K, 10-Q, 8-K, 20-F and 6-K
  rows followed by the full sorted manifest. Hash each typed JSON record with
  a trailing newline. Exclude generation, provider padding and unsupported
  forms. A new 424B2 alone does not invalidate a checkpoint. The independent
  15-minute checkpoint lifetime still applies.
- The offline load suite crosses recent expiry during a continuation.
  The isolated queue verifier exercises real Redis field expiry, concurrent
  merges, stale writers, descriptor changes, aggregate overflow and eviction.
  Run both checks from block 4.9.6. Live diagnostics remain opt-in.

### Block 4.11 — Verify selected documents once per filing

`SecFilingService.resolve_documents` accepts a nonempty tuple of document
selections. Group by issuer CIK and accession, requiring a single filing date
per group. Reject duplicate sequences or filenames within a group before any
provider access. Keep joint filers separate even when their archive paths match.

Use one operation budget for the entire confirmation. Recheck each filing
against submissions and overlapping history, then read one fresh index for
that group. Match each selectable row by sequence, filename and type. Return
verified metadata in caller order, including for interleaved selections.
Never reuse the browsing index or retain an index across calls. Transport
retries remain subject to the existing budget.

Reject the entire selection on a missing or unsupported document. Propagate
provider, integrity and budget errors without returning partial results or
issuing a continuation. This read-only check neither downloads originals
nor authorizes import. Step 5 owns workspace and capture decisions.

The [service tests](../backend/tests/unit/test_sec_filing_service.py) cover
duplicates, ordering and changes between confirmations. The [adapter
tests](../backend/tests/unit/test_sec_discovery.py) verify the exact requests
for two historical 6-K exhibits and a recent 10-Q under one shared budget.

### Block 4.12 — Live metadata comparison

The opt-in probe completed 20 cases in 20 requests with no warnings or
failures, versus four failures and one warning in the first run. NVIDIA and
Eversource history, both joint 10-K controls and the JPMorgan cache check
passed. All 11 cacheable cases hit on reread. Total elapsed time fell from
11.14 to 4.83 seconds and recorded waits from 6.01 to 1.00 seconds. These
are sample observations. HTTP latency varied between runs.

The live sample included two of JPMorgan's 73 history files. Full traversal
and multi-selection used synthetic transport. Neither run tested downloads.

### Block 4.13 — Proposed manual import execution

[ADR-0022](adr/0022-sec-import-execution.md) defines the proposed boundary
between synchronous discovery and durable import. The Step 1 diagram shows
the target workflow. Step 5 must verify the ADR's failure and recovery cases
before enabling imports. Keep the synchronous block 4.11 contract unchanged.
Invoke it separately per filing in the worker. A failed filing leaves
successful siblings intact.

Confirm the proposed count limit and set the remaining resource bounds before
runtime activation.

### Block 4.14 — Proposed SEC document identity

[ADR-0023](adr/0023-sec-document-identity.md) defines source reuse and the
Step 5 concurrency and deletion checks. Preserve separate issuer verification
for joint filings. After verification, use the workspace, accession and exact
filename to identify one retained SEC source. Different exhibits retain their
own originals. Existing captures keep their actual processing state.

Both stored live samples yielded 29 matching index entries under the two
issuer CIKs for the joint Eversource filing. This verifies index agreement
only. Test capture and reuse with synthetic originals in Step 5. Amendments
remain excluded. Block 4.15 covers HTML isolation.

### Block 4.15 — Proposed isolation and citation boundary for SEC HTML

[ADR-0024](adr/0024-sec-html-isolation.md) defines the proposed staged
extension. Discovery can identify HTML candidates while import is disabled.
Show availability separately and enforce it server-side. Step 5 verifies
capture with synthetic PDFs. Report unavailable formats per item before downloading
originals. Steps 6 and 7 must pass the isolation and citation checks before
HTML activation. The existing PDF and pasted-text security policy remains
in force until the extension is approved and verified.

```mermaid
flowchart TD
    A[Verified SEC selection] --> B{Format enabled?}
    B -->|No| C[Report unavailable for this item]
    B -->|Yes| D[Worker downloads bounded original]
    D -->|PDF| E[Existing PDF pipeline]
    D -->|SEC HTML| F[Validate staged transfer and proposed original in isolation]
    F -->|Rejected| G[Discard staging and report safe error]
    F -->|Valid| H[Capture one immutable original and both fingerprints]
    H --> I[Worker sends verified bytes to isolated parser]
    I --> J[Worker validates block verification bindings and coverage]
    J --> K[Persist versioned blocks and evidence locations]
    K --> L[Authorized API and inert citation viewer]
```

### Block 4.16 — Format strategy and live acceptance

The nine index pages from block 4.12 contained 97 primary and exhibit rows
linking to HTML and zero PDF links. The 29 entries of the joint ES/CLP 10-K
appear twice. This is a sample of index entries, not a count of distinct
originals or a claim about all EDGAR filings. Both planned walkthroughs
require HTML. Prioritize HTML for SEC acceptance and retain PDF support.
No live PDF candidate is required.

| Stage | Planned verification | Pass condition |
| --- | --- | --- |
| 5.5 | Shared bounded transport for verified PDF and HTML targets | Apply the same target validation, admission, byte limits, deadlines, retry accounting and cleanup. Separate transfer from format approval. |
| 5.12 | Offline integration with synthetic originals and real local infrastructure | Exercise PDF capture, provenance, retries, deduplication and deletion. In a mixed selection verify that disabled HTML causes zero original requests and no capture for that item. Test diagnostic HTML transfer, failures and cleanup with simulated HTTP. |
| 5.13 | Separate opt-in HTML download diagnostic | Revalidate a 10-Q primary and a 6-K EX-99.2 through current submissions and indexes. Record status, byte counts, declared media type and elapsed time. Discard bodies under ADR-0024. Never count this as an import. |
| 6 | First isolated live HTML import after synthetic parser and confinement checks | Revalidate and fetch the approved selection afresh. Verify separate transfer and original digests, provenance, retry reuse, verified narrative text and partial coverage. Confirm the exhibit selection captures no cover or sibling. Destroy isolated test state. |
| 7 | Research, citations and release decision | Verify exact passages, saved citation replay, exclusion of ambiguous attributions, safe display, workspace isolation and deletion. Require the security and activation gates in ADR-0024 before enabling product HTML imports. |

Target one Nebius 6-K EX-99.2 for the first isolated text import. Resolve
identifiers from verified metadata. If unavailable, record the reason and
require approval before changing the selection. Keep the existing
metadata-only probe unchanged. Each live stage requires separate explicit
approval and bounded opt-in execution outside CI. Record a skipped live
check as pending. Report deterministic results independently. No paid
provider calls are part of the transfer or isolated capture checks.

## Step 5 — Manual import

### Blocks 5.1 and 5.2 — Confirmation contracts and PostgreSQL state

[ADR-0022](./adr/0022-sec-import-execution.md) defines the ordered confirmation,
limits and derived status. [Migration 0031](../backend/migrations/versions/0031_sec_imports.py)
adds the [SEC mappings](../backend/src/investment_research/modules/sec/persistence.py)
without modifying archived documents.

- A job owns the scoped request UUID, fingerprint and cumulative byte budget.
  One filing per job, issuer and accession carries a generation and lease.
  Items retain their original positions, attempt counts, reservations and outcomes.
- The [source key](./adr/0023-sec-document-identity.md) identifies either a
  fenced claim owned by a filing or an exact scoped document version. Archive
  CIK and index size describe the source. Actual size and digest stay on the
  original artifact.
- A successful item references a verified issuer link for that source and
  version. Joint filers can share a version after independent verification.
  Filing date, report date and acceptance time remain issuer-specific.

The [PostgreSQL tests](../backend/tests/integration/test_sec_import_migration_postgresql.py)
cover archive preservation, rollback protection, workspace boundaries, budget
constraints and joint filers. Downgrade requires empty jobs and sources.

### Block 5.3 — Atomic confirmation and replay

The internal [confirmation service](../backend/src/investment_research/modules/sec/confirmation.py)
takes a trusted workspace context and a validated request. Import sequences
must fit a signed 64-bit integer. The [PostgreSQL adapter](../backend/src/investment_research/infrastructure/database/sec_admission.py)
serializes admission per workspace with a transaction-scoped advisory lock.
Under READ COMMITTED, a separate lookup after lock acquisition observes the
preceding admission. Manual recovery takes the same lock.

1. Look up the request UUID in the workspace. Return the original import ID
   for an identical fingerprint even at capacity. Reject changed selections.
2. Count distinct jobs with pending, running or deferred items. Reject a third
   open job without consuming the request UUID.
3. Insert the job, one filing per issuer and accession, and all pending items
   in request order. Return the ID only after commit. Retry an uncertain
   confirmation with the same UUID and ordered selection.

[Unit tests](../backend/tests/unit/test_sec_confirmation.py) cover decision order,
commit failure and sequence limits. [Integration tests](../backend/tests/integration/test_sec_confirmation_postgresql.py)
cover concurrency, isolation, grouping, capacity and rollback.
The opt-in HTTP adapter calls this service in block 5.10.

### Block 5.4 — Filing outbox and Celery transport

[Migration 0032](../backend/migrations/versions/0032_sec_outbox.py) extends the
[existing outbox](./adr/0010-transactional-outbox-and-reconciliation.md).
New confirmations atomically stage one `SEC_FILING` event per issuer and
accession. Replay stages nothing. The migration never queues earlier filings
and refuses rollback while SEC delivery history exists.

The optional SEC scan runs after purge and processing in the shared bounded
drain. It locks the latest due event and matching unleased filing with pending
items. Publication uses the existing broker deadline outside the transaction.
The [message](../backend/src/investment_research/modules/delivery/contracts.py)
carries only `sec-filing.v1`, workspace ID, filing ID and one-based generation.
The first outbox generation is zero. After the unstarted grace period, a lost
publication can advance the filing fence and create a successor atomically.
Exhaustion blocks delivery. Publication never increments item attempts.

Block 5.8 pairs the optional delivery scan with the
[task adapter](../backend/src/investment_research/infrastructure/queue/sec_tasks.py).
Default deployments keep both disabled pending integration checks and activation.
[PostgreSQL coverage](../backend/tests/integration/test_sec_confirmation_postgresql.py)
uses simulated publication. Live SEC access is unnecessary.

### Block 5.5 — Bounded original transfers

The [downloader](../backend/src/investment_research/infrastructure/sec_download.py)
takes a freshly resolved document from the filing service. It checks consistency
and builds a fixed HTTPS archive path from the verified archive CIK, undashed
accession and exact filename. These checks cannot replace fresh issuer and
index verification. Never construct resolver results from an API or broker payload.

Each attempt shares the metadata client's Redis admission, cooldown and retry
policy. The download has its own 30-second monotonic limit, shortened by the
worker deadline. The blocking I/O limitations in block 2.3 still apply.
The [reservation](../backend/src/investment_research/modules/sec/downloads.py)
must fit both configured size limits and the job's remaining allowance.
Settle cumulative body bytes across attempts even on failure. Block 5.6 reserves the
allowance and settles failed or abandoned transfers. Block 5.7 settles successful
transfers in the archive transaction.

- Reject redirects, ambiguous framing, unexpected media or encoding, and
  empty, incomplete or inconsistent originals. Check declared and index sizes
  when present. Never read beyond the reservation. If the last allowed byte
  arrives without a confirmed end of body, reject the ambiguous transfer.
- Stage PDF bytes in a private temporary file. Rewind after checking the
  archive signature and expose the digest and byte count inside the context.
  Closing the context discards the file. The isolated parser remains responsible
  for document structure.
- Product HTML fails before admission. Only the separate diagnostic can
  consume verified HTML. Discard each block and return transport metrics
  without parsing or retaining content. No live command is enabled here.

[Offline tests](../backend/tests/unit/test_sec_download.py) simulate HTTP,
Redis and elapsed time. See block 5.13 for the opt-in diagnostic.

### Block 5.6 — Source reservation and reuse

The [reservation service](../backend/src/investment_research/infrastructure/database/sec_sources.py)
requires a trusted workspace, live filing lease, running item and fresh
resolver result matching the confirmed selection. A short transaction-scoped
advisory lock serializes source changes within one workspace, including
creation of missing keys and takeovers across jobs. No download or provider
call runs under the lock. The key remains the exact workspace, accession
and filename from [ADR-0023](./adr/0023-sec-document-identity.md).

- Reserve a new source and its byte allowance together. The claim expires
  with the filing lease. Recheck both the filing fence and the source token
  and generation in the final transaction. A competing live claim reports
  busy. Scheduling a later attempt belongs to worker execution.
- On a failed transfer charge cumulative bytes once and release unused capacity.
  Charge the whole reservation for unknown consumption. After expiry, the
  next owner can take over with a new token and generation. A renewed filing
  can also settle its abandoned reservation without starting another transfer.
- Reuse an active, current original before allocating bytes. Require compatible
  metadata and a processing record. Atomically link the verified issuer and
  mark its item `ALREADY_PRESENT`. Return the latest processing state separately.
  Never replace a conflicting or pending-deletion source. A metadata-only
  comparison cannot detect changed bytes of equal length.

[Policy tests](../backend/tests/unit/test_sec_sources.py) cover limits,
metadata conflicts, lease checks and settlement. [PostgreSQL tests](../backend/tests/integration/test_sec_sources_postgresql.py)
cover concurrent ownership, workspace isolation, expiry, joint issuers,
deletion and reuse without available download capacity.

### Block 5.7 — Capture one verified PDF in the archive

[SecArchiveCapture](../backend/src/investment_research/infrastructure/database/sec_capture.py)
checks the source claim before network access and caps transfer time by the
remaining lease. It derives the [archive category](development.md#document-categories).
The SEC form and exhibit type remain separate provenance. Filing and acceptance
times never populate unknown publication or availability timestamps.

1. Pass the rewound original to the existing PDF capture service outside the
   database transaction. Compare its validated byte count and SHA-256 with
   the download. Store the immutable original using the archive storage adapter.
2. Within the same PostgreSQL transaction as the document, version, original
   metadata, processing run and processing outbox event, recheck both fences,
   bind the exact version, record the issuer, settle all transferred bytes
   and mark the item `CAPTURED`. Check expiry after flushing. Only dispatch
   after a confirmed commit. Manual captures keep their existing transaction.
3. On an uncertain commit, wait for the source lock in a fresh transaction.
   Match the scoped artifact, active version and source binding before returning
   success. Only compensate an absent object record with a still-owned claim.
   Preserve the object if the outcome remains uncertain. The worker must
   reconcile before retry, and settle failed transfers separately.

[Unit tests](../backend/tests/unit/test_sec_capture.py) use local immutable
storage. [PostgreSQL tests](../backend/tests/integration/test_sec_capture_postgresql.py)
cover atomic binding, joint issuer reuse, stale workers, rollback after binding
and lost acknowledgements. Block 5.11 integrates purge.
HTML remains disabled for capture under ADR-0024.

### Block 5.8 — Execute and resume confirmed filings

The internal M1 worker accepts explicit `SecWorkerOptions` containing client
settings and the upload limit. Worker construction shares the
Redis admission gate across metadata and transfers and reuses the archive
dispatcher. No environment switch or public route is enabled.
The normal worker does not claim SEC work. Keep live execution disabled until
deletion safety and the later acceptance gates are verified.

1. [Claim the current delivery](../backend/src/investment_research/infrastructure/database/sec_execution.py)
   in the trusted workspace. Require a claimed or published event, matching
   filing generation, no existing lease and due items. Start the first attempt
   before metadata I/O. Use a 180-second lease and Celery soft and hard limits
   of 150 and 170 seconds. Never hold a transaction across provider calls.
2. [Resolve the due selection once](../backend/src/investment_research/modules/sec/execution.py).
   A group verification failure settles those positions together. For each
   verified PDF reserve or reuse the source and checkpoint independently.
   Reject HTML before reserving bytes. Yield before starting another item
   when less than one download budget plus 15 seconds remains.
3. Persist transient failures with a due time and stop further downloads on
   shared access failures. Allow up to three automatic attempts per position.
   Commit a successor with the lease release when work remains. The next
   execution revalidates only due positions. Never reset item attempts on
   broker redelivery. A stale task cannot finalize a newer generation.
4. The delivery scan recovers at most one expired filing per claim. Charge
   abandoned reservations in full and retain committed bindings. Uncertain
   failures leave the lease for repair. Exhausted delivery marks open positions
   failed even when the worker never started.

[Migration 0033](../backend/migrations/versions/0033_sec_execution.py) records
the start of each delivery sequence. Each execution allows three publication
generations. Only SEC permits up to 1,200 generations per filing (100 positions,
three automatic attempts plus one reserved for manual recovery, three deliveries
each). Rollback refuses
active leases or incompatible continuation state.

[Unit coverage](../backend/tests/unit/test_sec_execution.py) and
[PostgreSQL scenarios](../backend/tests/integration/test_sec_execution_postgresql.py)
use synthetic data, including duplicate delivery, cooldown, exhaustion,
abandoned reservations and independent checkpoints.

### Block 5.9 — Read import progress and retry selected failures

The internal [status service](../backend/src/investment_research/modules/sec/import_status.py)
takes a trusted workspace and import UUID. Missing and foreign jobs have the
same outcome. The [PostgreSQL adapter](../backend/src/investment_research/infrastructure/database/sec_status.py)
uses one read statement to return positions in confirmation order, attempt
counts, safe errors, automatic retry times and manual eligibility. Derive
totals and overall state from those items. Polling does not enqueue work.

For captured and reused items, show the current processing state of the
exact active version separately. Processing failure does not invalidate
capture or enable another download. Suppress identifiers and return
`SOURCE_UNAVAILABLE` for inactive bindings. This read guard does not replace
the permanent cleanup in block 5.11.

- Accept 1–100 distinct zero-based positions. Retry only `FAILED` items
  with `ATTEMPTS_EXHAUSTED` in an unleased filing with no open items.
  Successful, permanently failed and automatically deferred positions
  cannot be restarted. Reject invalid selections atomically.
- Serialize with confirmation, lock the job's filings in stable order,
  recheck eligibility and enforce the two-job limit when reopening a job.
  A job already open through another filing retains its place. The status
  flag describes item eligibility. Workspace capacity is checked on submission.
- Consume one manual allowance per selected item and stage one successor per
  affected filing in the same transaction. Keep the original confirmation,
  attempts and cumulative byte charges. Replayed positions with a consumed
  allowance do nothing. Even if broker delivery failed before any worker
  attempt, manual recovery authorizes just one execution.

[Unit tests](../backend/tests/unit/test_sec_import_status.py) cover selection
validation, snapshots and replay. [PostgreSQL tests](../backend/tests/integration/test_sec_import_status_postgresql.py)
cover concurrency, isolation, recovery and rollback. The
[capture tests](../backend/tests/integration/test_sec_capture_postgresql.py)
check processing status for both new and reused originals.
The internal HTTP adapter follows below. Website controls remain pending.

### Block 5.10 — Opt-in FastAPI routes

[SEC routes](../backend/src/investment_research/api/routes/sec.py) are registered
only when the M1 application factory receives explicit `sec` client settings.
The normal application and OpenAPI schema omit the routes. No environment
switch enables them. Register the corresponding worker before operational
use. Purge verification and format activation remain prerequisites.

All paths below use `/api/v1/sec`. The server resolves the workspace. Send
POST inputs as `application/json` objects without query parameters. Responses
use `Cache-Control: private, no-store`. Discovery uses POST to keep search
terms and continuation tokens out of URLs. Only confirmation and explicit
recovery can enqueue work.

| Method and path | Request and result |
| --- | --- |
| GET `/limits` | Read the maximum item count, manifest bytes and enabled formats. |
| POST `/companies/search` | Send `term` and optional `limit` for ranked public issuers. |
| POST `/companies/resolve` | Use the same input for exact resolution, ambiguity or no match. |
| POST `/filings/search` | Send CIK, optional forms, inclusive filing dates, limit and at most one cursor. Preserve paging semantics and the original filters when resuming. |
| POST `/filings/documents` | Send CIK, accession number and filing date. Return index rows with primary and importable flags. HTML remains visible but disabled. |
| POST `/imports` | Send a request UUID and ordered selections. Return HTTP 202 with `import_id` after commit or identical replay. |
| GET `/imports` | Rediscover up to 20 workspace imports, open jobs first. See [8.5](#85--recoverable-import-status). |
| GET `/imports/{import_id}` | Return original positions, safe labels, counts, overall status, retry eligibility and separate processing states. |
| POST `/imports/{import_id}/retry` | Send explicit zero-based `positions`. Return HTTP 202 with the same import ID on acceptance or replay. |

The middleware enforces 128 KiB for the manifest, including streamed bodies.
The [HTTP models](../backend/src/investment_research/api/sec_contracts.py)
preserve strict JSON validation. Submit only selection fields from the index
and parent filing. A discovery hint never authorizes transfer. The worker
revalidates selections and rejects unsupported formats before download.

Return 404 for foreign or missing imports, 409 for conflicting confirmation,
ineligible recovery or stale continuation, 429 for capacity or throttling and
503 for unavailable dependencies. Errors use the existing safe envelope.
After an uncertain confirmation retry the same UUID and ordered selection.

[HTTP tests](../backend/tests/unit/test_sec_routes.py) exercise the routes
offline. The [PostgreSQL test](../backend/tests/integration/test_sec_routes_postgresql.py)
uses application startup, real scoped admission, polling and recovery without
contacting EDGAR or publishing to a broker.

### Block 5.11 — Permanent deletion and SEC replay protection

[Migration 0034](../backend/migrations/versions/0034_sec_purge.py) adds
workspace-scoped used request keys under [ADR-0021](adr/0021-content-free-capture-replay-retention.md).
The operation is identified by the table. Each marker stores only the workspace
UUID, request UUID and UTC purge time. Downgrade refuses to erase these keys
or detach surviving work from its protection.

1. Serialize deletion admission with confirmation and recovery. Once the
   document is pending, reject new confirmations for its exact accession and
   filename across all issuers. The existing active-version guard also blocks
   reuse. Leave the binding in place through external cleanup and retries.
2. [Finalize deletion](../backend/src/investment_research/infrastructure/database/document_deletion.py)
   under admission and source locks before locking the pending document and
   its receipt. [Remove SEC dependencies](../backend/src/investment_research/infrastructure/database/sec_purge.py)
   in the same transaction as the version and receipt. Include unresolved
   selections of the same key. Cancel and detach delivery events for empty
   filings. Preserve unrelated transfers and resume remaining work when a
   removed position held the lease. Remove issuer links and source bindings.
3. Retire every affected confirmation key and erase its fingerprint. Delete
   empty jobs. A mixed job retains its import ID, byte accounting and remaining
   items with their original positions. Counts cover only surviving positions.
   Use the explicit position for retry, never the displayed array index.
4. A retired request key returns HTTP 409 even with different selections.
   An empty purged job returns 404. After completion a new request UUID can
   intentionally import the same source through normal admission. Replaying
   the old purge cannot affect a newly captured document.

[PostgreSQL deletion tests](../backend/tests/integration/test_sec_purge_postgresql.py)
cover joint issuers, delayed delivery, rollback, scoped replay, partial jobs
and fresh capture. [Migration tests](../backend/tests/integration/test_sec_import_migration_postgresql.py)
cover schema and downgrade protection. Block 5.12 exercises the full local
runtime before any separate live diagnostic.

### Block 5.12 — Offline SEC runtime verification

Run the existing CI commands from `backend/` with Docker available.

1. `uv run --locked python -m scripts.verify_postgres` includes the
   [30-filing scenario](../backend/tests/integration/test_sec_execution_postgresql.py).
   Submit 60 interleaved exhibits, deliver every job twice, and expect a single
   submissions fetch and one index fetch per filing. A simulated missing index
   affects two positions only. The other exhibits are disabled HTML. No original
   should be requested. This case uses a simulated broker and Redis admission.
2. `uv run --locked python -m scripts.verify_queue_recovery` runs the
   [SEC probe](../backend/scripts/sec_import_probe.py) after the M1 HTTP outage
   check. Stop the disposable scheduler and default consumer first. A one-off
   worker container runs a loopback FastAPI server and an embedded solo Celery
   worker on the real Redis broker. The SEC HTTPS connection accepts only
   synthetic metadata and the repository PDF. Use an isolated Redis admission
   key to avoid the earlier cooldown test. Keep PostgreSQL, SeaweedFS, parser,
   outbox delivery and credential-free M1 indexing in the path.
3. Require a partial result for a 6-K HTML primary and PDF exhibit. Verify zero
   HTML transfer, one PDF retry following HTTP 503, exact original bytes, issuer
   provenance, a single searchable processing run, reuse without redownload,
   removal from storage, and rejected replay of both retired keys. Require
   `SEC offline import, retry, deduplication and purge verified.` and a successful
   command exit including Compose cleanup.

The [separate diagnostic tests](../backend/tests/unit/test_sec_import_probe.py)
use synthetic HTTP and simulated admission without storage or archive access.
Check metrics, invalid media and length, redirect rejection, response closure
and absence of staged HTML. The live diagnostic remains a separate opt-in
step. Keep both production SEC entry points disabled.

### Block 5.13 — Discard-only SEC HTML transfer

The [transfer CLI](../backend/scripts/verify_sec_transfer.py) runs in a
[separate Compose profile](../compose.sec-transfer.yaml) with the same contact
and Redis prerequisites as block 4.8.1. It has no archive credentials or
writable results mount. The metadata-only probe remains independent.

From the repository root, check startup with `--help`. Only after explicit
approval for external SEC traffic, replace `--help` with `--live` outside CI.

```sh
docker compose -f compose.yaml -f compose.sec-transfer.yaml --profile sec-transfer run --rm --build sec-transfer --help
```

Bypass the issuer cache and keep shared Redis admission. For each issuer,
read recent submissions and check up to three matching indexes, newest first.
Prefer Nebius accession `0001104659-26-126238` if still listed. Skip missing
or ambiguous HTML matches and report the reason. Require one NVIDIA 10-Q
primary and one Nebius 6-K EX-99.2. Never substitute the filing cover for
an exhibit. If no candidate qualifies, leave verification pending.

Allow at most ten HTTP requests total without retries, 20 MiB per original
and a 40-second deadline per case including metadata (normal shorter client
deadlines still apply). Stop on HTTP 403/429 or admission failure. Discard
all original bytes. Compare the JSON lines on stdout with the expected cases.
Require two `ok` results with HTTP 200, validated `text/html`, positive byte
counts matching any index size, transfer timing and exit code 0. Exit code 1
indicates failed or pending cases and 2 indicates a stopped or refused run.
This proves transport only. Repeat verification before capture in Step 6.

[Offline CLI tests](../backend/tests/unit/test_sec_transfer_probe.py) use
synthetic HTTPS responses and simulated Redis admission. The first strict
live run failed both index size checks. See the follow-up below.

### Block 5.13.1 — Investigate the HTML size discrepancy

The initial run received 1,665,719 bytes for NVIDIA accession
`0001045810-26-000101` sequence 1 (index 1,665,600) and 1,768,226 for Nebius
`0001104659-26-126238` sequence 3 (index 1,768,107). Both deltas were +119.
This run did not measure the suffix. To repeat the subsequent investigation
with separate approval, run from the repository root:

```sh
docker compose -f compose.yaml -f compose.sec-transfer.yaml --profile sec-transfer run --rm --build sec-transfer --live --inspect-size
```

Check accession and sequence before comparing runs. The diagnostic prefers
the original cases while available in recent submissions. Require an index
size, keep HTTP framing and byte limits, and measure the actual body separately.
Report the presence of `X-Akamai-Transformed` as a clue only. Count literal
case-insensitive script starts across the stream. Inspect only the last 4 KiB
for an empty script with a restricted root-relative path just before the
closing body and HTML tags, optionally followed by SEC closing wrappers.
Preserve whitespace after the script in the calculated size.

- `explained` requires exactly one marker and an exact size match after
  subtracting only the matched element. No bytes are rewritten.
- `ok` indicates an exact raw match with no script marker.
- `unexplained` means an unmatched delta or an ambiguous script signal.
  It fails the diagnostic. The original strict mode remains unchanged.

#### Live results for the same accessions and sequences

Both cases returned HTTP 200 with validated `text/html` and status
`explained` in the follow-up. Both responses included `X-Akamai-Transformed`,
one script marker and a matching 105-byte empty script immediately before
the closing body tag, with zero intervening whitespace bytes.

| Case | Index bytes | Received bytes | Delta | Adjusted bytes | Transfer (ms) | Total (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| NVIDIA 10-Q primary | 1,665,600 | 1,665,705 | +105 | 1,665,600 | 357.124 | 628.843 |
| Nebius 6-K EX-99.2 | 1,768,107 | 1,768,212 | +105 | 1,768,107 | 397.016 | 654.879 |

The measured script length accounts for each follow-up delta. The change
from +119 to +105 rules out a fixed adjustment for these samples. The header
alone does not identify who inserted the script. Equal adjusted lengths do
not prove byte identity with the published filing. Both runs discarded the
bodies. Strict validation remains unchanged and HTML imports remain disabled.

### Block 5.13.2 — Compare the published document bytes

The [transfer CLI](../backend/scripts/verify_sec_transfer.py) offers a separate
diagnostic for the two accessions and sequences above. Require fresh recent
submissions and an unambiguous index match. If unavailable, report `pending`
without substituting another filing. After separate live approval, run:

```sh
docker compose -f compose.yaml -f compose.sec-transfer.yaml --profile sec-transfer run --rm --build sec-transfer --live --compare-submission
```

Allow at most eight requests per run without retries. For each case allow
70 seconds including metadata and two independent 20 MiB body limits.
Retain the shared admission gate, shorter per-request deadlines, HTTP framing
checks and CI exclusion. The comparison streams bytes without staging.

1. Hash the raw HTML response. For the adjusted hash omit only the unique
   terminal script identified in block 5.13.1 if this yields the exact index
   size. Preserve whitespace. Accept unchanged bytes at the index size when
   no script marker is present. Stop that case on any unexplained difference.
2. Derive the complete `<accession>.txt` path from the verified archive
   directory. Require plain text. The [envelope reader](../backend/src/investment_research/infrastructure/sec_submission_probe.py)
   checks accession, sequence, filename and type. Hash the unique complete
   `<DOCUMENT>` block including wrapper lines and original line endings.
   Read through the closing submission marker to detect ambiguous matches.
3. If standalone XBRL wrapper lines immediately enclose the TEXT payload,
   additionally fingerprint the bytes between those lines without trimming.
   Require two `matched` reports and exit code 0. Check `adjusted_sha256`
   against `document_sha256` for `match_scope=document` or `xbrl_sha256`
   for `match_scope=xbrl_payload`. Require the matching size to equal the index.
   A `mismatch` or malformed envelope blocks acceptance. Do not retry with
   looser whitespace rules or overwrite an archived source.

[Synthetic tests](../backend/tests/unit/test_sec_submission_probe.py) cover
split reads, equal-length changes, incorrect identities, duplicate matches,
truncation and invalid media. This diagnostic
does not enable product HTML imports or establish a general normalization rule.

The first live comparison excluded a 105-byte script in each case. Nebius
matched the entire 1,768,107-byte document block by size and SHA-256. NVIDIA
returned 1,665,600 adjusted bytes versus 1,665,722 in the full block and
different hashes. The NVIDIA index marks the primary as iXBRL.

The repeat live comparison reported `matched` for both pinned selections.
Each adjusted stream excluded one 105-byte script and matched the index size
and the SHA-256 of the indicated portion of the complete submission.

| Selection | Direct bytes | Full document bytes | Matching scope | Matched bytes |
| --- | ---: | ---: | --- | ---: |
| NVIDIA 10-Q, sequence 1 | 1,665,705 | 1,665,722 | `xbrl_payload` | 1,665,600 |
| Nebius 6-K EX-99.2, sequence 3 | 1,768,212 | 1,768,107 | `document` | 1,768,107 |

For NVIDIA the 122 additional bytes belong to the surrounding document
and XBRL framing. For Nebius the entire document block matched. Identify
framing structurally, never by a fixed offset. These results apply to the
two measured samples only.

### Block 5.13.3 — HTML validation and original retention

This block defines the Step 6 contract. The
[capture policy](adr/0024-sec-html-isolation.md#sec-html-capture-policy)
governs the exact bytes, exclusions and provenance. The
[source identity rules](adr/0023-sec-document-identity.md#html-transfer-differences-and-recovery)
govern reuse and conflicts. Keep HTML disabled in the product. The complete
submission comparison remains an explicit diagnostic outside the import path.

Use the following acceptance cases when implementing Step 6:

| Case | Expected result |
| --- | --- |
| Valid unchanged HTML with a positive matching index size | Store the exact bytes once. Transfer and original fingerprints agree. |
| Same document, different valid delivery scripts | Validate each attempted transfer. Store only the admitted original. Verify the exclusion range, equal original hashes, stable source identity and single processing run. |
| A matching byte pattern in a comment, extra scripts, a viewer script, unsupported path, unrelated edit causing a residual size delta or missing index size | Reject the item before capture. Do not fetch a fallback or block unrelated items. |
| Original fits the allowance but the transfer exceeds it | Stop at the transfer limit. Check failed-attempt settlement and remaining job capacity. |
| Recovery after uncertain commit, changed original of equal length or incompatible policy | Reconcile before retry. Preserve first-capture metadata and citations. Verify conflict or review handling as applicable. |
| Reprocessing and deletion | Replay mappings from stored original bytes, then verify removal of scoped fingerprints, ranges and stored objects. |

Before any Step 6 live import, verify the migration and atomic capture of both
fingerprints, parser confinement and source-range validation with synthetic
inputs. Retain the Step 7 activation gate. This decision adds no production
download, schema change, parser or website behavior.

## Step 6 — HTML text

The [current extraction contract](#blocks-6266--text-import-behind-the-activation-gate)
uses versioned text and character positions. The following measurements
explain the scope and the choice of extractor. The retired prototypes and
their commands are excluded from the runtime and verification suite.

### Historical evaluation of HTML extraction (6.1)

**Table interpretation (6.1.2–28).** The strict HTMLParser prototype
could not reliably bind values to units and reporting periods. The final
review run measured the following before the text-only decision.

| Review measurement | NVIDIA | Nebius | IREN |
| --- | ---: | ---: | ---: |
| Strict result | 15 | 2 | partial, whitespace only |
| Review result | 10 | replayed | replayed |
| Nonempty review runs | unavailable | 4,022 | 178 |
| Trimmed characters | unavailable | 128,998 | 28,780 |
| Withheld characters | unavailable | 1,182 | 0 |
| Rectangular grids | unavailable | 84 | 0 |
| Structurally excluded grids | unavailable | 60 | 0 |
| Grids with two distinct recognized periods in one row | unavailable | 3 | 0 |
| Grids with a recognized unit in the first cell | unavailable | 0 | 0 |
| Mapped values | unavailable | 0 | 0 |

NVIDIA failed before replay with an unclassified error. Neither a count of
zero recognized units nor an unavailable value describes the filing itself.
Table interpretation and the visual verification of image-only information
were deferred. No diagnostic output was accepted as archive evidence.

**Block verification (6.1.29–33).** The B+ experiment required independent
verification of each enclosing element’s byte range and normalized text.
Two synthetic fixtures passed with ten expected blocks and seven expected
exclusions. The paired comparison with offline Chromium 153.0.8010.12
then measured matched non-whitespace characters over reference totals.

| Case | Transfer bytes | v1 narrative | v2 narrative | v2 table | v1 / v2 ms |
| --- | ---: | --- | --- | --- | --- |
| NBIS EX-99.2 | 1,768,222 | rejected, 0/83,138 | completed, 0/83,138 | 0/29,608 | 3 / 257 |
| IREN EX-99.1 | 33,639 | rejected, 0/24,241 | rejected, 0/24,241 | no table text | 1 / 2 |

- NBIS original SHA-256: `87e07d7f8ec57220e55576f7daefb25be28f81e49efdf353167051f81caa3f25`.
- IREN original SHA-256: `caa893f30fdc2703ee416e8dab666c0bbe945b60cd5c7f9d7f45dff2875d311b`.

The NVIDIA input guard stopped the comparison before rendering. Its
coverage was unknown. Neither policy reached the 95% narrative target on
the completed cases. Neither produced extra passages. The diagnostics
could not identify the individual rejection reasons. The experiment
stopped after one allowlist revision. The replacement records exclusion
reasons and validates citations against an immutable extraction.

### Annual filing capacity (6.1.33)

The [size sample](../backend/scripts/sec_annual.py) used a cutoff of
2026-12-20T01:53:24.360410Z. Primary sequences were all 1. XOM and WMT
required a separate metadata projection after full index rejection.
That projection cannot authorize downloads.

| Symbol | CIK | Form | Accepted UTC | Accession | Primary | Index bytes |
| --- | --- | --- | --- | --- | --- | ---: |
| JPM | 0000019617 | 10-K | 2026-02-13T21:20:00Z | 0001628280-26-008131 | jpm-20251231.htm | 12927325 |
| BAC | 0000070858 | 10-K | 2026-02-25T22:01:44Z | 0000070858-26-000157 | bac-20251231.htm | 12819060 |
| C | 0000831001 | 10-K | 2026-02-20T22:06:54Z | 0000831001-26-000011 | c-20251231.htm | 16150764 |
| GS | 0000886982 | 10-K | 2026-02-25T22:22:27Z | 0000886982-26-000091 | gs-20251231.htm | 9611165 |
| BRK | 0001067983 | 10-K | 2026-03-02T11:02:28Z | 0001193125-26-083899 | brka-20251231.htm | 10396820 |
| MET | 0001099219 | 10-K | 2026-02-19T21:34:30Z | 0001099219-26-000013 | met-20251231.htm | 13958657 |
| AIG | 0000005272 | 10-K | 2026-02-12T16:44:59Z | 0000005272-26-000023 | aig-20251231.htm | 9811602 |
| ASML | 0000937966 | 20-F | 2026-02-25T11:06:02Z | 0001628280-26-011378 | asml-20251231.htm | 24864615 |
| TSM | 0001046179 | 20-F | 2026-04-16T10:05:49Z | 0001628280-26-025362 | tsm-20251231.htm | 10355816 |
| SHEL | 0001306965 | 20-F | 2026-03-12T12:06:26Z | 0001628280-26-017024 | shel-20251231.htm | 10268427 |
| NVDA | 0001045810 | 10-K | 2026-02-25T21:42:19Z | 0001045810-26-000021 | nvda-20260125.htm | 1967816 |
| AAPL | 0000320193 | 10-K | 2026-11-03T13:05:15Z | 0000320193-26-000026 | aapl-20260926.htm | 1650003 |
| MSFT | 0000789019 | 10-K | 2026-07-29T20:08:01Z | 0001193125-26-323660 | msft-20260630.htm | 8585501 |
| GOOGL | 0001652044 | 10-K | 2026-02-05T02:56:03Z | 0001652044-26-000018 | goog-20251231.htm | 2616499 |
| XOM | 0000034088 | 10-K | 2026-02-18T21:06:52Z | 0000034088-26-000045 | xom-20251231.htm | 5591068 |
| CVX | 0000093410 | 10-K | 2026-02-24T20:03:12Z | 0000093410-26-000078 | cvx-20251231.htm | 6061316 |
| CAT | 0000018230 | 10-K | 2026-02-13T15:18:27Z | 0000018230-26-000008 | cat-20251231.htm | 6100469 |
| BA | 0000012927 | 10-K | 2026-01-30T19:24:40Z | 0001628280-26-004357 | ba-20251231.htm | 3439474 |
| WMT | 0000104169 | 10-K | 2026-03-13T20:06:24Z | 0000104169-26-000055 | wmt-20260131.htm | 2323981 |
| AMZN | 0001018724 | 10-K | 2026-02-05T23:44:31Z | 0001018724-26-000004 | amzn-20251231.htm | 1968342 |

Median size was 9,098,333 bytes. Six primary documents fit 4 MiB by
index size (NVDA, AAPL, GOOGL, BA, WMT and AMZN), three more fit
8 MiB, ten more fit 16 MiB and one exceeded 16 MiB. Keep the 4 MiB
ceiling. Passing the size check alone does not establish eligibility.

An isolated diagnostic sampled four larger originals under a temporary
25 MiB transfer ceiling and a 640 MiB memory limit. Each transfer exceeded
the index by 115 bytes consistent with a terminal delivery signature.
No original was archived.

| Metric | C | MET | ASML | MSFT |
| --- | ---: | ---: | ---: | ---: |
| Transfer bytes | 16150879 | 13958772 | 24864730 | 8585616 |
| Events | 385588 | 350912 | 475254 | 188570 |
| Peak depth | 13 | 12 | 20 | 17 |
| Peak attributes | 18 | 18 | 20 | 23 |
| Longest style bytes | 176 | 202 | 286 | 193 |
| Tables | 330 | 282 | 1590 | 88 |
| Cells | 54404 | 65057 | 41449 | 19803 |
| Expanded slots | 95256 | 153555 | 43884 | 22563 |
| Largest span | 30 | 69 | 26 | 24 |
| Candidate starts | 54404 | 65057 | 41449 | 39935 |
| Candidate characters | 239628 | 235883 | 395352 | 299414 |
| Longest candidate | 423 | 1306 | 2266 | 2474 |
| Scan ms | 1438 | 1299 | 2861 | 882 |
| Process peak KiB | 83920 | 79748 | 100380 | 68692 |

All four exceeded the initial byte, event, expanded-slot and candidate
limits. The first three also exceeded the table and cell limits. Their
candidate starts consisted entirely of cells. Counts precede normalization
and eligibility checks. They cannot establish recall or production memory
requirements.

### Filing index correction

The WMT and XOM full-index failures above were reproduced in one subsequent
index-only observation each. WMT used EX-10.8(A) and XOM used EX-10.(III)(A3),
EX-10.(III)(F3) and EX-10.(III)(F4). The shared type rule now accepts balanced
alphanumeric suffixes. [Migration 0035](../backend/migrations/versions/0035_sec_exhibit_labels.py)
updates both stored checks. Downgrade refuses incompatible rows. All path,
identity, sequence, format and byte limits remain in force. No second live
index retrieval or document import is implied by the offline regressions.

### Blocks 6.2–6.6 — Text import behind the activation gate

**6.2 decision.** Use the [versioned text contract](adr/0024-sec-html-isolation.md#block-level-original-verification)
and [Selectolax extractor](../backend/src/investment_research/infrastructure/parsing/sec_html.py).
Keep the 4 MiB limit. Oversized annual reports remain outside scope.
Keep PDF and pasted text behavior unchanged. Do not fetch XBRL files,
images or stylesheets.

**Offline evidence.** The [unit tests](../backend/tests/unit/test_sec_html_v3.py)
cover literal cells, formatting, Unicode, hidden facts, review and failure.
The pinned, isolated Chromium reference matched 59/59 narrative and 23/23
table non-whitespace code points across three synthetic controls, without
extra blocks. The second fixture contains no table. This is a smoke test,
not an estimate of real coverage.

The [comparison runner](../backend/scripts/verify_sec_pair.py) pins the
Playwright 1.63.0 Noble image by digest and checks the local playwright-core
version. It verifies the separately approved temporary profile at
`tmp/sec-browser.json` against its digest. The profile derives from the
[official profile](https://github.com/microsoft/playwright/blob/v1.63.0/utils/docker/seccomp_profile.json)
with only the chroot rule unconditional for Chromium's internal jail.
Both containers run without network, credentials, capabilities or host
mounts. Parser and browser limits are 640 MiB and 1 GiB respectively,
with one CPU and a 22-second outer timeout each. With those prerequisites
present, run the synthetic check from the repository root.

```sh
docker build --target parser -f backend/Dockerfile -t investment-research-sec-62-check:local backend
cd backend && uv run --offline --frozen --no-sync python -m scripts.verify_sec_pair --check-v3
```

**6.2.1 comparison tooling.** The offline check above now also sends a
synthetic transfer through the single-filing path. It checks delivery-script
removal, an actual visible 999, a hidden paragraph and a signed amount.
The host validates the version, original digest, counters and reason codes
before printing aggregate diagnostics. The parser and Chromium run in
separate networkless containers. A blocked browser reports a fixed rule
code without source text. Invalid encoding stops before rendering.

The separate `--live-v3` mode requires explicit approval and a successful
offline preflight. Only the transfer service in
[the comparison overlay](../compose.sec-structure.yaml) contacts EDGAR. It uses only the three pinned cases in order, rejects
subsets and CI, and stops at the first failure without retrying. It does
not archive, index or call AI providers. Exit 0 means the selected check
passed, 1 means a quality or review failure and 2 means the measurement
was unavailable or invalid. Offline success never implies a live pass.

**6.2.2 quality gate.** Compare v3 and Chromium on the same admitted bytes
of NVDA, NBIS and IREN. Require at least 95% narrative coverage per case,
no extra or hidden blocks, preserved signs and digits and separate cell
metrics. Report aggregate reasons even when extraction fails. A blocked
reference is inconclusive. Keep the guard, stop on failure and obtain
separate approval for external access. Do not promote review results.
Compare ordered numeric tokens separately for narrative and table text.
For tables compare intact digit groups and separate tokens for signs,
currencies, parentheses and percentages on both sides, including markers
in adjacent cells. This does not interpret units, prove visual legibility
or establish financial relationships.

**6.2.2 first live observation (inconclusive).** At commit `bf96977`,
the offline controls passed with Chromium 153.0.8010.12. The authorized
single pass stopped at NVDA 10-Q, accession `0001045810-26-000101`,
sequence 1. No retries, NBIS or IREN requests, image retrieval, archive
writes or model calls occurred.

| Observation | Result |
| --- | --- |
| Transfer / original bytes | 1,665,714 / 1,665,600 |
| Original SHA-256 | `09d9f5be348132d9ace40504a0b98f7f3258fa8725159a838fce4b42af80e2d4` |
| Extractor / status | `sec-text-v3/selectolax-1.0.2` / `REVIEW_REQUIRED` |
| DOM nodes / text nodes / included text nodes | 22,768 / 6,071 / 4,545 |
| Excluded text nodes | 1,524 display none and 2 head |
| Warnings | 83 unsupported CSS decisions and 1 omitted image |
| Candidates / output blocks / output characters | 8,209 / 3,057 / 231,322 |
| Reference / exit | `unsafe`, `block_http_equiv` before rendering / 2 |

The guard matches the raw attribute spelling without classifying the
directive or its context. No directive value or individual CSS property
was recorded. The coverage denominator, cell metrics and numeric agreement
are unknown. Node and block counts are not coverage estimates. Even a
valid browser result would not clear the extraction review status.
Keep the gate closed pending a separately approved diagnostic.

**6.2.2.1 offline diagnosis.** The isolated parser now reports two bounded
histograms before the browser stage. Rebuild the parser image with the
6.2 command above before using the extended diagnostic schema.

- `http_equiv` counts visited DOM attributes by directive on meta elements.
  Categories include content-type, refresh, other, empty and non_meta.
  Never emit attribute values, redirect targets or meta content. The
  unchanged browser guard scans raw markup. A raw match can have no DOM
  counterpart, and incomplete traversal can yield partial counts. A known
  directive does not authorize rendering.
- `css_reasons` counts each fixed reason once per affected element. Multiple
  reasons may contribute to a single `unsupported_css` warning. Preserve
  existing exclusion, review and coverage rules. The host rejects unknown
  codes, duplicates and inconsistent counts before printing diagnostics.

An isolated synthetic control reported one content-type directive and one
unsupported element with both font and text-indent. Chromium stopped at
`block_http_equiv` before rendering as required. These observations concern
the fixture only. The first NVIDIA run cannot be reclassified from its
aggregates. No live requests were made in 6.2.2.1.

**6.2.2.2–3 diagnosis and acceptance.** Each new external pass was
separately approved. Stop at the first failure without automatic retries.

- NVIDIA had 83 text-indent warnings and one content-type directive.
  Version 3.1 recognized bounded indents and compensated hanging indents.
  Requiring an explicit UTF-8 parameter still blocked the browser.
  A parser-only diagnosis confirmed a two-attribute head meta declaring
  text/html without a charset. After strict UTF-8 decoding the v3 browser
  check accepts exactly one matching raw and DOM declaration in the head,
  either bare text/html or explicitly UTF-8. Keep refresh, ambiguous
  declarations and alternative charsets blocked. No navigation or egress.
- NVIDIA then matched all text but failed the original table numeric check.
  The synthetic separate-currency-cell regression reproduced a discrepancy
  between browser and candidate tokenization. The symmetric check above
  passed NVIDIA. Nebius then had 197 transform warnings, 30 missing
  narrative characters and a narrative numeric mismatch.
- Version 3.2 distinguished bounded translations with no output text.
  The browser checks the full original before independently excluding
  a complete bounded SEC DOCUMENT/TEXT envelope from rendering. This
  removed 30 metadata characters from the Nebius reference. Both filings
  passed. IREN exceeded 4,000 characters in a block and returned no text.
- Version 3.3 added reversible paragraph continuations under the unchanged
  limits in [ADR-0024](adr/0024-sec-html-isolation.md). The final run of
  `uv run --offline --frozen --no-sync python -m scripts.verify_sec_pair --live-v3`
  from `backend/` passed preflight and all three pinned cases in order
  with exit 0. The offline uv flag controls dependency resolution only.
  This command contacts EDGAR and requires separate approval for every run.

| Filing | Narrative matched / reference | Table matched / reference | Output blocks | Extraction ms | Peak KiB | Warnings |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| NVDA 10-Q | 178,584 / 178,584 | 20,269 / 20,269 | 3,057 | 60 | 71,216 | 1 omitted image |
| NBIS 6-K EX-99.2 | 83,108 / 83,108 | 29,608 / 29,608 | 3,108 | 81 | 70,992 | 197 text-free translations |
| IREN 8-K EX-99.1 | 24,198 / 24,198 | No table text | 14 | 1 | 53,956 | 12 omitted images |

All three returned SUCCESS_WITH_WARNINGS, zero extra blocks and matching
numeric streams against Chromium 153.0.8010.12. Browser request attempts
and responses were zero in each filing comparison. Counts are normalized
non-whitespace code points. These are regression cases used during
development, not an independent sample. No image content, archive import,
retrieval, citation replay or general coverage claim is included. Retain
the 4 MiB limit. Proceed to 6.3 only behind the existing activation gate.

| Block | Scope and verification |
| --- | --- |
| 6.2 | Offline extractor and controls above. No HTML endpoint, storage or indexing. |
| 6.2.1 | Offline comparison tooling and stop controls. No SEC access. |
| 6.2.2 | Separately authorized live comparison before capture work. |
| 6.2.2.1 | Offline diagnostic counters and unchanged browser guard verified. |
| 6.2.2.2–3 | Approved diagnostics, bounded revisions and final three-case comparison passed. |
| 6.3 | Offline capture verified below. Private v3 admission only. Existing v1 and v2 continue to reject HTML. |
| 6.4 | Offline extraction verified below. Store validated blocks and diagnostics for one scoped, captured run without activating retrieval. |
| 6.5 | Offline lifecycle and partial coverage verified below. |
| 6.6 | Pass offline integration, real parser confinement and PDF/text regression checks. Then perform the separately approved isolated live import in 4.16 without AI or indexing. Verify a nonempty narrative block against the retained text version, check the original digest and clean up. |

Step 7 integrates verified text with retrieval and inert citation replay.
Step 8 adds website selection and progress. Step 9 verifies desktop acceptance.
Keep product access disabled until the security and activation gates pass.

**6.3 offline verification.** The private [admission contract](adr/0024-sec-html-isolation.md#private-v3-operations)
and migration `0036_sec_html_capture` bind the staged transfer to one immutable
original. Synthetic tests covered both admission actions, invalid suffixes,
forged receipts, transfer accounting, joint-filer reuse, expired ownership,
lost acknowledgements and rollback cleanup. PostgreSQL tests used local
object storage and a recording dispatcher. Upgrade, downgrade on an empty
archive, refusal to downgrade with HTML, and schema comparison passed.
The backend suite passed 5,268 unit and 601 integration tests with seven
separately gated SeaweedFS cases skipped. The 21 admission tests also passed
in the network-disabled verification container. No live SEC requests,
production activation, stored extraction, indexing or AI calls were part
of this gate. Full runtime confinement and live import remain in 6.6.

**6.4 offline verification.** The [extraction service](../backend/src/investment_research/infrastructure/database/sec_extraction.py)
binds the private v3 result to the active version, original and processing
run. Migration `0037_sec_html_extractions` stores the ordered block manifest
and diagnostics alongside the existing structure blocks. Tests covered
Unicode offsets, split paragraphs, cells, invalid counts and digests,
foreign workspaces, modified originals, reordered responses, review
without publication, update protection and replay without a second parse.
The backend suite passed 5,283 unit and 605 integration tests. Seven
separately gated SeaweedFS cases were skipped. The network-disabled
verification container passed 36 admission and extraction tests.
The internal service runs explicitly on captured HTML runs. Product
dispatch, lexical output, indexing and citation replay remain disabled.
No live requests, image retrieval or model calls were performed.

**6.5 offline verification.** The synthetic IREN-style exhibit retains two
visible blocks and reports twelve omitted images on publication and replay.
The image-only labels and hidden text are absent. An image between numbers
in the same cell leaves two fragments. No image completeness claim follows.
The worker rejects impossible node and candidate counts, cell coordinates
and inconsistent warning status in addition to the 6.4 binding checks.

PostgreSQL tests retry after a transient parser failure, race two attempts,
and seed a second processing run for the same retained original. Each run
owns distinct block IDs with matching text hashes. The test creates the
second run explicitly and does not enable scheduled reprocessing. A pending
deletion fences late publication. Purge removes accepted and review records,
blocks, source bindings and originals while preserving the identical filing
in a second workspace. The extraction and purge paths now share the SEC
source lock order. No locks span parser or storage I/O.

Verification passed 5,290 backend unit tests, 72 targeted SEC and deletion
PostgreSQL tests and 43 admission and extraction tests in the network-disabled
verification container. The full runtime and separately authorized live
import remain in 6.6. No external filings, images or AI calls were used.

**6.6 private import acceptance passed.** From `backend/`, run
`uv run --locked python -m scripts.verify_sec_html_import --offline` for
the synthetic Compose check in CI. The separately approved `--live` mode
replaces `--offline` outside CI only. Each invocation uses a fresh database,
Redis and SeaweedFS with disposable credentials and tears down its volumes.
The probe exercises the private executor and parser with a recording
publisher and no running queue consumer. It reuses the same fresh metadata
for duplicate confirmation and delivery. A second original fetch is forbidden.

The initial live attempt returned INVALID_ORIGINAL. A separate networkless
parser diagnosis isolated the delivery element check. A synthetic regression
reproduced the wrong HTML parent when parsing the SEC wrapper as markup.
Admission now checks the script parent inside the same bounded envelope
used by extraction. The full original retains the wrapper and byte offsets.
The offline exhibit passed with two blocks and one explicitly omitted image.
The real parser isolation check passed for HTML, PDF and plain text.

The approved repeat for Nebius 6-K EX-99.2, accession
`0001104659-26-126238`, sequence 3, returned SUCCESS_WITH_WARNINGS.
Transfer size was 1,768,221 bytes. The single archived original matched the
index at 1,768,107 bytes. Both digests, source identity, reuse and all
3,108 retained blocks passed verification against a second extraction
including paragraph text, offsets and block hashes. Zero images were
reported omitted. This probe does not enumerate other warning reasons.
Purge and teardown passed. No cover, siblings, images, AI calls, chunks or
indexing were included. Product activation and chat citations remain gated
by step 7.

### Block 6.7 — Local SEC test corpus

The approved local retention exception covers 20–25 public SEC originals
in ignored, disposable `tmp/sec-test-corpus/`. Keep admitted bytes as
`.html.bin`, provenance and receipts in `manifest.json`. Treat files as
untrusted. Never serve them as active HTML or include them in Git, CI or
application dependencies. This test set is separate from the product archive.

[`sec_corpus_fetch.py`](../backend/scripts/sec_corpus_fetch.py) fixes the
issuer and form order, reads recent submissions and up to two indexes per
form, and stops after 25 distinct original attempts. The 4 MiB limit, shared
Redis admission, zero retries and separate networkless parser apply.
Collection requires separate approval, an empty directory, SEC contact,
running Redis and current parser and collector images. Build the collector
from the root with `docker compose -f compose.yaml -f compose.sec-transfer.yaml -f compose.sec-corpus.yaml --profile sec-transfer build --quiet sec-transfer`.

Run from `backend/`. Only collection contacts EDGAR.

| Command | Purpose |
| --- | --- |
| `uv run --locked python -m scripts.verify_sec_corpus --live` | One approved collection. Never automatically repeat a partial collection. |
| `uv run --locked python -m scripts.verify_sec_corpus --verify` | Check identity, paths, count, byte lengths and original hashes offline. |
| `uv run --locked python -m scripts.verify_sec_corpus --recheck` | Re-evaluate retained originals with the current parser image. Preserve the transfer receipts and save the prior manifest by digest before updating expectations. |
| `uv run --locked python -m scripts.verify_sec_html_import --corpus` | Replay each original with synthetic filing identity through the disposable 6.6 stack, verify reuse, re-extraction, review quarantine and purge. |
| `uv run --locked python -m scripts.compare_sec_corpus --offline-chromium` | Requires separate approval for the 6.2 Chromium profile. Record measurements including failed cases in a new `chromium-<run-id>.jsonl`. Check individual results even on exit zero. |

**First sample.** Six oversized candidates were screened out. Of 24
transfers, the GOOGL and BA annual and quarterly reports failed admission.
Their bodies were discarded. Twenty files from ten issuers passed admission
(16,875,598 original bytes). All twenty completed isolated replay and purge.
Seventeen produced 23,281 blocks during replay. Both AAPL reports and TSLA
10-Q each reported one unsupported CSS decision and published zero blocks.
No 20-F was retained. The 95% usable-text target remains unmet at 17/20
admitted or 17/24 attempted.

Nineteen completed browser comparisons matched all 1,478,287 narrative and
236,851 table characters under the comparison normalization, with no extras
and matching numeric streams. Three of these remained review-required.
IREN 10-Q had a comparison runtime error. Sixteen of twenty therefore met
both the extraction and reference checks. Investigate these exceptions
before declaring general coverage. No retrieval or citation activation.

#### 6.7.2–6.7.5 — One revision and final measurement

The original AAPL and TSLA warnings came from centered blocks with equal
side padding and exactly twice that amount of negative indentation.
The [v3.4 rules](adr/0024-sec-html-isolation.md) cleared those three cases.
The IREN 10-Q comparison stopped during browser partitioning. Use visible
outer tables and require a unique ordered match in unmodified browser text
if marker insertion cannot preserve the reference. IREN passed the rerun.

The four rejected GOOGL and BA reports exceeded the original 20,000
expanded table slots (20,760–28,398) with only 9,352–13,072 physical cells.
After the approved increase to 30,000 slots, fresh pinned transfers passed
admission. The local sample now holds 24 originals from 12 issuers. All
24 passed offline capture, repeat delivery, extraction replay and purge
with synthetic filing identities. No 20-F is included.

| Final check | Observed |
| --- | --- |
| Text released in the disposable test archive | 21/24 (87.5%), 37,084 blocks |
| Review without published blocks | GOOGL 10-K and 10-Q, BA 10-Q, all uncompensated negative indents |
| Normalized Chromium characters matched | 2,369,630 narrative and 444,717 table characters, zero extras |
| Numeric streams | 24/24 tables, 23/24 narrative |
| Combined extraction and reference checks | 20/24 (83.3%) |

BA 10-K had one narrative discrepancy. Chromium's tokenizer attached a
line-final dash to the next line's number. The parser separated the blocks.
All signs and digits were present in order and joining the blocks reproduced
the browser tokens. This does not resolve the sign's meaning. Preserve the
failed measurement. The production extractor does not apply the QA check.

The v3.4 correction round stopped below the 95% usable-text target. The
owner approved the block-level review decision below before step 7.

#### 6.7.6 — Block-level review

The [v3.5 policy](adr/0024-sec-html-isolation.md) preserves the full
candidate sequence for private QA and withholds locally uncertain text
from the archive. Keep the candidate ordinals and offsets as described
in the [domain model](03-domain-model.md#37-sec-html-provenance-extraction-and-planned-evidence).
Review remains document-wide for effects that cannot be safely localized.

Rechecking the same 24 originals produced usable text for all 24. Of
50,315 candidates, 96 were withheld (1,155 of 3,264,450 canonical text
characters). GOOGL 10-K lost one block and BA 10-Q lost 95 blocks from
one affected subtree. The GOOGL 10-Q indentation affected an empty cell.
The browser comparison still evaluated all candidates. 23/24 (95.8%)
passed the combined checks. BA 10-K retains the unresolved dash recorded
above. The reference result is a QA observation, not an automatic veto in
the production path. Do not treat that passage as verified evidence.

This local sample clears the usable-text threshold. Step 7 still needs
to enforce gap boundaries, surface missing coverage and verify exact
citations before activation. No live downloads, provider calls, image
fetches or search indexing were required for this revision.

### Step 7 — Research and citations

#### Block 7.1 — Shared source locators

Migration `0038_html_evidence` binds each evidence span to its block's
locator kind in addition to the existing workspace and version constraints.
Require complete PDF and plain-text coordinates even on direct writes.
A legacy mismatch stops migration rather than rewriting a citation.
Downgrading with HTML spans must fail without discarding evidence.

Use the [shared block contract](03-domain-model.md#37-sec-html-provenance-extraction-and-planned-evidence).
The OpenAPI union describes the future HTML locator. Keep both PostgreSQL
retrieval lanes, support evaluation, citation resolution and original
display closed to staged HTML. The generated type alone grants no access.

#### Block 7.2 — Private handoff to chunking

[SecHtmlExtractionService.prepare_for_chunking](../backend/src/investment_research/infrastructure/database/sec_extraction.py)
stages missing output or reuses the committed extraction. It rechecks the
active workspace, version, original, parser configuration and captured run
under the SEC deletion fence before reading at most the expected block
count plus one. A document under review returns no input. Missing, stale
or inconsistent sources fail closed.

The [processing input](../backend/src/investment_research/modules/processing/html_publication.py)
preserves canonical IDs, original ordinals, text digests checked against the
manifest, continuation flags and physical cell coordinates. Withheld blocks
split the input into separate segments. Keep omission counts and positions
without exposing omitted text. Retrying after staging needs no second parse.

This handoff is an internal snapshot, not an authorization to commit later.
The run stays `CAPTURED`. Step 7.3 must reuse the existing blocks, recheck
the active source and run before committing derived output, and keep each
chunk inside one segment. Do not send staged HTML through the PDF/text
parser or publish a ready state before the chunks exist. Product worker
dispatch, indexing and citation access remain gated.

#### Blocks 7.3.1–7.3.3 — Offline SEC chunk layout experiment

From `backend/`, run `uv run --no-sync python -m scripts.compare_sec_chunks --offline`
with the verified local corpus and parser image. The isolated parser returns
ordinal, kind, length, cell coordinates and continuation flag only. Check
the parser version, status and retained counts against the corpus manifest.
No source text, embeddings, database writes or Chromium runs are needed
outside the parser for this comparison.

The 24 originals yielded 50,219 eligible blocks after 96 exclusions.
Paragraphs numbered 10,496 (median 104 characters) and physical cell
fragments 39,723 (median 5). There were no explicit heading or list blocks.
The experiment packs whole blocks in order with one separator character,
no overlap and hard boundaries at gaps, headings, table changes and document
ends. Keep rows together when they fit. Oversized blocks stand alone.
Compare four character targets at caps of 16, 32, 64 and 20,000 blocks
(the parser ceiling). Row breaks count adjacent same-row block pairs
separated by a chunk boundary, excluding withheld intervals.

| Target | Block cap | Chunks | Under 100 characters | Largest block count | Row breaks |
| --- | ---: | ---: | ---: | ---: | ---: |
| One block per chunk | 1 | 50,219 | 44,527 | 1 | 29,802 |
| 1,200 | 64 | 4,819 | 551 | 64 | 2 |
| 1,600 | 64 | 4,155 | 517 | 64 | 0 |
| 2,000 | 16 | 5,803 | 1,539 | 16 | 47 |
| 2,000 | 32 | 4,352 | 635 | 32 | 0 |
| 2,000 | 64 | 3,773 | 509 | 64 | 0 |
| 2,000 | 20,000 | 3,565 | 477 | 254 | 0 |
| 2,400 | 64 | 3,490 | 504 | 64 | 0 |

All layouts kept seven continuation boundaries and a largest chunk of
4,000 characters. Evaluate 2,000/64 as a candidate in 7.3.4. Address
continuation context and the cost of resolving many cells before adoption.
These measurements establish layout properties only. Retrieval accuracy,
financial attribution, embedding cost and citation replay remain untested.
The existing M1 one-block contract still applies in production.

#### Block 7.3.4 — Chunk mapping decision

[ADR-0025](adr/0025-sec-html-chunk-mapping.md) defines the 2,000-character,
64-block profile for gated implementation. Keep the M1 contract for existing
formats. The owner approved this profile before migration. The offline
experiment measured lengths and boundaries, not persisted source mappings.

| Block | Required verification |
| --- | --- |
| 7.3.5 | Add scoped range storage and migration. Exercise foreign workspace, version, run and set references, duplicates, bounds, legacy data preservation and blocked lossy downgrade. |
| 7.3.6 | Build versioned chunks from 7.2 segments. Verify exact reconstruction, Unicode, separators, repeated text, long blocks, row overflow and deterministic membership. Reuse existing block IDs. |
| 7.3.7 | Verify transactional publication, stale leases, retry after rollback, concurrent attempts, reprocessing, deletion and purge. Reject missing or reordered members and incorrect first-block pointers. |
| 7.3.8 | Replay the frozen 24 originals offline. Compare every eligible block and boundary with the reference layout, explain any drift from 3,773 chunks, and rerun PDF and pasted-text regressions. |

Before HTML retrieval or evidence activation, replace candidate-only source
lookup for this profile with the member-aware resolution in ADR-0025.
Keep legacy checks intact and exercise budget exhaustion and separator
rejection through the complete research path in 7.6–7.10.

#### Blocks 7.3.5–7.3.8 — Gated chunk publication

Migration `0039_chunk_source_ranges` adds scoped member ranges and cascades
their removal with chunks. Existing single-block sources need no backfill.
A downgrade refuses to discard HTML chunk sets or source ranges.

The [chunker](../backend/src/investment_research/modules/processing/html_chunking.py)
uses the verified 7.2 segments. The [publication transaction](../backend/src/investment_research/infrastructure/database/sec_chunks.py)
only accepts the latest staged lexical-only run with the approved profile.
It holds the source and run locks through local processing and readback.
A failed attempt rolls back to captured. A second attempt verifies and
returns the existing active set. Older runs cannot replace a newer set.
Review-only input produces no chunks. Dense runs and automatic worker
dispatch remain outside this private path.

The offline probe compares the persisted membership, order, first pointer,
ranges and exact slices with the independent 7.3.2 layout on each document.
All 24 retained originals matched, with 3,773 chunks, 50,219 eligible
members and 96 withheld blocks. Purge succeeded for all 24. The synthetic
offline CI probe also checks publication and purge. Live mode remains
capture and extraction only. This gate establishes no retrieval quality
or answer accuracy.

#### Block 7.4 — Private PostgreSQL lexical verification

The [SEC probe](../backend/src/investment_research/infrastructure/search/sec_lexical.py)
uses the existing web search, plain OR and weighted OR ranking paths.
It narrows eligibility to HTML with matching source, original, extraction
and processing profiles before scoring. The candidate limit counts chunks.
The same SQL snapshot expands only the ranked chunks and checks ordered
membership, contiguous block ordinals and exact text slices. A missing or
inconsistent mapping fails the read. The first pointer is never evidence.

[PostgreSQL tests](../backend/tests/integration/test_sec_lexical_postgresql.py)
cover workspace and filter boundaries, publication days, public availability,
capture cutoffs, version replacement, deactivation, deletion and incomplete
mappings. Known dates are synthetic. An unknown publication or availability
time excludes a version when the corresponding filter is requested.
The probe has no runtime registration. Production lexical and dense retrieval
still exclude HTML. Member-level evidence and quote validation remain in 7.7.

#### Block 7.5 — Private dense indexing verification

Only the [synthetic PostgreSQL harness](../backend/tests/integration/test_sec_indexing_postgresql.py)
supplies an indexing lease to the [publication transaction](../backend/src/investment_research/infrastructure/database/sec_chunks.py).
It uses the M1 lexical, embedding and dense index versions with the HTML
parser and chunker. The ordinary publication entry point stays lexical-only.
No worker, external provider or product retrieval path is enabled for HTML.

The existing indexing service embeds one input per canonical chunk.
The fake provider checks the committed reservation from another transaction
before each call, including retries. A zero budget prevents provider work.
A lost write acknowledgement repeats the same upsert without re-embedding.
If a vector remains missing at the visibility deadline, the run stays in
indexing. A new execution reserves another embedding attempt, rebuilds the
same vector IDs and checks visibility before marking the run searchable.
Replaying a completed run issues no calls. This verifies recovery during
indexing only. Ongoing drift detection after completion remains under
[ADR-0010](adr/0010-transactional-outbox-and-reconciliation.md).

#### Block 7.6 — Private mixed retrieval

The [mixed reader](../backend/src/investment_research/infrastructure/search/sec_lexical.py)
ranks PDF, pasted text and SEC HTML together under shared eligibility
filters. Dense IDs require a searchable run and matching embedding and
index versions. Both lanes check the ordered HTML mapping before returning
text. Legacy chunks must equal their single block. Only the test unit of
work installs this reader.

The [PostgreSQL probe](../backend/tests/integration/test_sec_hybrid_postgresql.py)
uses synthetic sources and fake providers. It exercises deduplication,
reranking, Luna pointwise selection, rejection of a missing dense-only
mapping and invalidation during reranking. A deterministic period
follow-up inherits the selected HTML document and focus. Replacing the
selection with a PDF clears the inherited focus and excludes stale HTML
hits. A standalone table cell reaches ranking as literal text only.
This checks retrieval inputs and selection, not financial interpretation,
model accuracy, saved conversations or citation validity.

#### Block 7.7 — Private member-level citation replay

The [mixed catalog](../backend/src/investment_research/modules/research/member_citations.py)
uses `sec-mixed-units-v1` for selected lexical and dense candidates in
dual-lane runs. Each server-issued handle binds a request, retrieval run,
candidate, member ordinal, processing run, block and block-local interval.
Use the existing sentence splitter within each member. Retain at most
256 units of up to 800 Unicode code points within the recorded context
limits. Stop before a candidate that would exceed the unit budget and
report reduced coverage. Reject an oversized first candidate.

The [PostgreSQL probe](../backend/src/investment_research/infrastructure/evidence/sec_members.py)
checks persisted selection order and current eligibility in a repeatable
read. It streams extraction manifests, checks block identities and digests,
and reconstructs each selected HTML chunk with its original separators.
Legacy chunks still require exact single-block equality. A proposal must
match both the candidate slice and one contained block slice. Reject
separator crossings, withheld blocks, unknown handles and stale snapshots.
Resolve repeated text by identity and position only.

The [integration test](../backend/tests/integration/test_sec_citations_postgresql.py)
checks the snapshot before and after a simulated support decision outside
the read transaction. Exact text can still fail support. No provider,
answer persistence, historical access or product registration is enabled
here. The existing production catalog remains unchanged.

#### 7.8 — Private citation history and deletion

The [history reader](../backend/src/investment_research/infrastructure/evidence/sec_history.py)
binds saved citations to the exact streamed answer and validated statement
in the trusted workspace under [ADR-0020](adr/0020-retained-answer-historical-source-access.md).
Retain the cited version, extraction run, block and Unicode range independently
of current chunks. A temporary reference requires the issuing user and workspace,
an unexpired in-memory entry and the current document version. Never accept a
span ID as a temporary reference.

Both paths check the active document, manifest entry and exact quote, verify
the bounded original against its stored digest outside the transaction and
repeat authorization in a fresh snapshot. Return no HTML or storage key.
Pending deletion immediately denies access. Purge removes the source and links.

The [PostgreSQL tests](../backend/tests/integration/test_sec_history_postgresql.py)
use synthetic saved answer records and redacted incognito retrieval. They
cover a non-leading block, stale retrieval after reprocessing, version promotion,
temporary expiry, same-size original corruption, deletion during a read and
the removed turn after purge. Product generation and source routes remain gated.

#### 7.9 — Typed SEC citation view

The [FastAPI router](../backend/src/investment_research/api/routes/sec_evidence.py)
is mounted only by isolated acceptance tests. The product application keeps
its existing PDF and pasted-text routes. Both test routes use the 7.8 checks.

- `GET /api/v1/answers/{answer_id}/evidence-spans/{span_id}` returns the
  retained version and its current-version flag.
- `GET /api/v1/incognito/evidence-spans/{reference}` echoes only the temporary
  reference as the citation ID and in the application-owned viewer path.

Return private, non-cacheable JSON. The citation uses the existing
`HTML_BLOCK` locator and half-open Unicode code-point offsets into `block.text`.
Render all strings as text. Keep `before` and `after` separate from evidence.
Each is at most one immediately adjacent block from the same run and version.
The extraction limit of 4,000 code points per block bounds the three-block
window to 12,000. Recheck each block against the manifest. Never skip over
withheld ordinals. Report adjacent gaps, document-wide withheld block and
omitted image counts, accession number and SEC document type. No HTML
original route, link, markup rendering or image fetch is authorized.

The [HTTP tests](../backend/tests/integration/test_sec_history_postgresql.py)
cover historical and temporary views, literal markup, Unicode selection,
context limits, omitted content, foreign references and direct original denial.
Browser rendering remains a separate 7.11 gate.

#### 7.10 — Offline SEC research lifecycle in CI

The [PostgreSQL lifecycle test](../backend/tests/integration/test_sec_history_postgresql.py)
follows one synthetic SEC HTML import through isolated admission and extraction,
chunk publication, indexing with retry, hybrid retrieval, reranking and
member-level evidence checks. It opens the saved and temporary citation URLs
against the same non-leading block. A deletion during original verification
must immediately deny both URLs and stale selection replay. After purge,
verify the removed turn, missing object, scoped database cleanup and both
vector IDs. Retrying purge must not repeat external deletion.

The [citation budget test](../backend/tests/integration/test_sec_citations_postgresql.py)
ranks a single 257-unit cell before and after a two-unit prose candidate.
Under the 256-unit ceiling, retain only the complete fitting prefix or
reject an oversized first candidate. Reject even an exact chunk slice across
the paragraph separator before evaluating support.

The existing [CI workflow](../.github/workflows/ci.yml) runs both tests via
`scripts.verify_postgres` and independently exercises the containerized
import with `scripts.verify_sec_html_import --offline`. The PostgreSQL test
uses synthetic transfer bytes, simulated providers, a saved answer fixture
and test-only routes. It verifies the vector deletion request, not a live
index. No product activation, external calls or browser evaluation.

#### 7.11 — Inert SEC citation preview and full view

Only HTML citations carry `sec_source`. Stream events identify the answer or
the literal `incognito` with its temporary span reference. Saved turns derive
the answer ID from the retained statement. The [source reader](../frontend/src/features/archive/sec-source.ts)
constructs local paths from checked IDs, rejects redirects, checks the response
scope and validates the Unicode slice and SHA-256 before display. Both views
recheck the 7.9 endpoint. Never fall back to an original download.

The [excerpt](../frontend/src/features/archive/sec-source-view.tsx) renders
React text nodes, separates context from evidence and discloses historical
versions, withheld passages and omitted images. The [Chromium test](../frontend/e2e/conversations.spec.ts)
uses intercepted synthetic API responses. It checks a reopened chat, both
full views, a repeated quote after an emoji, literal markup, absence of
source-driven requests or execution and rejection of a changed digest.
The product SEC source router remains unregistered pending explicit approval.

#### 7.12 — Offline research acceptance

Freeze these targets before measuring. Use the 24 admitted originals in
manifest order (SHA-256 of concatenated binary SHA-256 digests
`3cad245b6105f9bb9707ba3f6908d9bd119773fa8014b64bdee988d4bf4c1feb`).
No CI corpus dependency, live downloads, provider calls or product activation.

- Recover all 3,773 chunks and 50,219 eligible blocks. Preserve the 96
  withheld ordinals as gaps. Verify every generated unit against its exact
  block ID, Unicode range, quote and digest. Require every eligible block
  to contribute a unit. Reject every attempted cross-member quote.
- Run one PostgreSQL websearch per document with a five-chunk cutoff.
  Require the query words in order as a contiguous case-insensitive phrase
  with word boundaries in one resolved unit. Target at least 22/24 hits
  and all three named controls below. Report first-rank hits and misses.
  Require zero hits for the absent term `zzsecabsentprobe` in every file.
- Use `cash flows` for 10-K/10-Q, `exhibit` for 8-K, `report` for the
  6-K primary, and `revenue` for exhibits. The three mandatory overrides
  are NVIDIA 10-Q (`data center`), Nebius EX-99.2 (`AI cloud`) and
  IREN EX-99.1 (`ARR`). These are topic probes, not financial assertions.
- Require successful purge after every file. Report only counts, positions
  and outcomes. This evaluates scoped lexical retrieval and evidence replay.
  It cannot establish cross-company ranking, financial attribution, dense
  retrieval quality, model answer accuracy or image completeness.

Run from the repository root with the frozen local corpus and Docker available:

```sh
cd backend && uv run --no-sync python -m scripts.verify_sec_html_import --research
```

**Result: blocked.** Both offline runs scored 15/24 at rank one and
20/24 within five, below the frozen 22/24 minimum. All three mandatory
controls ranked first. The diagnostic replay found zero lexical hits
and no standalone `exhibit` in any eligible block at positions 3, 11,
13 and 15 (NVIDIA, Microsoft, Tesla and AMD 8-K). The IREN 8-K hit at
rank one. The four missing positives cannot be recovered by reranking.
This does not establish whether the word occurs elsewhere in the original.
Do not count alternate word forms or remove the misses from the denominator.
Independently label positive passages for the 8-K cases before a separate
evaluation, retaining this baseline.

All 3,773 chunks, 50,219 eligible blocks and 96 withheld ordinals were
accounted for. All 59,920 generated units replayed exactly, 46,446
cross-member attempts were rejected and no ranked catalog was truncated.
All negative controls and all 24 temporary purges passed. The local
originals remain outside the disposable database and object store.
The command returns nonzero on the missed retrieval target.

#### 7.12.1 — Independently labelled 8-K controls

Keep the 7.12 baseline and command unchanged. Before ranking, inspect the
five original 8-Ks in the networkless parser using literal word boundaries
on decoded input and independently on concatenated HTMLParser data events
with whitespace folded. Neither `exhibit` nor `exhibits` occurred at positions
3, 11, 13 or 15 in either scan. Both occurred in position 8. These checks do
not model CSS visibility or prove complete extraction.

Freeze one phrase present in both scans and a single eligible block per
filing. Pin its ordinal and full text digest before querying PostgreSQL.

| Position | Issuer | Phrase | Block ordinal |
| --- | --- | --- | --- |
| 3 | NVIDIA | executive officers | 42 |
| 8 | IREN | financial results | 40 |
| 11 | Microsoft | annual meeting | 45 |
| 13 | Tesla | board of directors | 41 |
| 15 | AMD | compensatory arrangements | 41 |

Require all five phrases in resolved quotes from their pinned blocks
within five hits. Retain all other queries, the 22/24 minimum, the three
mandatory controls and every integrity, negative and purge check. Score
this as a separate labelled replay, never as a correction to the original
score. These are known positives, not unseen retrieval benchmarks.

Run the labelled evaluation from the repository root:

```sh
cd backend && uv run --no-sync python -m scripts.verify_sec_html_import --references
```

**Result: passed.** All five pinned 8-K passages and all three original
mandatory controls ranked first. Overall, 19/24 ranked first and the
remaining five ranked second. Across 3,773 chunks and 50,219 eligible
blocks, 59,920 units resolved exactly and all 46,446 cross-member attempts
were rejected. The 96 withheld ordinals stayed excluded. All negative
checks and 24 purges passed. The baseline remains 20/24. No production
search behavior changed. Provider evaluation and activation remain separate.

Keep HTML behind the [ADR-0024 rollout gates](adr/0024-sec-html-isolation.md#rollout-and-verification)
throughout these checks. Website filing selection belongs to Step 8.

### Additional HTML regression case: IREN Q2 FY26

Deferred image and financial interpretation checks follow. They do not
gate text import. Keep the synthetic text case for partial coverage.

Use the [IREN 8-K index](https://www.sec.gov/Archives/edgar/data/1878848/000187884826000014/0001878848-26-000014-index.htm)
filed on 2026-02-05 and its [EX-99.1 earnings release](https://www.sec.gov/Archives/edgar/data/1878848/000187884826000014/a991irenreportsq2fy26res.htm)
as a third case alongside the 10-Q and 6-K examples. Accession
`0001878848-26-000014`, sequence 2. The release pairs twelve JPG references
with text. Complete equivalence of the images and text is unverified.

- Use synthetic counterparts in CI. In a separately approved isolated review,
  compare all twelve images against the corresponding text. Record omissions,
  duplicated text, ambiguous reading order and visual-only information per page.
  Never let the parser fetch images or treat hidden text as verified by default.
- Check the ARR target and its assumptions on pages 1 and 5, including the
  distinction between a target and contracted revenue. Preserve footnote
  references separately from years, amounts and units.
- On pages 9–12 verify table headers, periods, signs and row associations.
  Page 10 must distinguish total revenue of USD 184.7 million for the quarter
  ended December 31, 2025 from USD 240.3 million for September 30, 2025.
  If flattening destroys the mapping, report the limitation and withhold the
  ambiguous attribution. Never reconstruct missing facts from expected values.
- Check evidence replay against immutable HTML blocks under ADR-0024. Printed
  page numbers identify review cases only. An image-only fact must remain
  unavailable without a separately approved extraction path.

## Step 8 — Website

### 8.1 — Website readiness review

Baseline before 8.2: trace the committed local application entry points, Compose definitions,
API contract and UI against the isolated tests. This review changes no runtime
settings. It does not attest to running containers, credentials or provider
availability. The M2 reliability and local-only boundaries still apply.

| Boundary | Existing behavior and evidence | Required handoff |
| --- | --- | --- |
| Startup and network | [FastAPI](../backend/src/investment_research/main.py) and [Celery](../backend/src/investment_research/worker.py) take explicit SEC options. Default startup supplies neither. [Bootstrap](../backend/src/investment_research/bootstrap.py) requires M1 for both. The base worker has only internal networks. The API also joins frontend. The M1 live overlay adds provider egress to the worker. SEC diagnostic overlays configure separate tools. | 8.2 must coordinate API, task registration, outbox delivery, Redis, contact configuration and bounded SEC connectivity. An API route, M1 profile or contact address alone proves no worker readiness. Keep the parser on its private network. |
| Discovery and confirmation | [Eight opt-in routes](../backend/src/investment_research/api/routes/sec.py) implement limits, company search and resolution, filing search, document listing, confirmation, status and retry. The default OpenAPI snapshot omits them. [Limits and document hints](../backend/src/investment_research/api/sec_contracts.py) advertise PDF only. | 8.2 and 8.6 need consistent capabilities and an exportable contract without enabling live services during generation. Distinguish disabled, unavailable, browse-only and import-ready states. Do not offer confirmation when delivery is disabled. |
| Worker and storage | [Execution](../backend/src/investment_research/modules/sec/execution.py) defaults to HTML disabled. Bootstrap supplies neither the staged transfer nor the admission adapter to [capture](../backend/src/investment_research/infrastructure/database/sec_capture.py). The offline path already verifies identity, archives HTML and records a processing intent. | 8.3 must connect admission, capture and actual job handling with the same format policy. Test duplicate delivery, interrupted capture, retries and purge. Keep the 4 MiB HTML bound and per-item rejection before unsupported downloads. |
| Processing | [Extraction](../backend/src/investment_research/infrastructure/database/sec_extraction.py) and [publication](../backend/src/investment_research/infrastructure/database/sec_chunks.py) exist. The public helper is lexical-only. The lease-based dense handoff is exercised in isolation. | 8.3 must handle the SEC processing profile, withheld blocks, review outcomes, leases, durable indexing and recovery. Do not call the lexical-only helper for a dense run. Capture success alone never means searchable. |
| Retrieval and evidence | [Default locators](../backend/src/investment_research/modules/documents/domain.py) exclude HTML. Mixed qualification, member-local evidence and saved/temporary reads are tested separately. The [SEC evidence router](../backend/src/investment_research/api/routes/sec_evidence.py) is absent from application startup. The existing [viewer](../frontend/src/features/archive/sec-source.ts) already requests its two paths. | 8.4 must use the scoped mixed candidate and member checks end to end, including answer creation, persistence, incognito expiry and deletion. Widening the locator tuple alone is unsafe. Reuse the inert viewer. Never expose source HTML. |
| Archive and filters | [Catalog](../backend/src/investment_research/infrastructure/database/document_catalog.py) filters by the PDF/text upload enum. The frontend [guard](../frontend/src/lib/api/response-guards.ts), format filter and document label also assume two formats. | Prepare catalog responses and safe preview behavior **before** 8.6 contract generation. In 8.14 distinguish HTML from pasted text without enabling HTML uploads or raw downloads. Preserve separate filing, reporting and publication dates. Under ADR-0023, SEC issuer metadata alone must not create a reviewed local company assignment. |
| Recovery | [Status](../backend/src/investment_research/modules/sec/import_contracts.py) needs an import ID. Surviving item positions may have gaps after purge. There is no recent-job list or selection label in the status item. | 8.5 needs scoped rediscovery and safe item labels after reload. Preserve original positions and server retry eligibility. A lost confirmation must reuse the same request ID and ordered selection. Closing the panel does not cancel a committed job. |
| Workspace | [ResearchWorkspace](../frontend/src/features/archive/research-workspace.tsx) hosts [DocumentWorkflow](../frontend/src/features/archive/document-workflow.tsx) and an archive refresh callback. The import form currently offers PDF and pasted text. | 8.7–8.14 extend this panel through the existing same-origin client. Maintain one selection across filters and pages, independent of chat scope. Browsing and cancellation before confirmation create no archive or indexing work. |

### 8.2 — Local discovery and PDF delivery readiness

The [local runtime modes](04-security-and-operations.md#local-sec-website-capability)
use the existing M1 API, worker, scheduler and Redis pool. No new service,
HTML activation, provider request or live test is required. Startup validates
explicit configuration. The regular application and its generated snapshot
omit SEC routes when disabled. See the [optional contract](#86--offline-contract-and-ci).

| GET /api/v1/sec/limits | Interpretation |
| --- | --- |
| Route absent (404) | SEC disabled. Do not treat other HTTP failures as disabled. |
| `browse_only` | Read discovery metadata, recent imports and individual status. No import formats. |
| `worker_unavailable` | Import mode without a matching recent delivery signal. No import formats. |
| `ready` | Only the advertised formats. Recheck at confirmation and retry. |

Use the server's document hint and refresh availability after a 503.
The [routes](../backend/src/investment_research/api/routes/sec.py) reject
unavailable confirmation and retry before calling the respective service.
Never infer transfer eligibility from a browser filename. Keep independent
worker verification and per-item rejection of unsupported formats.

The [signal](../backend/src/investment_research/infrastructure/sec_readiness.py)
expires after two scheduled repair intervals. Only a completed empty or
target-limited sweep without rejected receipts renews it. A broker failure,
invalid publication or deadline does not renew it. No import state is stored
in the signal. The [queue probe](../backend/scripts/sec_import_probe.py)
checks rejection before the first sweep and acceptance after it using
synthetic SEC responses. PostgreSQL tests check that denial creates no
outbox intent. These tests do not contact EDGAR or enable the website UI.

### 8.3 — Isolated HTML worker integration

The [queue verifier](../backend/scripts/verify_queue_recovery.py) first checks
PDF-only delivery and unsupported HTML rejection. A second application and
worker pair uses the same queue and local acceptance index with an explicit
test-only capability. The [probe](../backend/scripts/sec_import_probe.py)
replaces HTTPS with synthetic responses. The process loader never enables the test-only
capability. See [8.14.1](#8141--local-html-archive-import) for local delivery. The API reports `html_max_bytes` only for
the matching ready HTML worker (otherwise null). Require a known, positive
index size within the smaller of the configured upload bound and 4 MiB.
The worker independently verifies the selected filing, transfer and receipt.

1. Reuse scoped capture, outbox dispatch and the normal processing claim.
   The stored parser version selects the private HTML path. A worker without
   it must refuse the job before claiming or resuming indexing.
2. Verify active source, run and unexpired ownership before and after parser
   I/O and at chunk publication. A transient parser failure uses normal
   processing retries. A stale attempt cannot publish or fail its successor.
3. Keep the claim through lexical publication and hand the lease to the
   regular dense indexer. A duplicate delivery gets no ownership by replay.
   A captured review case retains diagnostics and reports processing
   `FAILED` with `SEC HTML requires review`, without chunks or vectors.
4. Require the mixed PDF and HTML positives to reach `SEARCHABLE` in the
   isolated index, the review case to stay excluded, one download per
   selected file despite confirmation replay, direct HTML reads denied and
   successful purge. [PostgreSQL coverage](../backend/tests/integration/test_sec_indexing_postgresql.py)
   also exercises parser retry and ownership replacement during extraction.

### 8.4 — Isolated mixed research

The isolated test uses explicit `test_html` composition with the local M1 acceptance index.
[8.14.2](#8142--local-sec-html-chat) covers the separate provider-backed path. The [transaction tests](../backend/tests/integration/test_sec_research_postgresql.py)
use synthetic HTML, PDF and pasted text with simulated providers.

1. Requalify lexical and dense hits against canonical workspace, filters,
   version and index configuration. Check ranked membership and extraction
   manifests together before generation. Apply the existing whole-candidate
   budget policy if the mixed unit catalog overflows.
2. The deterministic M1 generator proposes chunk ranges. Resolve each
   exact quote within one block, rejecting separators and cross-block ranges.
   Reload the selection before support and in the final answer transaction.
   A deactivated set cannot produce a citation.
3. Use the retained answer relationship or a live owner-bound temporary
   reference for [source reads](../backend/src/investment_research/api/routes/sec_evidence.py).
   Verify the original and return inert text only. Keep the existing
   [history and purge checks](../backend/tests/integration/test_sec_history_postgresql.py).
4. List stored HTML metadata with `original_url: null`. Keep raw downloads,
   direct uploads and external HTML answer generation disabled. The generated
   catalog schema reflects the nullable link. Client handling and external
   model integration are outside this isolated check.

### 8.5 — Recoverable import status

The [monitor](../backend/src/investment_research/infrastructure/database/sec_status.py)
selects at most 20 jobs before expanding their items in one PostgreSQL
statement. Pending, running and deferred imports precede settled imports.
Within each group sort by creation time and then import UUID, both descending.
Older imports remain readable by ID. Both reads work without worker readiness
and never contact EDGAR, enqueue work or consume a retry.

- Use the first available item label for a summary. Labels identify the
  selected CIK, accession, filing date, document type and decimal sequence
  string. They describe the selection even before worker verification.
  Suppress unavailable source labels. Exclude filenames, confirmation keys,
  fingerprints and storage locations.
- Derive summary counts and status from the same surviving items as the
  detail view. Use original positions for retries even after partial purge.
  A fully purged job disappears. A foreign workspace sees no entry.
- After a lost response, replay only the same request UUID and identical
  ordered selections. Never reconstruct a confirmation from summary labels.
  Closing the panel leaves committed work intact.

See the PostgreSQL tests for [reload and replay](../backend/tests/integration/test_sec_routes_postgresql.py),
[ordering](../backend/tests/integration/test_sec_import_status_postgresql.py) and
[purge](../backend/tests/integration/test_sec_purge_postgresql.py).

### 8.6 — Offline contract and CI

The [exporter](../backend/scripts/export_openapi.py) generates a separate
`sec-openapi.json` from the SEC and evidence routers. It describes nine
discovery and import operations plus two isolated HTML evidence reads.
Generated types describe possible responses. Runtime limits and server
authorization still determine which operations are available.

The [contract test](../backend/tests/unit/test_openapi_contract.py) compares
the optional paths and schemas with the actual application configurations.
CI checks both snapshots and both TypeScript declarations using the
[developer commands](development.md#update-api-contracts). PostgreSQL tests
exercise scoped replay, retrieval, evidence and purge. The offline Docker
[queue probe](../backend/scripts/sec_import_probe.py) also checks recent
jobs, partial results, catalog download restrictions and removal after purge.
Each worker application registers its own processing executor so the HTML
test worker cannot inherit a PDF-only handler from an earlier application.

### 8.7–8.9 — Website discovery

The [typed client](../frontend/src/lib/api/sec.ts) reads runtime limits when
**New document → SEC EDGAR** opens. Use the existing [browse overlay](04-security-and-operations.md#local-sec-website-capability)
for local metadata access. No search runs automatically on startup or panel open.
The [issuer search](../frontend/src/features/archive/sec-company-search.tsx)
requires an explicit choice even for an exact match. Editing a query or changing
issuer, filters or source invalidates pending responses. Preserve ordinary page
boundaries and [interrupted history](#block-494--replayable-filing-search-continuations)
as separate actions. Keep already displayed rows on a recoverable failure.
An expired checkpoint requires a fresh search with the same filters.
The [browser tests](../frontend/e2e/sec-workspace.spec.ts) use simulated metadata.
Document selection and confirmation remain separate from discovery.

### 8.10 — Document selection

Opening **Documents** loads the index for that issuer, accession and filing
date only. Filings without a primary filename remain unavailable. Collapse
cancels the manual read. A new search or issuer change cancels pending reads
and discards the indexes. Successful reads are shared across the loaded pages
of one search, including manual expansion and exhibit filtering.

The optional EX-99.1 and EX-99.2 filters match exact non-primary index types
with OR semantics within the form and date results. Show matching documents
directly using the same selection and eligibility checks. Check up to 25
eligible filings at a time, sequentially through the existing SEC endpoint.
Report unavailable and skipped indexes separately. Pause on throttling and
require explicit retry for failed indexes. Clearing all document filters cancels
the scan. Filtering does not retrieve originals or confirm an import.

The [selection](../frontend/src/features/archive/sec-selection.ts) belongs
to the open SEC panel. Keep one ordered draft across pages, filters and
issuers. Derive checkboxes and per-filing counts from it. Keep the requested
CIK for joint filers. Project only the six selection fields for later
confirmation. Reject conflicting dates, sequences or filenames within the
same issuer and filing. Reserve room for the request UUID when checking
the manifest byte limit. Removal remains available at either limit.

Require ready delivery, an affirmative server hint and a supported format
before adding a row. Respect the advertised HTML size limit. Browse-only
and unavailable workers still allow metadata reads. Closing or switching
sources discards the draft. No selection event submits an import or changes
chat scope.

### 8.11 — Import confirmation

Review the ordered documents before submission. Editing the selection and
closing the review create no work. **Confirm import** checks fresh limits,
delivery readiness, formats, HTML sizes, item count and request bytes before
posting to `/api/v1/sec/imports`. Worker-side index verification remains
mandatory. The [runtime modes](04-security-and-operations.md#local-sec-website-capability)
require explicit local activation for each supported format.

The [confirmation snapshot](../frontend/src/features/archive/sec-confirmation.ts)
binds one UUID to the ordered selection and reviewed company groups.
Each source still contributes only its six identifiers. Block repeated clicks during both the readiness check
and submission. A definitive first rejection leaves the draft available.
Refresh availability after HTTP 503. On a lost or malformed response,
keep the request locked for explicit identical replay. A rejected replay
cannot by itself establish the outcome of an earlier request.

Keep the pending snapshot or accepted job ID in page memory across panel
closes and source changes. Never automatically resubmit. A full reload
discards page state. Rediscover committed jobs using the scoped history
in 8.13. Acceptance confirms job admission only. Exercise these paths with simulated responses in
the [browser suite](../frontend/e2e/sec-workspace.spec.ts).

### 8.12 — Import progress

Read the accepted job via `GET /api/v1/sec/imports/{import_id}` when the SEC
panel is open. Use the latest validated snapshot for totals, labels and
original item positions. Count captured, already-present and failed items
as settled. Report search readiness and processing failures separately
among saved versions. Show server-scheduled retries with their UTC time.
Use a numbered fallback when a label is withheld.

Check active imports or processing every two seconds. Allow ten seconds
for a saved version without a processing state. For a scheduled retry,
wait until the earliest due time within a two-to-thirty-second interval.
The shortest applicable delay wins. Stop when all stages are terminal.
Closing or changing the panel cancels reads and timers. Reopening it
resumes observation of the retained ID. Clear stale results on errors,
stop on 404 and allow a manual status refresh after other read failures.
Status checks never submit work, change the chat selection or trigger delivery.

Verify [timing and totals](../frontend/tests/sec-progress.test.mjs),
[response validation](../frontend/tests/sec-api.test.mjs) and
[browser transitions](../frontend/e2e/sec-workspace.spec.ts) with simulated
data. Existing runtime activation gates remain in force.

### 8.13 — Recent imports and selective recovery

Open **Recent imports** on demand. Preserve the server order and limit from
[8.5](#85--recoverable-import-status). Opening a job reads current details by
ID through the same progress view as a new confirmation. Returning to the
list fetches it again. Keep the current draft or confirmation separate from
history, including an uncertain request and its original replay key.
After a page reload, only committed jobs can be rediscovered.

Allow history reads during browse-only operation or worker unavailability.
While delivery is ready, offer checkboxes only for items with `can_retry`.
Clear selection when the eligible set changes. On **Retry selected**, stop
polling, recheck readiness and read the job again. If any selected position
is missing or ineligible, send nothing. Otherwise submit those original
positions once to the same job. The server enforces the
[manual allowance](#block-59--read-import-progress-and-retry-selected-failures)
and capacity transactionally. Resume status reads after submission, including
an uncertain response. Never replay a retry automatically.

The [recovery tests](../frontend/tests/sec-recovery.test.mjs) cover sparse
positions, cancellation, stale selection and response errors. The
[browser suite](../frontend/e2e/sec-workspace.spec.ts) covers reload, read-only
history, draft preservation, selective retry and lost responses.

### 8.14 — Archive integration

The open progress view compares saved document IDs, versions and processing
states across validated snapshots. On change, reload the canonical catalog
with its existing filters. Retry bookkeeping alone does not invalidate the
catalog. Returning to a job reads current status again. Closing the SEC
panel still stops its reads. No separate background observer runs.

Automatic import refresh revalidates exact selected and focused versions
across pages. Preserve the active chat, question and filters. Never add an
import to an explicit selection. Keep the existing all-documents and
filter-based scopes dynamic. Missing versions cannot widen a selection.

The catalog advertises `html_filter_enabled` only when HTML archive reads
are enabled. Filter by stored format before pagination. Keep disabled
runtimes’ rejection of `media_type=text/html`, PDF/text upload constraints
and raw HTML download prohibition. Display HTML details for entries with
`original_url: null`. Suppress original actions for HTML passages and title
hits with `original_available: false`, even when catalog rows are absent.
Use canonical publication dates and reviewed company assignments only.
This block does not activate live HTML delivery or external providers.

Verify the [route](../backend/tests/unit/test_document_listing_routes.py),
[mixed PostgreSQL reads](../backend/tests/integration/test_sec_research_postgresql.py),
[scope restoration](../frontend/tests/document-catalog.test.mjs) and
[desktop behavior](../frontend/e2e/sec-workspace.spec.ts) with synthetic data.

### 8.14.1 — Local HTML archive import

The [local opt-in](development.md#local-sec-html-import) enables selected SEC HTML
and PDF delivery in the provider-backed M1 development containers. Enforce
the [local runtime requirements](04-security-and-operations.md#local-sec-website-capability)
and recheck the matching delivery lease. Preserve the 4 MiB transfer and
original ceilings, private admission, extraction, scoped chunking and budgeted indexing.
Keep the default, discovery, PDF and isolated test configurations separate.

Expose only inert HTML catalog entries and archive search results. Preserve
PDF and text chat retrieval, generation and verification for every model pair.
Prevent unsupported explicit chat selections from silently broadening scope.
External HTML answers need a compatible generation and citation path before activation.

Verify the overlay, startup guards, model composition, synthetic Docker import,
scope and browser flows. After local activation, check readiness and the model
list through the web port without submitting a live import or model request.

### 8.14.2 — Local SEC HTML chat

The [optional chat overlay](development.md#local-sec-html-chat) enables mixed research
on the local M1.5 API. It preserves the import worker, isolated parser and 4 MiB limit.
The archive-only overlay keeps its previous behavior. Only eligible HTML catalog
entries with `html_chat_enabled: true` and searchable status can be selected or
focused for chat. Verify eligibility again on the server for every use.

Requalify the selected candidates and their complete mappings in a short read scope.
Split each original block into citable units before assigning request-local aliases.
Keep separators in the model context only. Resolve selected aliases into candidate
ranges and replay each against one source block for support and final persistence.
Keep legacy PDF/text IDs, provider accounting and whole-candidate budget trimming.
Reuse retained and temporary source routes. Never offer an original HTML link.

Verify mixed generation, batch support, stale source rejection and citation replay
with simulated providers and PostgreSQL. Exercise both website capabilities, malformed
locators and saved chat citations in offline tests. Check local startup and routes
without a paid question or a new filing download.

### 8.14.3 — Retry processing

This local M1 action is independent of SEC transfer retries and the future M2
stage API. It covers saved SEC HTML, PDF and pasted text. Read
`GET /api/v1/processing-runs/by-version/{version_id}/retry` for current status and
an optional confirmation containing the failed run ID and attempt. Only an
explicit user action may POST that confirmation to the same path. Return 202
for committed intent, 404 for inaccessible versions and 409 for stale or
ineligible attempts. After a lost response, read status without repeating the POST.

Lock the active document, newest run and latest delivery in the workspace.
Require active chunks, matching M1 index configuration, published delivery and
remaining execution and delivery allowances. HTML also requires enabled access
and approved extraction. Only allow recorded embedding configuration rejections
with no successful or uncertain batches. Never infer eligibility from UI text.
Preserve existing reservations and apply normal accounting on the next attempt.

Atomically record an immediately reclaimable indexing lease and the next
processing outbox generation. The scheduler and worker handle delivery and claim.
Do not reset counters, call EDGAR, parse the original again or change chat scope.
Test concurrent confirmations, stale attempts, unavailable providers, inactive
outputs and reuse of identical inputs across all three formats in PostgreSQL.
Test import status and document details, including lost responses, in Chromium.

### 8.14.4 — Reviewed SEC company groups and display titles

Enrich public issuer search results with scoped groups only after reading
the public directory. Keep local metadata out of the provider cache.
At review, show one group per CIK. Prefer the remembered company, suggest
exact ticker or normalized name matches and require a choice on ambiguity.
For a missing company, prefill an editable name and ticker. Confirmation
creates the group and imports in the same admission transaction. These
company preferences survive failed transfers and individual document deletion.
Do not create a company during browsing. Reject stale or foreign choices.

On verified capture or reuse, apply [ADR-0023](adr/0023-sec-document-identity.md)
and preserve manual edits. The catalog, archive search and citations share
a display title for a single matching issuer and linked company. Use the
local name, English form label and filing month (YYYY-MM), plus the exhibit
code for attachments. Retain the immutable version title for fallback and
lookup. No original, embedding, publication date or citation span changes.

### 8.14.5 — Retry reviewed SEC HTML

Extend the [processing retry](#8143--retry-processing) endpoint with an
explicit `action` of `reparse_html`. A missing or null action retains the
embedding-only behavior. Show a fixed explanation in document details
and import progress. Distinguish formatting, mostly excluded text and
insufficient text with omitted images. No image fetching or OCR.

Offer one manual upgrade from v3.5 to the [current parser](adr/0024-sec-html-isolation.md)
only for an active, bound SEC original with matching diagnostics, no
published chunks, no provider work on that run and unsupported inline CSS
as the only blocking warning. Require enabled M1 processing, HTML access,
a published delivery and remaining allowances. Recheck under the source
and document locks. Reject stale, duplicate or wrong-action confirmations.

Atomically enqueue a fresh processing run for the same version and return
its new ID in `CAPTURED`. The worker verifies and parses the saved original.
No new SEC transfer occurs. Normal embedding charges may apply only after
a successful extraction. A failed upgrade cannot repeat this parser retry.
After an interrupted POST, read the latest run by version without resubmitting.

### 8.14.6 — Preserve superscript digits in SEC HTML

Apply the [v3.7 extraction rules](adr/0024-sec-html-isolation.md) to new
extractions. Check amounts, years, percentages, linked markers, exponents,
iXBRL and table cells against explicit synthetic expectations. Validate the
serialized result including block hashes and code point offsets. Preserve
ordinary inline digit joins. Keep previous results immutable and retain
the v3.5-only formatting retry. Search normalization, corpus measurement
and reprocessing published versions are separate work.

### 8.14.6.1 through 8.14.12 — SEC HTML v3.8 validation

Use [ADR-0024](adr/0024-sec-html-isolation.md) for admission, visibility
and publication rules. The v3.8 browser comparison is a candidate-text
check. Measure publication losses separately. Do not equate retrieval
eligibility with a correct interpretation of each table or financial fact.

- **8.14.6.1–7.** Preserve raised amounts through lexical normalization.
  Withhold ambiguous positions and struck text. Compare numeric signs,
  percentages and tokens strictly. Additional diagnostic categories explain
  effects of superscript folding and joined boundaries without changing scores.
- **8.14.8.** Of 24 archived test originals, 21 passed the strict Chromium
  check. IREN table tokens matched only after folding raised digits, Boeing
  prose only after joining boundaries. Alphabet matched numerically but
  required review. Final offline replay admitted 23 reports including eight
  partial reports (132 withheld blocks). Eligible candidate characters
  numbered 2,912,536 of 3,264,450. No automatic release on diagnostic matches.
- **8.14.9.** Keep 4 MiB. The isolated 25 MiB trial with 600,000 nodes,
  2,000 tables, 100,000 cells, 200,000 slots and 100,000 candidates
  did not pass. C and MSFT reached the pattern cap, MET required review
  and ASML exceeded the candidate cap. Peak RSS reached 257,896 KiB
  during this incomplete trial. These figures do not qualify a larger
  worker protocol, database manifest or production limit.
- **8.14.10–11.** Split long cells and list entries only at normalized
  spaces. Count hidden document text separately from technical markup.
  Bound local pattern groups and include ancestor presentation in their
  identity. Pattern overflow now retains a review result. No LLM is used.
- **8.14.11.1 (historical, extended in 8.14.15).** Initially only a read-only metadata preview was available. In a
  configured local M1.5 SEC chat API container the module
  `investment_research.sec_reprocess_preview` accepts `--version-id`
  for one active, searchable HTML version. Show existing block counts,
  parser versions and remaining workspace budget. No original read,
  price forecast, submission or reservation. Keep published runs immutable
  until [atomic promotion](15-m2-contracts.md) is available.
- **8.14.12.** The opt-in expanded sample used at most one document
  per accession in a separate ignored directory. Of 50 attempts, four
  reached a cell or slot limit and one reached the table limit. Retained
  45 admitted originals. Final offline replay admitted 38 for text use,
  including 21 partial reports (458 withheld blocks), with seven reviews.
  Eligible candidate characters numbered 5,802,365 of 7,255,458 among
  the retained files. This is a bounded convenience sample, with no
  Chromium, indexing or model calls on the expanded sample.

For offline reproduction, build the local parser image from this revision.
From `backend/`, run `uv run python -m scripts.verify_sec_corpus --audit`
and repeat with `--expanded`. The initial manifest counts describe collection
time. The last line reports the current audit. Keep live collection,
annual trials and Chromium evaluation separately authorized and outside CI.

### 8.14.12.1–8.14.13 — Pattern grouping and Luna pilot

Use [ADR-0024](adr/0024-sec-html-isolation.md) for v3.9. Count distinct
fingerprints per file before discarding full-review diagnostics. Sum the
per-file counts across each sample. Reuse the same retained bytes and
exclude the five rejected transfers from character counts.

| Offline replay | Observed groups v3.8 → v3.9 | Files over cap | Eligible reports | Eligible candidate characters |
| --- | --- | --- | --- | --- |
| Original 24 | 27 → 22 | 0 → 0 | 23 → 23 | 2,912,536 → 2,912,536 |
| Expanded 45 retained of 50 attempts | 406 → 198 | 2 → 0 | 38 → 40 | 5,802,365 → 6,501,958 |

KO 10-K fell from 83 to 24 groups and PEP 10-Q from 73 to 29.
The parser still withheld 231 and 111 blocks respectively. Grouping
alone brought both under the cap. Synthetic controls exercised actual
overflow, full-review precedence, damaged mappings and nested exclusions.
The earlier browser discrepancies and annual limits remain open. No new
browser or annual download was part of this comparison.

The expanded sample produced 752 ambiguous lifted runs without adjacent
digit detection, eight with it and 92 negative indents with spacing
declarations. These are occurrences, not confirmed parser errors.
The opt-in [Luna pilot](../backend/scripts/sec_css_luna.py) compared fixed
synthetic layout descriptions and predeclared labels in one local budgeted
ranking call. No archive passages, raw styles or expected labels were sent.
One technical research request owns the ledger entry. The local check
reserved at most 815 micro-USD against a 50,000 micro-USD experiment cap.
The call used 471 input and 108 output tokens at an estimated 102 micro-USD.
All 12 choices matched, including both marker controls. This small synthetic
result does not establish safety on real filings or measure recovered text.
Keep the model out of publication. An independently labeled holdout with
ambiguous and unsafe cases is needed before evaluating a production fallback.

### 8.14.14 — Offline evaluation of observed CSS categories

The one-shot `sec_css_luna --observed` experiment sent twelve manually
abstracted feature descriptions without text or raw CSS. One ledger entry
recorded 456 input and 108 output tokens (100 micro-USD estimated).
All twelve choices matched the predeclared labels. These were categories
from the same sample, not independently reviewed individual blocks.

Replay with `verify_sec_corpus --audit --suggestions 110000000003` and
the corresponding `--expanded` audit. Codes in case order represent review
(0), keep (1), raise (2) and exclude (3). Only the first two keep decisions
can simulate relaxing an ambiguous upward shift on a mark or ordinal suffix.
Require matching local shape, preceding digit for suffixes, no listed
clipping flags, unchanged candidate blocks and no new exclusions.
Never simulate a release for whole-document review.

| Retained sample | Eligible documents | Withheld blocks | Potential additional blocks | Additional characters |
| --- | ---: | ---: | ---: | ---: |
| Original 24 | 23 | 132 | 19 | 8,889 |
| Expanded 45 | 40 | 800 | 55 | 6,885 |

The simulation changes no archived output or eligibility decision.
The two deterministic rules explain the entire potential gain. Keep Luna
out of ingestion and publication. A per-document model call has no
demonstrated incremental benefit here.

### 8.14.15 — Confirm one local SEC HTML upgrade

The local M1.5 SEC chat command `investment_research.sec_reprocess_preview`
with `--version-id` remains read-only. Check `active_run_id`, `pending_run_id`,
the parser change and the remaining budget. Only explicit `--confirm-run`
with that active ID and `--request-id` with a caller-generated UUID submit
one upgrade. Reuse the same IDs after an uncertain response. Submission
can incur normal embedding charges. The worker reserves costs separately.
There is no batch, startup action or automatic retry of a failed upgrade.

Follow the [domain contract](03-domain-model.md) for staging and promotion.
Use the isolated PostgreSQL tests for submission, failure, switch and saved
citations. A deployment needs migration 0041 and matching worker and API
versions. This local command does not activate the broader M2 version API.

### 8.14.16 — Deterministic lifted markers

Apply the two bounded marker rules from 8.14.14 in v3.10 under
[ADR-0024](adr/0024-sec-html-isolation.md). Verify exact block text, offsets,
ancestor exclusions, mixed risks, previous parser pairs and offline coverage.
Do not start archive upgrades or call a model.

The isolated v3.10 replay of the same 69 retained originals matched the
v3.9 simulation. Withheld blocks fell from 132 to 113 in the original sample
and from 800 to 745 in the expanded sample. Eligible characters increased
to 2,921,425 and 6,508,843 respectively (+15,774 overall). Usable counts
remained 23/24 and 40/45. Two expanded reports moved from warnings to
success. Six reports still require review. The totals compare parser
outputs and do not establish browser visibility or financial correctness.
The simulation above describes v3.9 only. Current audits already include
the rules and count no further recoveries from those two choices.

### 8.14.17 — Confirm upgrades in document details

For searchable SEC HTML with the HTML research capability, **Preview
reprocessing** reads `GET /api/v1/processing-runs/by-version/{version_id}/reprocess`.
Show stored and target parser versions, current published and withheld
block counts and remaining monthly budget. Preview is free and does not
predict new coverage or final cost. Current, pending and exhausted-budget
states cannot submit. Cancel without a write.

Only **Confirm reprocessing** sends a POST to the same route. Bind the
caller-generated request UUID to the active run, version and expected
parser. A stale target requires a fresh preview. Apply the same workspace,
source, budget, delivery and promotion rules as 8.14.15. After a response
or connection loss read the preview again. Poll only while a replacement
is pending. Never automatically repeat a POST or replace the active status
with an in-progress or failed candidate. Reopen the preview to resume
tracking after navigation. Browser checks use synthetic documents and
intercepted requests.

### 8.14.18 — SEC Reading View

Open the current processed SEC HTML document from the archive and navigate
from a citation to its exact immutable run. Use a scoped, paginated block
reader. Recheck document access, deletion and citation eligibility on each
request. Never silently substitute the latest run for a historical citation.
Render application-owned text components with headings, paragraphs and
cell coordinates where available. Show omitted ranges explicitly, including
the beginning and end. Provide scrolling, in-document search across pages,
and a highlight and jump to the cited range. Do not join matches across
gaps or infer financial relationships from cell positions.

Test repeated passages, Unicode, withheld intervals, reprocessing, missing
or deleted sources, foreign workspaces and safe rendering in the browser.
Reuse stored text without embedding or generation. Original HTML rendering,
external resources, images, OCR and original-file downloads remain excluded.

The archive route requires the current searchable run. Saved and temporary
citation routes reuse the evidence checks and default to the page containing
the cited block. Each zero-based page carries up to 400 published blocks,
the original ordinals and the preceding published ordinal. The API checks
the manifest and original checksum again on each request. The client rejects
mixed runs or discontinuous pages and hides the text on a failed load.
Literal search loads all pages into the open reader and respects paragraph
continuations. Only the selected occurrence is highlighted. See the
[archive controls](../frontend/src/features/archive/README.md#sec-reading-view).
PostgreSQL and browser regression tests use synthetic sources.

The frontend derives spacing, heading styles, list indentation and sentence
breaks from unchanged reading units. It intersects highlights with each
display segment. After loading a page it groups adjacent cells by physical
table and row and preserves the visible source position. The unique most
common value count among at least two numeric rows sets a visual width.
Exclude year headings and incomplete rows from this vote. Keep signs and
values separately searchable even when drawn together. Only complete rows
and headings with the matching count align. Show uncertain rows and omissions
across the width or use plain text if the table has no clear grid. Assignment
by count is for display only and infers no financial relationship. Search,
retrieval, citations and model input do not consume the layout. The separate assignment in
[ADR-0032](adr/0032-assign-sec-table-values.md) uses the spans of the original table instead.

### 8.14.20 — SEC import awareness

Attach a nullable archive status to each filing index entry. Resolve retained
files in one PostgreSQL statement per accession within the authenticated workspace,
using exact filenames and active current versions. Exclude claims and pending
deletions. Use the same public processing order as the archive to distinguish
`PROCESSING_FAILED` from other `ARCHIVED` originals. Keep import eligibility
independent so a joint issuer can still be verified. Import-time verification
remains authoritative. No extra SEC lookup is needed for an open index.

Show the status and counts in the [import panel](../frontend/src/features/archive/README.md).
The optional hide filter intersects the existing exhibit filters and uses their
bounded index scan, including previously unopened indexes. Suppress empty
matches without changing the draft. A new search refreshes the snapshot.

### 8.14.22 — Optional SEC company selection for manual documents

Reuse issuer discovery and the workspace CIK preference for PDF capture, pasted
text and later company edits. Review new links before submission. A lookup
does not fetch filings or send document content. Local choices and unassigned
uploads remain available independently of SEC discovery. See the
[assignment contract](03-domain-model.md) for transaction boundaries.

### 8.14.23–8.14.26 — Standard sections

In layout v2, classify only the last 64 published SEC HTML blocks, independently of page
size. Recognize an About heading with an adjacent self-description, explicit
contact labels with email addresses, and legal notices with corroborating
language. A page number can interrupt a legal sentence. Keep tables, gaps
and ambiguous passages intact. A forward-looking heading alone never
suppresses an outlook. These are bounded English heuristics. Mixed blocks,
inline headings, stylized or unusually long footers may be missed.

Keep the immutable extraction, including the original About passage, available
for citations. No profile is populated in this step. The [v2 layout](adr/0025-sec-html-chunk-mapping.md)
filters before indexing. A layout-only upgrade is available through the
same preview, budget and confirmation as a parser upgrade. No bulk rewrite.
Existing search results retain their prior layout until successful promotion.

Reading pages return a `standard_section` flag even for prior layouts.
A legacy page overlapping the tail verifies up to 64 additional manifest entries
without returning adjacent pages. Keep the cited paragraph visible even
when collapsed. Preserve all withheld-range notices.

After authorization, rebuild the local parser and audit both existing
samples without network access in the parser. Only aggregate counts leave
the parser. The check rejects invalid counts and complete loss of a
previously publishable document. Counts alone do not measure precision.

```shell
docker compose build parser
uv run --directory backend --locked python -m scripts.verify_sec_corpus --sections
uv run --directory backend --locked python -m scripts.verify_sec_corpus --sections --expanded
```

### 8.14.26.1 — Compare section candidates offline

With the same local parser image and an approved offline replay, run
`uv run --directory backend --locked python -m scripts.verify_sec_corpus --section-quality`.
The command checks both SEC manifests, validates identity, size and digest,
and compares all published blocks with the production footer labels.
It never opens the personal archive. No network, model or raw text output.

Read each sample separately. The groups are primary documents and EX-99
exhibits. Except for `published` (block count), metrics count documents.
`candidate` indicates a broad signal, `filtered` a production label, and
`matched` both on the same block. Unmatched signals can be outside the
window (`early`), in a tail cell (`table`) or elsewhere in the tail (`tail`).
These categories can overlap within a document. `forecast_check` flags a
possible projection in a filtered block. `review_only` reports documents
without published blocks alongside their warning categories. No signal
is a ground-truth label or permission to change indexing rules.

### 8.14.26.2–8.14.26.6 — One document-wide refinement

The v2 baseline covered 69 retained SEC originals (52 primary documents and
17 exhibits). Of these, 63 published 144,836 blocks in total. Five documents
had exclusions (eight About, five legal and two contact blocks). Seven of
nine About candidates in the expanded exhibit set occurred before the tail.

[Layout v3](adr/0025-sec-html-chunk-mapping.md#document-wide-standard-sections-in-v3)
introduced document-wide labels. Check whole paragraphs including continuations.
Require adjacent descriptive language after About, a labeled email for contacts,
and legal language with a notice or explicit introduction for disclaimers.
Keep uncertain passages, tables, gaps and possible forecasts. Quoted terms
in a legal glossary alone do not constitute a forecast. A heading does not
hide everything that follows. These English rules may miss mixed sections.
PDFs, pasted text, profile creation and automatic reprocessing are out of scope.

### 8.14.27 — Diagnose review-only filings

The baseline had six review-only documents with `unsupported_css`. One also
reported `mostly_excluded`. The parser can consolidate local warnings into
`unsupported_css` on global review. Therefore the warning alone cannot
identify a CSS property or establish that a document is safe to release.

After rebuilding the parser image, run the approved `--section-quality`
command above once for both manifests. Compare `affected_v2` and
`affected_v3`, per-category `*_v2_blocks` and `*_v3_blocks` on identical
published text. Check the published total, review counts and `forecast_check`
before acceptance. Only review-only documents contribute `css_*` categories.
Each category counts documents, not elements. Multiple causes may overlap.
Keep review decisions unchanged. Investigate differences before release.

The paired replay preserved 144,836 published blocks across 63 of 69 SEC
originals. Eight filings had v3 labels, up from five in v2. About blocks
stayed at eight, contacts increased from two to six and disclaimers from
five to six. No forecast signal fired on a filtered block. The original
exhibits lost three disclaimer labels while the expanded primary sample
gained four. Aggregate counts cannot establish whether those changes were
correct. Keep this difference visible during acceptance.

All six review-only filings had an indent diagnostic. One also had tiny
font. Position, strikethrough and transform each occurred in one filing.
These counts can overlap. They do not prove which rule triggered review.

### 8.14.28–8.14.32 — Evaluate remaining review cases

With separate approval for the local corpus and isolated browser profile,
run the following command using the current local parser image.

```shell
uv run --directory backend --locked python -m scripts.verify_sec_reviews --offline --chromium
```

- **8.14.28.** Verify both manifests and bind every observation to its original
  and parser version. Inspect direct review causes before warning consolidation.
  Report local exclusions separately. Group direct CSS decisions by issue,
  element, text contribution, geometry and spacing on the element or its
  ancestors. These groups are diagnostic categories. Never reuse them as
  evidence of rendering equivalence.
- **8.14.29.** Only previously untested, distinguishable patterns with an
  independently checkable outcome qualify for an opt-in Luna experiment.
  Predeclare controls and expected handling. Send only abstract features.
  Keep existing budget reservation, one-shot accounting and no automatic
  retries. Never send text, paths, digests or raw CSS.
- **8.14.30.** Collect the independent Chromium reference in the same offline
  command to avoid another corpus run. The baseline had one plus five
  review-only documents. Replays require the exact expected remaining
  identities for the selected revision and the synthetic preflight. Compare
  full candidate prose, tables and numbers. Browser text agreement alone cannot
  confirm that visually clipped or struck text is safe.
- **8.14.31.** Compare against fixed rules on the same validated inputs. Count
  recovered documents separately from recovered blocks. Missing references,
  unresolved numeric differences and remaining independent review causes
  cannot count as recoveries.
- **8.14.32.** Retain deterministic publication under ADR-0024 unless an
  independent evaluation demonstrates incremental benefit and safe handling
  of negative controls. A runtime model would require a separate architecture
  decision and activation approval. The diagnostic has no publication path.

#### v3.10 review results and fallback decision

The isolated replay identified these direct causes before local warnings
were consolidated. Chromium 153.0.8010.12 compared all candidate blocks,
including those that would remain withheld on partial success.

| Case | Direct reason | Locally withheld blocks | Browser comparison |
| --- | --- | ---: | --- |
| 24-19 | One indent on a text-free div | 1 | Exact prose, tables and numbers |
| 45-4 | One indent on a text-free div with spacing | 8 | Exact prose, tables and numbers |
| 45-6 | Two indents on text-free divs | 6 | Exact prose, tables and numbers |
| 45-15 | 23 transforms on spans contributing text | 63 | Exact prose, tables and numbers |
| 45-16 | Two tiny-font warnings with geometry | 3 | 2,084 prose characters missing, nine extra, raised-number discrepancy |
| 45-25 | More excluded than visible text | 21 | Exact prose, tables and numbers |

All six had exact table coverage and table numbers. The three text-free
indent cases have a deterministic testable condition. Text agreement cannot
establish transformed element geometry. The tiny-font case fails the reference
and the final case has a separate document-wide exclusion guard. No group
qualifies for a new model call under 8.14.29. The comparison supplies no
evidence of incremental recovery through Luna. Keep the model fallback disabled and
retain all local exclusions. No paid calls or archive updates were made.

#### v3.11 text-free div recheck

Apply only the [text-free div rule](adr/0024-sec-html-isolation.md).
A separate offline check binds the six v3.10 originals to the previously
compared digests. Require unchanged candidate counts and character counts,
exact warning counts for empty indents, and 1, 8 and 6 local exclusions
respectively for the three affected filings. The other three must stay
under global review. This test neither replays the other 63 originals nor
reprocesses saved documents. Build the separate image with network access
for missing dependencies. The parser runs with networking disabled.

```shell
docker build --target parser -f backend/Dockerfile -t investment-research-sec-311-check:local backend
uv run --directory backend --locked python -m scripts.verify_sec_reviews --offline --recheck-six
```

**8.14 acceptance passed.** The isolated v3.11 recheck matched all six
expected outcomes. The three newly eligible filings published 12,474 blocks
in the test and withheld 15. No archive documents were reprocessed.

| Case | Filing | Result | Published blocks | Locally withheld blocks |
| --- | --- | --- | ---: | ---: |
| 24-19 | Alphabet 10-K | SUCCESS_WITH_WARNINGS | 5,080 | 1 |
| 45-4 | Netflix 10-Q | SUCCESS_WITH_WARNINGS | 3,442 | 8 |
| 45-6 | Netflix 10-K | SUCCESS_WITH_WARNINGS | 3,952 | 6 |
| 45-15 | Oracle 10-Q | REVIEW_REQUIRED | 0 | 0 |
| 45-16 | Oracle EX-99.1 | REVIEW_REQUIRED | 0 | 0 |
| 45-25 | IBM 10-K | REVIEW_REQUIRED | 0 | 0 |

Global review suppresses the entire filing before local exclusions are
published. Combining these results with the 63 previously eligible files
gives 66 of 69 (95.7%) across the two runs. Only the six cases above were
retested with v3.11. The desktop gate remains separate.

### 8.15 — Desktop gate

Run `pnpm check:full` with Docker available, including PostgreSQL, the
isolated parser and the synthetic M1 browser suite. Verify the SEC dialog
preserves PDF and paste drafts, and the reader toggles standard sections
without losing withheld notices. Check the cross-page PostgreSQL case and
the v2/v3 corpus comparison above. Do not advance to Step 9 on partial checks.

### Implementation order and gates

| Block | Deliverable | Exit check |
| --- | --- | --- |
| 8.2 | Explicit local configuration and capability reporting | Disabled startup remains usable. Inconsistent API/worker settings cannot accept work. No startup SEC requests. Check Host, Origin, CSRF and isolation. |
| 8.3 | Gated worker and HTML processing integration | Synthetic HTML and PDF through actual dispatch, extraction, indexing and cleanup. Exercise unsupported siblings and review-required outcomes. |
| 8.4 | Gated research, source and archive reads | Synthetic mixed search with simulated providers, scoped saved and temporary citations, stale-index rejection, safe catalog and deletion. |
| 8.5 | Recoverable import status | Reload, lost response, partial failure, sparse positions and foreign-workspace denial. |
| 8.6 | CI and API contract | Verify backend, PostgreSQL, disposable Docker and generated contracts without live dependencies. |
| 8.7–8.9 | Typed client, workspace entry, company and filing search | Reject stale responses. Distinguish ordinary pages from incomplete history. |
| 8.10 | Document selection | Select primary documents and exhibits independently across filings. |
| 8.11 | Import confirmation | Recheck readiness, prevent duplicate submissions and replay uncertain requests with identical identifiers. |
| 8.12 | Import progress | Show per-item outcomes and distinguish archive capture from search readiness. Prevent overlapping or stale status reads. |
| 8.13 | Recent imports and selective recovery | Reopen jobs after reload and retry only eligible failures by original position. |
| 8.14 | Archive integration | Refresh the archive while preserving chat scope. |
| 8.14.1 | Local HTML archive import | Opt in to bounded delivery and searchable text while preserving PDF and text chat. |
| 8.14.2 | Local SEC HTML chat | Explicit M1.5 opt-in, block-scoped quotes, support checks and inert saved and temporary citations. |
| 8.14.3 | Retry processing | Resume rejected embeddings once per confirmed attempt using active chunks and bounded delivery. |
| 8.14.4 | Reviewed issuer groups | Verify scoped creation, replay, group reuse, manual removal and consistent display titles. |
| 8.14.5 | Retry reviewed SEC HTML | Check CSS visibility, sparse documents, version matching, concurrent submissions and lost responses. |
| 8.14.6 | Preserve superscript digits | Verify amounts and markers remain distinct in canonical blocks and the worker response. |
| 8.14.6.1–8.14.12 | Validate v3.8, local exclusions and preview | Keep strict discrepancies visible and retain size limits until all gates pass. |
| 8.14.12.1–4 | Count and normalize local CSS groups, separate diagnostic caps | Replay both local samples and verify full exclusion at both caps. |
| 8.14.13 | Diagnostic Luna pilot | Bound spending, score fixed cases and prohibit automatic publication. |
| 8.14.14 | Offline simulation | Bound model input and replay only fixed categories without publication. |
| 8.14.15 | Local single-version upgrade | Verify replay, isolation, failed indexing, atomic promotion and saved citations. |
| 8.14.16 | Lifted marks and ordinal suffixes | Preserve exact text, exclusions and historical references. |
| 8.14.17 | Document reprocessing controls | Preview one document and require confirmation before queuing it. |
| 8.14.18 | SEC Reading View | Browse eligible text and jump to the exact cited block without loading the HTML original. |
| 8.14.20 | SEC import awareness | Verify scope, deletion, processing failure, filters, selection and refresh after capture. |
| 8.14.22 | Optional company selection | Test shared PDF, text and edit choices, stale and foreign choices, rollback, and unavailable SEC discovery. |
| 8.14.23 | Footer classification | Preserve genuine projections, table cells and gaps. |
| 8.14.24 | Search layout v2 | Check lexical and embedding input, v1 compatibility and explicit upgrades. |
| 8.14.25 | Reading controls | Check page boundaries, toggling, search and historical citations. |
| 8.14.26 | Offline sample | Verify both retained samples and inspect section counts. |
| 8.15 | Desktop verification | Synthetic Chromium coverage, PDF and pasted-text regressions and complete step checks before Step 9. |

**8.1 exit.** The above inventory identifies the default exclusions and the
owners of each missing connection. The focused offline checks cover route
visibility, status, history, member citations, chunking and evaluation guards.
The [7.10 lifecycle](#710--offline-sec-research-lifecycle-in-ci) uses simulated
providers and test routes. The 24-document replay measures scoped lexical
queries only. Neither authorizes activation. Keep all new paths gated until
the [ADR-0024 conditions](adr/0024-sec-html-isolation.md#rollout-and-verification)
and [ADR-0025 rollout](adr/0025-sec-html-chunk-mapping.md#rollout) are met.
Live SEC access, paid evaluation and product activation require separate approval.

## Step 9 — Desktop acceptance

Run `pnpm check:full` from the repository root with Docker and the project
Chromium installation available. Use the disposable test stacks. No live SEC
credentials, model calls, local archive changes or product activation are needed.
The browser uses synthetic API responses. The PostgreSQL tests exercise the
application services with synthetic originals and simulated providers. These
are complementary checks, not a live browser-to-EDGAR run.

| Scenario | Evidence required |
| --- | --- |
| Primary 10-Q | [Desktop selections](../frontend/e2e/sec-workspace.spec.ts) send sequence 1 only. [History](../backend/tests/integration/test_sec_history_postgresql.py) verifies the archived digest, form and exact narrative span. The adjacent 12% cell remains separate. [Citation checks](../backend/tests/integration/test_sec_citations_postgresql.py) supply only the literal cell to the simulated evaluator for an unsupported dated claim. |
| 6-K exhibit | Send only EX-99.2, sequence 3. Reopen the retained passage through saved and temporary routes. [Indexing](../backend/tests/integration/test_sec_indexing_postgresql.py) verifies that reselection reuses the searchable version and its single processing run. |
| Cancel and mixed filings | Close review before confirmation with zero submissions. Confirming instead sends just the two selected exhibits. [Worker delivery](../backend/tests/integration/test_sec_execution_postgresql.py) checks reverse delivery and replay, two source bindings and exactly two processing intents. |
| Discovery and errors | [Form contracts](../backend/tests/unit/test_sec_filing_contracts.py) include all five forms. Desktop discovery covers both exhibits, unavailable services, throttling and disabled files. |
| Source display and regressions | [Conversations](../frontend/e2e/conversations.spec.ts) highlights the exact occurrence without executing markup. Keep the M1 PDF and pasted-text journey and the draft-preservation test in the same gate. |

**Historical Step 9 verification.** The offline run passed 5,136 backend and 244 frontend
unit tests, Python and TypeScript checks, lint and an isolated frontend build.
The backend request schema accepted the three synthetic manifests produced by
the frontend selection and confirmation functions. Playwright collected 101
tests. The 35 PostgreSQL cases in the five affected modules were skipped without
a test database. Docker access and local port binding were unavailable.
Collection and contract checks alone do not satisfy the runtime gate.
Record a successful full run against the changed revision before closing P3.1.

**Limits.** HTML import remains opt-in and limited to 4 MiB per original.
The reader shows inert extracted text. Images are omitted, uncertain blocks
can be withheld and review-required documents cannot become searchable.
Standard sections may be collapsed. A cell alone does not establish a period,
unit or financial relationship. They come from the table structure under
[ADR-0032](adr/0032-assign-sec-table-values.md) or stay open. Simulated support checks verify the evidence
passed to the evaluator, not a live model's judgment.

### Acceptance scenarios

- Run both walkthroughs with synthetic filings. Verify the cited text, its
  character range in the retained block and the original digest. Exclude unsupported numerical associations.
- Cancel after selecting documents and verify zero captures and embedding calls.
  Import two exhibits from different filings and confirm that only those two appear.
- Cover all five forms and both exhibit types in discovery tests. Exercise an
  unavailable SEC response and an unsupported document without reporting success.

Use synthetic fixtures in CI. Keep live SEC checks separate and opt-in. Preserve
the [security requirements](04-security-and-operations.md) and existing
[source anchors](adr/0009-stable-source-anchors.md). Verify SEC HTML against
the isolation and staged acceptance gates in blocks 4.15 and 4.16.

### 9.1 — Filter standard sections before retrieval

The [v4 layout](adr/0025-sec-html-chunk-mapping.md#sec-release-notices-and-footers-in-v4)
applies only to new SEC HTML processing runs. Keep the existing parser,
original files and saved source anchors. No new extraction or model call is
necessary to decide which published blocks to collapse. Existing documents
require an explicitly confirmed upgrade to change their search layout.

| Block | Acceptance check |
| --- | --- |
| 9.1.1–2 | Reproduce false negatives with English release text. Use the same extracted blocks for the v3 baseline and v4 comparison. |
| 9.1.3 | Recognize corroborated cautionary and safe-harbor notices, glossary punctuation and qualified legal phrases. Keep actual forecasts. |
| 9.1.4 | Recognize separate and repeated-name inline About headings. Preserve transaction headings, uncorroborated paragraphs and table cells. |
| 9.1.5 | Match labeled investor and media email addresses, complete copyright lines and context-bound page markers. |
| 9.1.6 | Store one label per published block. Check reading across pages, packing boundaries, mixed-layout rejection and v3 replay. Keep the reader toggle and citation override. |
| 9.1.7–8 | Compare both offline samples, inspect potential forecast losses and record remaining gaps. No automatic changes to the archive. |

**Synthetic check.** A ten-block reconstruction using excerpts from the
TeraWulf example, synthetic contact addresses and a separate forecast produced
three chunks with 1,250 characters under v3. Under v4 only the 37-character
forecast remained searchable. The excluded blocks were two About, four legal
(including an intervening page number), two contact and one final page marker.
This intentionally footer-heavy example is not an estimate of corpus savings.

**Offline acceptance.** With approval, rebuild the parser image and run once
from the repository root. The command checks both retained SEC manifests.

```sh
docker compose build parser && uv run --directory backend --locked python -m scripts.verify_sec_corpus --section-quality
```

Compare `affected_v3` and `affected_v4`, the per-category block counts,
and `v3_*` / `v4_*` chunks, characters and whitespace-separated words. Words
are not provider tokens. The latter require a separate tokenizer measurement.
Signals and `forecast_check` refer to v4. Missing aggregate counters mean zero.
Require all 69 originals, no complete loss of a previously publishable document
and investigation of any forecast flags. Aggregate counts alone cannot prove
precision or recall.

**Offline result.** The approved comparison passed on 69 local SEC HTML
originals (52 primary documents and 17 exhibits). Three remained review-only.
Both layouts produced chunks for all 66 publishable documents from the same
157,310 eligible blocks. No filtered block triggered the forecast check.

| Metric | v3 | v4 |
| --- | ---: | ---: |
| Documents with at least one exclusion | 10 | 15 |
| About blocks excluded | 8 | 8 |
| Disclaimer blocks excluded | 9 | 13 |
| Contact blocks excluded | 6 | 8 |
| Footer blocks excluded | 0 | 4 |
| Searchable characters | 10,289,610 | 10,287,451 |
| Whitespace-separated words | 1,562,664 | 1,562,377 |
| Chunks | 11,840 | 11,842 |

All five additional affected documents were primary filings. Across the
17 exhibits, the only net increase was two contact blocks. About coverage
showed no aggregate gain. The broad About signal occurred in 12 documents
and matched a filtered About block in four. Reviewing the remaining contexts
would require labeled examples before relaxing the rules. Exclusions can
split packing runs, so fewer characters did not reduce the chunk count.
The runtime gate was still open at 9.1. See [Step 10](#step-10--stabilization) for the final result.

### 9.2 — Evaluate contextual SEC boilerplate classification

**Status** — Holdout evaluated. v4 remains the default. Local v5 activation
requires the separate 9.6 acceptance below. No automatic reprocessing.

The heading-only control on 69 local HTML originals found 26 documents.
Six also had v4 disclaimers, 20 matched only the heading control, and one
matched only v4. Five documents had a potential forecast after a newly
matched heading. These are candidate signals, not exclusion decisions.

The first joint Luna experiment used 55 calls for 69 originals. Three
required parser review and eleven had no signal. It consumed 136,118 input
and 15,403 output tokens at an estimated USD 0.021337. The experiment
retained only aggregates. Across documents the results were:

| Category | Signal documents | v4 blocks | Luna blocks | Same label on same block |
| --- | ---: | ---: | ---: | ---: |
| About | 32 | 8 | 44 | 8 |
| Legal disclaimer | 52 | 13 | 191 | 13 |
| Contacts | 46 | 8 | 76 | 6 |

These are marginal counts. They cannot establish accuracy or identify the
two individual contact disagreements. A new review can yield different labels.

**Second run and review.** On the same 69 originals, 55 calls used 136,118
input and 15,389 output tokens (USD 0.021329). There were no omitted keyword
hits. Three originals still required parser review and eleven had no signal.
This run proposed 39 About, 183 disclaimer and 73 contact blocks. Of the 29
positive v4 labels in these categories, the three disagreements were a Netflix
notice heading and two Salesforce contact headings. Excerpts and results stay
local. Identical aggregate input size did not produce identical label counts.

Manual spot checks found substantive exclusions even after the initial guards.
Examples include IREN's changed adjusted EBITDA definition, Amazon's cash flow
drivers, Netflix's non-GAAP methodology and Texas Instruments' demand risk.
Keep mixed financial explanations, risk bullets and unrelated context. Require
a local legal signal for disclaimer proposals and an explicit introduction
for About. Replay the saved responses without extra model calls.

| Same 66 publishable originals | v4 | Raw Luna | Initial guards | Revised guards |
| --- | ---: | ---: | ---: | ---: |
| Excluded blocks across the three categories | 29 | 295 | 215 | 151 |
| Searchable characters | 10,287,451 | 10,110,742 | 10,179,026 | 10,215,270 |
| Whitespace word units | 1,562,377 | 1,537,235 | 1,546,990 | 1,552,072 |
| Chunks | 11,842 | 11,804 | 11,823 | 11,829 |

No publishable document became empty. Revised guards accepted 19 About,
96 disclaimer and 36 contact blocks. The same sample informed those guards,
so this is regression evidence only. Keep the release gate closed until an
independently labeled holdout checks false exclusions and missed sections.

**Metadata prompt decision.** Freeze `sec-notice-meta-v2` and the metadata
schema in `scripts.verify_sec_notices`. Keep About searchable and visible
until P3.6. A label is distinct from an exclusion. Existing v4 outputs
remain unchanged. Replaying the saved metadata responses on the same 69
originals gave 23 raw About, 149 disclaimer and 82 contact labels. The
proposed policy excluded zero About, 97 disclaimer and 45 contact blocks
plus deterministic footer markers. No publishable document became empty.
This is calibration data, including examples used to improve the prompt.

**Independent evaluation protocol.** Use ten previously unseen issuers
(MCD, PG, COST, CAT, GE, F, GM, PFE, JNJ and CVX). Take at most one 10-Q
and one 8-K document per issuer. Inspect up to two recent indexes per form,
preferring EX-99.1 or EX-99.2 over an 8-K cover. Reject overlapping CIKs,
accessions within the sample and duplicate original digests. Report
transfer failures, parser exclusions and missing windows separately.

With separate approvals for live SEC, local retention and paid calls, run
`python -m scripts.verify_sec_notices --holdout --live` from the backend
outside CI. Use local images and the existing development API ledger.
No automatic retries. Never restart a partial run. At most 20 originals,
one Luna request per candidate document and USD 0.10 across the run
within the monthly budget. Only send published windows with ticker,
aliases, filing and document types, published count and typed block IDs.
The isolated parser has no credentials, network or model client.

Before opening predictions, label the ignored
`local-docs/sec-9-2-holdout-v2/blind-*.json` windows by block ID. Keep
mixed content, actual forecasts, issuer-specific risks, About and uncertain
blocks. Exclude only unambiguous legal notices and administrative contacts.
Compare with the guarded decisions and v4. Count wrong exclusions and
missed notices separately. Candidate-window review alone cannot establish
recall outside the windows. The historical `scripts.score_sec_notices`
default input is the first 69-document review, not the independent sample.

**Release gate.** Inspect new exclusions, disagreements and sampled kept
windows against the actual public excerpts, including references in contents
lists, mixed forecasts and issuer-specific risks. Record false exclusions
and missed notices separately. Check zero lost publishable documents and
report truncated candidates. Do not treat agreement with v4 as ground truth.
Before rollout require a processing-owned, once-per-run reservation and
deletion-safe recovery, database and reader verification, and explicit
activation. Keep all older classifiers for immutable replay.

#### Independent evaluation result

Ten new issuers yielded 15 retained originals from 18 attempts. Three 10-Q
transfers were rejected (GM, Pfizer and JNJ). One PG 8-K required review
and two documents had no candidates. Twelve calls cost USD 0.004683.
The review covered 267 candidate-window blocks, with no omitted direct
hits. The reference contains 22 legal and 13 contact blocks. These labels
are review judgments within the windows, not a filing-wide recall estimate.

| Policy | Correct legal | Correct contact | Other exclusions |
| --- | ---: | ---: | --- |
| v4 | 4 | 0 | 2 About blocks under the prior policy |
| Metadata prompt before guards | 21 | 13 | 5 additional legal proposals and 4 About labels |
| v5 with guards | 17 | 13 | None observed |

The guarded policy caught 30 of 35 target blocks (85.7%). It kept Ford
heading 5168, Pfizer 62 and 63, and Chevron 99 and 544. Compared with v4,
word count fell from 119,137 to 118,351 and chunk count from 1,050 to
1,049. No publishable document became empty. Keep the forecast guards.

For reproducibility, the reviewed case numbers and source ordinals are:

- Legal — 2 (1270–1271), 4 (1053), 6 (896–897), 7 (151–152, 169),
  9 (5168–5169, 5198), 11 (11–12), 12 (62–63, 113), 14 (96–99),
  15 (543–544).
- Contact — 5 (36–39), 6 (892–893), 8 (9–14), 15 (530).

### 9.3 — Version the decision

Select v5 only on opt-in for new SEC HTML runs. Bind the metadata prompt,
Luna model and guards to the layout in ADR-0025. Keep About searchable
until P3.6. Verify existing profiles through the original mappings.

### 9.4 — Account for the optional call

Use migration 0042 to enforce at most one SEC_NOTICE_REVIEW reservation
per workspace and processing run. Check the monthly budget before sending
a public candidate window. Skip empty windows. Verify duplicates, timeouts,
budget refusal and interrupted processing with synthetic responses.

### 9.5 — Persist and replay

Check the source and claim before disclosure and again before publication.
Persist decisions with the extraction. Verify that search and the reader
agree on excluded ordinals, old citations still resolve, deletion detaches
cost records and replay cannot invoke Luna again.

### 9.6 — Local acceptance and activation

Follow the [development procedure](development.md#local-sec-notice-review).
Require PostgreSQL tests, offline import, and a separately approved isolated
Caterpillar 8-K EX-99.1 run with a usage receipt, retained risk text, matching
reader and chunk coverage and verified purge. Only then enable the overlay
for future imports. A failed gate leaves activation pending.

The approved isolated Caterpillar run passed with 3,000 published blocks,
9 additional blocks withheld by the parser, 98 chunks and confirmed purge.
The probe verified a billed Luna response within USD 0.01, both contact and
disclaimer labels, retained issuer risk text and matching reader and chunk
coverage. The withheld count measures parser exclusions only. This run
did not exercise paid embeddings or activate the local archive overlay.

## Step 10 — Stabilization

The current text gate uses the [revised walkthroughs](#walkthroughs-to-verify-during-implementation).
The original 10-Q row-and-period example is deferred to P3.1C and P3.4.
Keep physical cells literal, limit originals to 4 MiB and surface withheld
content. P3.1A–C are roadmap items. No PDF migration, OCR or financial
association is enabled here. [ADR-0032](adr/0032-assign-sec-table-values.md) later added the
assignment of row, column and unit for SEC tables, and
[ADR-0033](adr/0033-show-period-line-of-sec-paragraphs.md) the period line for paragraphs.

| Block | Current contract and check |
| --- | --- |
| 10.1 | Require a whole-line contact signal for an optional Luna exclusion. Protect business sentences and unlabelled numbers. Replay v5 and v6 snapshots separately. |
| 10.2 | Count UTF-8 bytes for the final metadata envelope, including typed blocks and separators. Keep direct hits first. Use the same policy for the disposable holdout. |
| 10.3 | Permit an explicit retry of CSS-only failures on matched v3.5–v3.11 receipts with no prior chunks or provider work. Preserve ownership, digest, failure, claim and concurrency checks. Keep reviewed layouts from silently falling back to v4 on upgrade. |
| 10.4 | Independently check all retained source blocks and only searchable chunk members. Preserve ordinal gaps, pinned references, rank thresholds and the frozen 7.12 contract. |
| 10.5 | Include the synthetic offline SEC HTML import after parser isolation in the full local command. Run the command-sequence tests locally and in CI. |
| 10.6 | Consolidate historical receipt validation around supported parser pairs and reuse the product metadata serializer in QA. Keep offline-only v3.3 and v3.4 receipt support separate. |
| 10.7 | Align the domain model, ADR index, development guide and roadmap with local opt-ins and the [v6 policy](adr/0025-sec-html-chunk-mapping.md#step-10--local-v6-notice-review). |
| 10.8 | Run the checks below and record unresolved runtime limits before closure. |

### Diagnostic ownership

Keep the synthetic import and purge probe in CI. Keep metadata, transport,
annual-size, isolated browser and CSS experiments opt-in. They exercise
different contracts. The CSS pilot cannot publish a decision. Corpus tools
check pinned digests, mapping and retrieval. The notice holdout uses
separate public inputs and accounting. Never replay a historical experiment
as a production upgrade. Retain the old evidence readers and profiles.

### Verification record

- Before the ASML correction, 5,223 backend unit tests, Ruff, mypy, both
  OpenAPI exports, 244 frontend unit tests, TypeScript, ESLint, formatting
  (environment files excluded), both schema checks, five verification-sequence
  tests and the isolated Webpack build passed. The synthetic import retained
  the contact line as evidence and excluded ordinal 2 from retrieval.
- The project owner confirmed that `pnpm check:full` passed locally on
  `545fc621` after the ASML correction. This closes the P3.1 text gate.
  Earlier sandbox runs stopped at OSV or Docker access.
- The separate offline replay with `python -m scripts.verify_sec_html_import --references`
  passed for all 24 retained originals using parser v3.11 and deterministic
  v4 filtering. Seven succeeded without warnings and 17 with warnings.
  All 24 reported successful purge. The parser withheld 114 blocks and
  omitted 76 images. Of 50,201 published blocks, eight were excluded from
  retrieval, leaving 50,193 searchable members in 3,784 chunks.
- The 7.12.1 lexical replay ranked 19 references first and five second,
  with no misses or reduced cases across 59,868 units and 46,409 boundaries.
  This measures lexical retrieval only. It does not evaluate live embeddings,
  reranking or model answers.
- ASML (case 16) changed from success to success with warnings across
  parser revisions. The probe checks the recorded parser revision before
  comparing warnings. Same-revision status and current parser replay must
  still match. A transition to or from review is never a warning-only change.

## Later work

The website calls native services through FastAPI. P3.5 exposes shared read
operations through a local MCP server. Manual import stays in the website.
The public sample corpus (P3.2), demo (P3.3), normalized XBRL metrics (P3.4)
and automatic synchronization (P6.3) have separate acceptance criteria.
Evaluate Company Facts before optional full XBRL processing. Defer financial
table interpretation and shared PDF/HTML image processing, including OCR,
to separate decisions. No image downloads or OCR evidence are authorized.
