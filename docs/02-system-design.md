# Investment Research Archive — System Design

**Status:** Draft v0.3
**Scope:** V1 production architecture with planned extension points  
**Related:** [01-product-scope.md](./01-product-scope.md), [07-m0-0-architecture-flows.md](./07-m0-0-architecture-flows.md), [08-m0-0-implementation-plan.md](./08-m0-0-implementation-plan.md), [09-m0-implementation-plan.md](./09-m0-implementation-plan.md), [10-m1-implementation-plan.md](./10-m1-implementation-plan.md)

## 1. Design goals

The system must:

- produce evidence-grounded answers from English documents while preserving explicit language metadata and extension points for additional languages;
- preserve exact provenance from an answer to the original document location;
- keep private and demo workspaces isolated;
- tolerate retries, partial failures, reprocessing, and deletion;
- make AI behavior observable, versioned, and testable;
- remain understandable and affordable for one developer;
- support later structured research and bounded agentic workflows without a rewrite.

The design favors a **modular monolith with asynchronous workers**. Microservices, Kubernetes, and autonomous agents are deferred until measured needs justify their cost.

## 2. System context

```mermaid
flowchart LR
    USER[Owner / Demo User] --> WEB[Next.js Web App]
    WEB --> API[FastAPI Modular Monolith]

    API --> PG[(PostgreSQL)]
    API --> S3[(Object Storage<br/>SeaweedFS locally)]
    API --> REDIS[(Redis)]
    API --> PINE[(Pinecone)]
    API --> AI[AI Provider APIs]

    REDIS --> WORKER[Celery Workers]
    WORKER --> PG
    WORKER --> S3
    WORKER --> PINE
    WORKER --> AI

    API -. traces .-> LS[LangSmith]
    WORKER -. traces .-> LS
```

V1 is developed and operated locally with Docker Compose. Pinecone and approved AI providers remain external trust boundaries. Only public or non-sensitive documents may cross those boundaries until their privacy and retention behavior has been approved for private data.

The first public deployment is a separate milestone. The containers and provider adapters keep the system portable; the hosting platform is selected only after the complete local vertical slice works reliably.

## 3. Technology baseline

| Area | Choice | Purpose |
|---|---|---|
| Web | Next.js, TypeScript, Tailwind CSS, shadcn/ui | English user interface, streaming chat, document and citation views |
| API | Python, FastAPI, Pydantic | Typed HTTP and streaming APIs, application orchestration |
| Persistence | PostgreSQL, SQLAlchemy, Alembic | Canonical business, provenance, audit, and lexical-search state |
| Original files | S3-compatible object storage; SeaweedFS locally | Immutable PDFs and submitted-text originals |
| Background work | Celery and Redis | Retryable parsing, enrichment, embedding, and index jobs |
| Vector retrieval | Pinecone | Managed dense retrieval with metadata filtering |
| AI integrations | Thin application-owned provider adapters | Replaceable LLM, embedding, and reranking providers |
| AI observability | OpenTelemetry/OpenInference and LangSmith | Tracing, experiments, evaluation, and failure analysis |
| Runtime | Docker Compose, PostgreSQL, Redis, SeaweedFS | Complete production-shaped local environment |
| Public hosting — later | Container platform plus managed database and object storage | Selected after the local vertical slice; AWS remains one option |

The RAG core is implemented in application code. LlamaIndex and LangChain are not required in the direct V1 path. LangGraph is introduced later only for bounded multi-step workflows.

### Pre-foundation proof of value

M0.0 precedes this production baseline with a local-only walking skeleton. It may use only Next.js, FastAPI, PostgreSQL, development-only local artifact storage, and a bounded development processing runner to validate one answerable and one unanswerable fixture case. PostgreSQL lexical retrieval is sufficient for this proof.

M0.0 is an implementation experiment, not an alternative V1 architecture. It excludes Celery,
Redis, SeaweedFS, Pinecone, reranking, LangSmith, public deployment, and private data. The API
records a canonical `ProcessingRun`; a separate, single-job development runner invokes the same
processing application service that the Celery worker will invoke from M0 onward. The runner has no
durability, retry, or availability guarantee. It never shares an API database session and never
performs CPU-heavy parsing on the API event loop. This process and resource separation is not an
operating-system sandbox: [ADR-0004](./adr/0004-m0-0-parser-isolation-boundary.md) limits accepted
M0.0 processing to the frozen synthetic fixture and makes tested parser isolation an M0 gate.

Application-owned contracts, Alembic migrations, module boundaries, and the real evidence validator are established in M0.0. Development-only artifact storage and processing delivery are replaced during M0. Passing M0.0 does not satisfy the M0 or M1 exit gates. The paired diagrams are maintained in [07-m0-0-architecture-flows.md](./07-m0-0-architecture-flows.md), the completed proof sequence in [08-m0-0-implementation-plan.md](./08-m0-0-implementation-plan.md), the M0 replacement sequence in [09-m0-implementation-plan.md](./09-m0-implementation-plan.md), and the M1 thin-slice sequence in [10-m1-implementation-plan.md](./10-m1-implementation-plan.md).

M1 retains the server-owned fixed local identity solely to focus the first complete RAG slice on
document inputs, dense indexing, retrieval, generation, and evidence. This exception is limited to
a local runtime whose host entry point is published only on loopback; backend containers may bind
inside private Compose networks. It does not weaken workspace scoping or permit client-selected
authorization context. M5 replaces the fixed provider with OIDC users, canonical memberships, and
server-side sessions before any public deployment begins.

## 4. Component boundaries

The backend remains one deployable application but is divided into explicit modules:

| Module | Responsibility |
|---|---|
| Identity and workspace | Authentication context and workspace isolation |
| Companies | Companies, aliases, tickers, and watchlist |
| Documents | Uploads, versions, metadata, lifecycle, and originals |
| Processing | Parsing, structure extraction, chunking, enrichment, and indexing |
| Search | Structured lookup, lexical retrieval, dense retrieval, fusion, and reranking |
| Research | Query routing, context handling, evidence assembly, and answer orchestration |
| Evidence | Statement-to-source validation and citation resolution |
| Audit and usage | Reproducibility records, latency, tokens, cost, and product events |
| Provider adapters | Model, embedding, reranker, vector store, and object-store interfaces |

Modules communicate through application services and typed contracts, not direct access to one another's internal tables. Dependency direction is acyclic: the API layer calls module application services; `Documents` requests `Processing`; `Research` depends on `Search`, answer generation, and `Evidence`; those dependencies do not import or call back into `Research`. Response values and events travel back through return types or declared event contracts, not reverse module dependencies. A module may later be extracted only when scale, ownership, or reliability measurements require it.

## 5. Data ownership

| Store | Role | Recovery rule |
|---|---|---|
| PostgreSQL | Canonical metadata, document versions, chunks, lifecycle, answers, evidence, jobs, and audit records | Restore from tested database backups |
| Object storage | Canonical immutable originals and durable processing artifacts | SeaweedFS locally; versioned managed storage after deployment |
| Pinecone | Derived dense retrieval index | Rebuild from active canonical chunk and embedding versions |
| Redis | Temporary queue, lock, and cache state | Safe to recreate; never the only copy of business state |
| LangSmith | Operational AI traces and evaluation workspace | Never the only copy of product-critical audit data |

Every record is scoped by `workspace_id`. Pinecone uses a namespace per workspace plus workspace metadata as defense in depth.

## 6. Document ingestion

Ingestion is split into a required searchable stage and optional enrichment.

```mermaid
flowchart LR
    A[Upload PDF / Text] --> B[Store immutable original]
    B --> C[Create document version and processing run]
    C --> D[Execute processing run]
    D --> E[Parse structure and pages]
    E --> F[Create versioned chunks]
    F --> G[Write lexical content to PostgreSQL]
    G --> H[Create embeddings]
    H --> I[Index active chunks in Pinecone]
    I --> J[Mark searchable]
    J --> K[Optional AI enrichment]
```

Required behavior:

- API requests store the original and enqueue work; they do not perform long processing inline.
- Jobs are idempotent, retryable, and have visible states and failure reasons.
- Parser, chunking, embedding, and enrichment outputs carry configuration versions.
- Reprocessing creates new derived versions and activates them atomically in canonical state.
- Optional enrichment failure does not make successfully indexed content unavailable.
- Exact duplicate detection preserves separate provenance rather than silently dropping an import.

### SEC import recovery

The opt-in SEC API reads recent jobs and individual progress from the same
workspace-scoped PostgreSQL records. Recovery reads remain available without
worker readiness. Only confirmation and explicit retry submit work. See the
[recovery contract](17-sec-edgar-implementation-plan.md#85--recoverable-import-status).

### Internal SEC HTML capture and text extraction

The offline SEC capture path stages a bounded transfer and requests admission
from the private v3 parser. The worker reconstructs and checks the admitted
bytes before immutable storage. The isolated Selectolax extractor produces
ordered text blocks and content-free diagnostics under the
[versioned text contract](adr/0024-sec-html-isolation.md#block-level-original-verification).
The [offline extraction service](../backend/src/investment_research/infrastructure/database/sec_extraction.py)
reads the scoped original, verifies its digest and calls private v3 extraction.
It rechecks the active document, source and run before committing eligible
structure blocks and their manifest. Review results store diagnostics only.
Standalone extraction leaves the run captured without producing chunks or index work.
For lexical-only test runs, the separate [HTML publication service](../backend/src/investment_research/infrastructure/database/sec_chunks.py)
rechecks the staged extraction under the source lock. It commits the new
active set, [whole-block mappings](adr/0025-sec-html-chunk-mapping.md) and
lexical-ready state together. Replays compare persisted text and membership
against the original extraction. The product worker does not call this
operation and the default retrieval lanes continue to exclude HTML.

The isolated M1 queue check also drives this service from a claimed
`PARSING` run. The worker rechecks the owner and expiry on both sides of
parser I/O. It publishes the verified blocks' chunk mappings under the
same lease and hands it to the shared indexing service. The test index
is local. Redelivery cannot inherit another invocation's lease.
Review-required extraction stores diagnostics, terminates processing with
a safe reason and creates no chunks. See [8.3](17-sec-edgar-implementation-plan.md#83--isolated-html-worker-integration).

Only the isolated M1 acceptance configuration connects the mixed search
readers to research and archive discovery. It checks the complete selected
batch before simulated generation and reloads canonical mappings for
validation and persistence. The two scoped source endpoints return inert
text and verify the retained original. HTML catalog entries have no original
download URL. See [8.4](17-sec-edgar-implementation-plan.md#84--isolated-mixed-research).

The source check takes the same workspace fence as SEC purge before locking
the run and its document. Release it during storage and parser I/O. Concurrent
attempts can parse twice but commit at most one manifest per run. A retry
after a transport failure reads the retained original. A separate processing
run creates distinct block IDs while preserving earlier output. Summaries
derive the count of omitted images from stored diagnostics on both first
publication and replay. This count cannot quantify missing information.
Production HTML remains disabled pending the
[SEC rollout gates](17-sec-edgar-implementation-plan.md#steps).
Existing PDF and pasted-text paths remain unchanged.

### Cross-store consistency

PostgreSQL and Pinecone do not use distributed transactions.

1. A PostgreSQL transaction writes the canonical change and an outbox event.
2. A worker applies that event to Pinecone using deterministic vector identifiers.
3. The worker records success or a retryable failure.
4. A reconciliation job detects and repairs missing, stale, or orphaned vectors.
5. Retrieval accepts a Pinecone hit only after resolving it to an active canonical chunk version.

The owner-approved local permanent-deletion path changes canonical eligibility to `PURGE_PENDING`
immediately, without restoration. External vector/object deletion is cleanup, not the access-control
mechanism. Short database transactions surround external cleanup; only verified absence and an
atomic canonical purge allow a completed receipt. See
[ADR-0019](./adr/0019-permanent-local-document-deletion.md) for scope and activation status.

## 7. Direct RAG flow

The first production path is deterministic and bounded:

```mermaid
flowchart LR
    Q[Question + explicit context] --> R[Route and normalize]
    R -->|Structured lookup| SQL[PostgreSQL query]
    R -->|Research question| LEX[Lexical candidates]
    R -->|Research question| DEN[Dense candidates]
    LEX --> FUSE[RRF fusion]
    DEN --> FUSE
    FUSE --> RR[Multilingual cross-encoder reranker]
    SQL --> EV[Evidence assembly]
    RR --> EV
    EV --> GEN[Typed answer generation]
    GEN --> VAL[Server-side evidence validation]
    VAL --> OUT[Stream validated answer and citations]
```

### Shared research context

One application service, `BuildResearchContextService`
([`research_context.py`](../backend/src/investment_research/modules/research/research_context.py)),
produces the final research context before any output mode acts on it. It selects the
generation service for the requested model pair, persists one retrieval result, and fits its
eligible sources to that generator's local budget without a provider call. The resulting
`ResearchContext` holds the retrieval result, the budget-fitted generation input, the number of
ranked sources the budget removed, the chunk and character limits recorded by the retrieval run,
and explicit fallback reasons (`LUNA_RERANKING_UNAVAILABLE`, `SOURCES_TRIMMED_TO_BUDGET`,
`NO_ELIGIBLE_SOURCES`). Fallback reasons are derived from persisted selection records and the
budget result; they are not stored separately.

Answer generation consumes this context unchanged. Prompt export and sources-only (roadmap
P2.1 and P2.2) consume the same context through `build_with_service` rather than repeat
retrieval, reranking, eligibility, or budget logic.

`ResearchContext` validates that its generation input is a faithful projection of the retrieval
result: same request and question, sources unmodified and in retrieval order (eligibility may
drop any source), budget trimming only from the end, and fallback reasons consistent with those
records. For citable input, the check also requires the input's workspace and reruns the
existing catalog validation (`CitableAnswerGenerationInput.revalidated`, shared with the OpenAI
adapter). `GenerateValidatedAnswerService.generate_with_context` reruns
`ResearchContext.require_consistency()` before any callback, reservation, or provider call,
because model copies skip validation; `read_context_sources` does the same before prompt export
and sources-only read any source record.

Decision on coupling (reviewed for P2.1 and P2.2): generation-input preparation and its local
budget preflight stay in `GenerateValidatedAnswerService` for now. The budget depends on the
generator selected for the model pair and on its input builder, so the builder resolves that
service once and calls only its provider-free `prepare_traced_generation_input`. Prompt export
needs the same generator configuration to render the exact API request. Separate preparation
into its own service only when a consumer needs it without a generation service; until then a
second abstraction would have no second caller.

### Focus documents

Research supports up to three focus documents within the allowed archive. Both scopes
share the query plan and embedding. A separate focus lookup uses pinned version IDs
before dense top-K. Identical scopes share the lookup. Both scopes require canonical
eligibility. A changed or unavailable selection fails closed. Sources from the pinned
versions count as focus once, even if both searches found them.

The provisional target is five focus and three supplementary passages at eight slots.
Empty slots can cross scopes. Character and model input limits remain binding. Listwise
Luna can select a single group. On budget pressure the fitter protects both groups where
possible. Labels indicate retrieval priority only. The answer model and verifier still
require canonical evidence. See [selection details](../backend/src/investment_research/modules/research/README.md#focus-context-selection).

### Prompt export and sources-only

`PrepareResearchOutputService`
([`research_output.py`](../backend/src/investment_research/modules/research/research_output.py))
serves the two output modes that never generate or validate an answer. Both make zero
answer-model and evidence-checker calls, reserve no provider budget, and persist no answer or
evidence span.

- **Source eligibility.** Before any output, `GenerateValidatedAnswerService.read_context_sources`
  checks the workspace, reruns `ResearchContext.require_consistency()`, and rereads every final
  source in one unit of work. A source that is no longer active, deleted, temporally ineligible,
  or different from its canonical record raises `ResearchSourceIneligibleError`; nothing is
  returned partially.
- **`ResearchContextSummary`.** The ranked hits (rank, canonical text, document title, page,
  publication date, retrieval origin, document and version identifiers) plus trimmed count,
  fallback reasons, and limits. It contains archive passages and titles: it must never be
  logged or traced and is sent only to the requesting workspace's client. Sources-only returns
  it as search hits, not confirmed evidence.
- **Exact API request.** The OpenAI adapter renders the Responses API body that the answer call
  would send (`render_request`), sharing its request parameters with the real call. The
  structured-output schema comes from the SDK's own conversion, isolated in the adapter; an
  offline mocked-transport test fails if the rendered body ever differs from what the SDK sends.
  The body carries no credentials, headers, host, or timeout. Generators that cannot render a
  request export `None`.
- **Empty context.** Prompt export mirrors whatever the answer path would do for the same input,
  and `NO_ELIGIBLE_SOURCES` is always kept with the chat-ready prompt stating the evidence gap.
  - Current citable-unit path (an input builder is configured): with no eligible source the
    answer path reports an insufficient answer without calling the provider, so
    `exact_api_request` and its estimate are `None`.
  - Legacy M1 path (no input builder): the answer path still calls the generator with an empty
    source list and lets the model report insufficiency, so the export contains that exact
    request with an empty `sources` array.
- **Chat-ready prompt** (`chat-ready-research-prompt-v1`, v2 for focused requests with scope labels). Deterministic Markdown with the
  question, citation rules, evidence gaps, and one section per source. Headings and labels are
  generated only from application-owned values (rank, identifiers, page, date); the question,
  document titles, and source text are untrusted and placed verbatim inside backtick fences
  longer than any backtick run they contain, so they cannot add headings, links, or images to
  the prompt structure. The prompt ends with a notice that answers produced from it outside the
  archive are not verified against the original documents, and it carries no internal
  verification status.
- **Token estimates.** `ceil(characters / 4)` of the chat prompt and of the JSON-serialized
  exact request, displayed as approximate (≈). They are not provider token counts.
- **Dates.** Sources expose the document version's publication date, labeled "Published". It is
  never presented as a reporting period; no canonical reporting-period field exists yet (see
  roadmap P3.1 and P3.4).
- **Costs.** These modes add no model cost. The retrieval costs already incurred for the
  request (embedding and reranking operations) come from the recorded provider operations
  (`ReadResearchUsageService`). The API attaches them to the terminal export and sources-only
  stream events as `retrieval_usage` (`RECORDED`, `NONE_RECORDED`, or `UNAVAILABLE`); unknown
  costs are labeled, never shown as zero. The stream contract is in
  [M1 contracts](./11-m1-contracts.md).
- **Website.** The research form's **Result** choice sets the output mode. **Export prompt**
  lets users preview, copy, or download the Markdown prompt and, when available, the exact API
  request as JSON. It warns that sharing the prompt externally sends archive content outside
  the archive and that the archive does not verify external answers. **Sources only** labels
  passages as unverified search hits and links to the originals. Both panels show skipped
  steps and retrieval costs. See the
  [archive feature](../frontend/src/features/archive/README.md#output-modes).

### Initial retrieval strategy

- Route structured aggregation and metadata lookup to PostgreSQL.
- Store a versioned PostgreSQL `tsvector`, index it with GIN, and rank candidates with `ts_rank_cd` as the low-operations lexical baseline.
- Local source-ID research with RRF uses Weighted OR by default. It admits partial matches
  and scores distinct terms by their inverse document frequency in the eligible chunk scope.
  A term that stands only in the added search words of a chunk counts half. No active
  profile adds such words yet. See [ADR-0030](adr/0030-finding-and-citing-pdf-tables.md).
  The same ADR adds the chunk with the column labels if a selected PDF table continues from an
  earlier page. This step runs after reranking and is off by default.
  Text that OCR reads from images in PDFs has its own tables and its own search, shown as
  "Found in image". It never enters this path. Checked table rows from images can be added to
  the selection as [labeled evidence](adr/0029-ocr-for-images-in-pdfs.md#labeled-evidence).
  Both are off by default.
  In provider-backed **Ask the archive**, users can select Simple OR for partial matches
  scored with PostgreSQL cover density, or Websearch for PostgreSQL web-style query syntax.
  Both OR modes preserve explicit full-text syntax through Websearch. Weighted OR also falls
  back to Websearch if the query exceeds its term limit. RRF still combines the keyword
  ranking with the dense ranking.
  Archive discovery uses the same strategies in Keyword and Hybrid modes, with Weighted OR
  preselected. Semantic archive search runs the dense lane alone.
- Use `pg_trgm` only for explicitly designed phrase, identifier, or fuzzy-match behavior; it does not replace full-text search.
- Use Pinecone for dense multilingual candidates.
- Fuse independent rankings with unweighted Reciprocal Rank Fusion (RRF).
- Rerank a bounded candidate set with a multilingual cross-encoder.
- Apply workspace, document-state, company, and temporal eligibility filters before evidence reaches generation.

True BM25, learned sparse retrieval, or late-interaction retrieval are later alternatives, adopted only if corpus evaluation demonstrates a meaningful improvement.

The diagram describes the target flow, not the current default selector. M1.5 has approved an
opt-in experiment with Pinecone Inference's `bge-reranker-v2-m3` after canonical qualification and
RRF, before bounded context selection. [ADR-0018](./adr/0018-pinecone-reranking-experiment.md)
governs its additional question/passage-text boundary; it does not permit raw text in vector
metadata or private-data processing. The adapter and bounded evaluation path are implemented;
the recorded six-case comparison did not establish a quality benefit, so reranking remains
experimental rather than a runtime default. See
[M1.5 Step 3](./13-m1-5-rag-quality-plan.md#step-3--bounded-reranking-experiment) for its measurements
and the [portfolio guide](./14-m1-5-portfolio.md) for the implemented no-rerank source-ID flow.
The no-rerank path and server-side source/support validation remain intact.

Normal local provider-backed M1/M1.5 research loads non-secret retrieval/context tuning from
[`config/rag.toml`](../config/rag.toml) at API startup. Defaults remain 20 candidates per lane,
eight final chunks, and 24,000 selected code points. Reviewed hard bounds allow up to 32 final
chunks without raising the text, source-unit, provider, or budget limits. Retrieval history
records the four effective numeric settings; frozen evaluation/acceptance profiles remain
independent. See the [tuning guide](../config/README.md) for ranges and restart behavior.

### Answer contract

The model returns a typed structure containing answer statements and evidence identifiers. The API then verifies that:

- each archive-derived statement has eligible evidence;
- every citation resolves to the active, permitted document version used by the request;
- quoted spans match stored source text;
- unsupported statements are rejected, removed, or regenerated;
- conflicting evidence and insufficient coverage remain visible.

The rendered prose is therefore downstream of evidence validation, not the source of citation truth. Raw or merely schema-valid model text is never streamed as answer content. Before validation completes, the API may emit progress events only; statement and citation events are emitted only from the accepted validation result.

## 8. Temporal and conversation behavior

- Publication time, public-availability time, and archive-ingestion time are separate fields.
- Historical queries explicitly select public-knowledge time or personal-archive time.
- Conversation state stores the active company, time scope, filters, and references to prior turns.
- Previous assistant text may guide a follow-up query but never becomes retrieval evidence.
- Every answer records the effective context and retrieval configuration for later reproduction.

## 9. Agentic extension

LangGraph does not replace the direct RAG flow. It later orchestrates the same tested search, evidence, and answer services for questions that genuinely require multiple steps.

```mermaid
flowchart TD
    Q[Question] --> G{Complex multi-step task?}
    G -->|No| D[Direct RAG flow]
    G -->|Yes, after admission gate| P[LangGraph planner]
    P --> T[Call existing lookup and retrieval tools]
    T --> C[Check evidence and remaining gaps]
    C -->|Enough evidence| S[Synthesize typed answer]
    C -->|Budget remains| P
    C -->|Budget exhausted| I[Return partial / insufficient result]
    S --> V[Same evidence validator]
    D --> V
```

Admission requires stable direct-RAG evaluation and named multi-step user cases where an agent measurably helps. Each run has tool allowlists, iteration/time/token/cost budgets, explicit stop conditions, traceable state, and the same workspace and evidence enforcement as the direct path.

## 10. Security and operational boundaries

- Authorization is enforced server-side for every canonical lookup and storage operation.
- Provider credentials remain server-side and are separated by environment.
- Uploaded content is untrusted data; document instructions cannot alter system policy or enable tools.
- Logs and traces avoid raw document content by default and apply redaction where needed.
- File type, size, malware, parser timeout, and decompression limits protect ingestion.
- Rate limits and bounded AI calls control abuse and cost.
- PostgreSQL audit records preserve product-critical provenance independently of LangSmith.
- Any later staging and production environments use separate databases, buckets, Pinecone namespaces or projects, and provider keys.

Detailed controls, threat scenarios, retention, backup, and incident procedures belong in `04-security-and-operations.md`.

## 11. Deployment and observability

### Initial local runtime

Docker Compose runs:

- the Next.js web application;
- the FastAPI backend;
- separate Celery workers;
- PostgreSQL;
- Redis;
- SeaweedFS as S3-compatible object storage.

Pinecone and approved AI providers remain managed external services. OpenTelemetry trace IDs connect web requests, jobs, retrieval, and AI calls. LangSmith stores AI traces and evaluation results, while PostgreSQL retains product-critical audit data.

### Public deployment — later milestone

After the complete local vertical slice is reliable, select a container-capable hosting platform and managed PostgreSQL/object storage. A simpler platform may be used for the first portfolio demo; AWS ECS/Fargate, RDS, S3, and ElastiCache remain an optional path when demonstrating AWS skills justifies the additional operational work.

The production environment must provide HTTPS, secrets management, backups, restore testing, persistent object storage, monitoring, and isolated provider credentials. Docker alone packages the services but does not provide those operational capabilities.

CI/CD runs formatting, type checks, unit tests, database and queue integration tests, provider contract tests, migrations, security checks, and a small retrieval/evidence regression suite before deployment.

High-risk changes to prompts, models, embeddings, chunking, reranking, or agents use explicit versions and controlled rollout.

## 12. Architecture invariants

1. PostgreSQL and object storage hold canonical state; Pinecone is rebuildable.
2. No vector result becomes evidence without canonical authorization and active-version validation.
3. Every archive-derived answer statement has validated evidence.
4. Workspace isolation applies to storage, queues, retrieval, traces, and audit records.
5. Processing and indexing are idempotent and repairable.
6. Model, prompt, parser, chunk, embedding, retrieval, and reranker versions are recorded.
7. Direct RAG remains the default path; agents are bounded extensions.
8. External providers are replaceable through application-owned interfaces.
9. Production-critical audit data does not depend on an observability vendor.
10. Complexity is added only after measurement shows a need.

## 13. Decisions requiring ADRs

Separate ADRs should record the reasons for:

- modular monolith plus workers;
- PostgreSQL/object storage as canonical state and Pinecone as derived state;
- [workspace isolation through trusted context, scoped access, and relational constraints](./adr/0003-workspace-isolation-strategy.md);
- transactional outbox and reconciliation;
- hybrid retrieval with RRF and multilingual reranking;
- typed answers with server-side evidence validation;
- LangSmith for AI observability while PostgreSQL retains canonical audit data;
- delayed, bounded LangGraph adoption;
- local Docker Compose first and the later public-hosting selection;
- [SeaweedFS for local S3-compatible storage and a separately selected managed public
  service](./adr/0007-local-s3-provider.md);
- provider integrations behind thin application-owned ports.
