# API Routes

This directory contains thin FastAPI route modules. A route owns HTTP parsing, dependency resolution, status codes, and response serialization; it delegates business behavior to an application service.

## Current routes

| File            | Endpoint                                                             | Purpose                                                                             |
| --------------- | -------------------------------------------------------------------- | ----------------------------------------------------------------------------------- |
| `health.py`     | `GET /health`                                                        | Reports process liveness without dependency details or credentials.                 |
| `health.py`     | `GET /ready`                                                         | Reports aggregate dependency readiness without identifying a failed dependency.     |
| `documents.py`  | `GET /api/v1/documents`                                              | Lists current documents with scoped filters and cursor pagination.                  |
| `documents.py`  | `POST /api/v1/documents`                                             | Captures one validated PDF and returns canonical identifiers with HTTP 202.         |
| `documents.py`  | `POST /api/v1/documents/text`                                        | Captures pasted text and returns canonical identifiers with HTTP 202.              |
| `documents.py`  | `GET /api/v1/documents/source-attributions`                           | Lists current author and username filter choices.                                   |
| `documents.py`  | `PUT /api/v1/documents/{document_id}/category`                        | Sets the category of an active document in the current workspace.                   |
| `documents.py`  | `PUT /api/v1/documents/{document_id}/source-attribution`              | Edits or clears current source attribution.                                        |
| `document_companies.py` | `GET, PUT /api/v1/documents/{document_id}/companies` | Reads or replaces company links with revision checking on writes. |
| `companies.py` | `GET, POST /api/v1/companies` | Lists or creates scoped company records. |
| `companies.py` | `PATCH /api/v1/companies/{company_id}` and `PATCH /api/v1/companies/{company_id}/ticker` | Updates company details or its ticker. |
| `archive_search.py` | `POST /api/v1/archive-search` | Returns scoped keyword, semantic, or hybrid results without generating an answer. |
| `document_deletions.py` | `POST /api/v1/documents/deletions` | Admits a confirmed explicit batch and publishes pending purge jobs after commit. |
| `document_deletions.py` | `GET /api/v1/documents/{document_id}/deletion` | Returns a content-free deletion receipt, including after source removal. |
| `documents.py`  | `GET /api/v1/documents/{document_id}/versions/{version_id}/original` | Returns an authorized, integrity-checked current PDF or text original.               |
| `processing.py` | `GET /api/v1/processing-runs/{processing_run_id}`                    | Returns one workspace-scoped run state with safe failure details.                   |
| `research.py`   | `GET /api/v1/research-requests/models`                               | Advertises the enabled models and search options.                                   |
| `research.py`   | `POST /api/v1/research-requests/spelling-suggestion`                  | Previews local spelling edits without starting research.                            |
| `research.py`   | `POST /api/v1/research-requests`                                     | Streams progress, context, and a validated answer or safe terminal outcome.        |
| `evidence.py`   | `GET /api/v1/evidence-spans/{evidence_span_id}`                      | Resolves one authorized streamed citation to its exact active source.               |

```mermaid
flowchart TD
    REQUEST[Multipart request] --> VALIDATE[FastAPI field validation]
    VALIDATE --> CONTEXT[Resolve trusted context]
    CONTEXT --> CAPTURE[CaptureDocumentService]
    CAPTURE --> STORAGE[Store immutable original]
    STORAGE --> DATABASE[Commit canonical records, CAPTURED run, and durable intent]
    DATABASE --> DISPATCH[Attempt bounded outbox dispatch through Celery]
    DISPATCH -->|published| RESPONSE[DocumentAccepted]
    DISPATCH -->|broker unavailable; safe event| RESPONSE
```

Routes must not open another module's tables directly, choose infrastructure adapters, perform long-running parsing, or accept a client-provided workspace as authorization.

## Opt-in SEC EDGAR routes

[SEC discovery and manual import](../../../../../docs/17-sec-edgar-implementation-plan.md#block-510--opt-in-fastapi-routes)
uses [sec.py](sec.py) under `/api/v1/sec`. The default application omits
these routes. Explicit M1 composition provides metadata search, document
listing, import limits, confirmation, progress and selective recovery.
The API never downloads originals. See the linked contract for limits,
HTTP errors and the remaining activation gates.

## Permanent deletion

```mermaid
flowchart LR
    REQUEST[Confirmed explicit document IDs] --> SUBMIT[SubmitDocumentDeletionService]
    SUBMIT --> COMMIT[Commit entire batch exclusion and receipts]
    COMMIT --> PUBLISH[Publish pending ID-only purge jobs]
    PUBLISH --> ACCEPTED[202: receipt snapshots and failed publication IDs]
    WORKER[Worker cleanup] --> RECEIPT[Canonical pending or completed receipt]
    STATUS[GET deletion status] --> READ[GetDocumentDeletionService]
    READ --> RECEIPT
```

The JSON body requires `confirm_permanent: true` and 1–100 unique IDs. Canonical admission is
all-or-nothing; broker publication occurs afterward and can fail for individual jobs without
restoring sources. Resubmit the same confirmed IDs to retry pending publication. `202` never
implies cleanup completed. Status reads remain scoped after document removal, and unknown,
unrequested, and foreign IDs share one unavailable response. Success disables private caching.
The full contract and error behavior are in
[M1 contracts](../../../../../docs/11-m1-contracts.md#34-permanent-deletion-follow-up).

```mermaid
flowchart LR
    LIVE[GET /health] --> PROCESS[FastAPI process metadata]
    READY[GET /ready] --> CONTAINER[ApiContainer]
    CONTAINER --> COMPOSITE[CompositeReadinessProbe]
    COMPOSITE --> POSTGRES[PostgreSQL connection and Alembic head]
    COMPOSITE --> REDIS[Celery broker connection through Redis]
    COMPOSITE --> S3[S3 bucket access when configured]
    POSTGRES --> RESULT[Aggregate result]
    REDIS --> RESULT
    S3 --> RESULT
    RESULT --> RESPONSE[200 ready or 503 not_ready]
```

Liveness deliberately avoids the application container's dependencies. Readiness delegates to the
container-owned probe and serializes only the aggregate result. It never returns dependency names,
connection targets, migration revisions, credentials, exception messages, or tracebacks.

The capture route accepts `file`, `title`, `language`, `document_type`, `author_name`, `username`, `published_at`,
and `available_at` as multipart fields. The legacy `x_handle` field is rejected with
`422 INVALID_REQUEST` before capture, matching the strict text-import contract. This also applies
when both field names are present. Reload an older browser tab before importing again.
`workspace_id` is intentionally absent. It returns document, document-version, and
processing-run identifiers plus the implemented processing-status URL; it does not parse the PDF.
Publication occurs only after the canonical transaction commits. An expected broker failure leaves
the returned run visibly `CAPTURED` for the bounded recovery path.

```mermaid
flowchart LR
    REQUEST[Original GET request] --> CONTEXT[Resolve trusted context]
    CONTEXT --> SERVICE[OpenOriginalService]
    SERVICE --> REPOSITORY[Eligible original lookup]
    REPOSITORY --> VERIFY[Read and verify stored bytes]
    VERIFY --> STREAM[Inline application/pdf response]
```

The original route accepts only document and version UUIDs. Unknown, foreign, inactive, and
mismatched records share the same `404 NOT_FOUND` response. It uses a server-generated download
filename, disables content sniffing and private caching, and never exposes the storage key or local
filesystem path.

```mermaid
flowchart LR
    REQUEST[Processing status GET] --> CONTEXT[Resolve trusted context]
    CONTEXT --> SERVICE[GetProcessingRunService]
    SERVICE --> READ[Short-lived read session]
    READ --> REPOSITORY[Workspace-scoped run lookup]
    REPOSITORY --> RESPONSE[ProcessingRunResult]
```

The status route accepts only the processing-run UUID. Its response contains the run identifier,
source document-version identifier, current state, and an optional application-sanitized failure
summary. Unknown and cross-workspace identifiers share the same `404 NOT_FOUND` response, and
successful responses disable private caching.

```mermaid
flowchart LR
    REQUEST[ResearchRequestInput] --> CONTEXT[Resolve trusted context]
    CONTEXT --> SERVICE[AnswerResearchRequestService]
    SERVICE --> PROGRESS[Safe progress events]
    PROGRESS --> SSE[text/event-stream]
    SERVICE --> VALIDATED[ValidatedAnswerResult]
    VALIDATED --> MAP[Map safe terminal events]
    MAP --> SSE[text/event-stream]
```

The research route accepts a question and optional document and temporal filters. Workspace
identity comes from trusted request context. The stream can emit progress and `research.context`
with selected passages before validation. Validated answers emit each statement followed by its
ordered citations and one completion event. A citation can include its one-based
`retrieval_rank` in the final context sent to the answer model for that request.
Rejected results and full abstentions have no
validated statement or citation events. Local M1.5 failures can include the rejected claims, check
reasons, and selected excerpts as diagnostics. Stream responses disable caching, content sniffing,
and intermediary transformations so progress frames can be delivered promptly.

The spelling preview uses a reviewed English typo list and scoped company lookup for names,
tickers, and ambiguous wording. It returns up to eight code-point replacements for the exact
input. This read-only request makes no provider calls and creates no research or billing record.
The browser submits the chosen question separately through the normal research route.

Provider-backed completion and insufficient-evidence events can include `provider_usage` for the
same workspace and request. The summary includes reported tokens and usage-based micro-USD
estimates across attempts. It separates conservatively accounted amounts and flags unknown usage.
Vector database query charges are outside this ledger summary. An unavailable summary is omitted
and the answer still streams.

```mermaid
flowchart LR
    REQUEST[Evidence span GET] --> CONTEXT[Resolve trusted context]
    CONTEXT --> SERVICE[ResolveEvidenceSpanService]
    SERVICE --> READ[Short-lived read session]
    READ --> CANONICAL[Canonical span, document, and answer state]
    CANONICAL --> CHECK[Active, current, validated, and streamed]
    CHECK --> RESULT[EvidenceSpanResult and protected viewer URL]
```

The evidence route accepts no workspace identifier and exposes no object-storage location. It maps
unknown, foreign, stale, expired and unlinked canonical identifiers to the same `404 NOT_FOUND`
response. Incognito citations use [temporary references](../../../../../docs/04-security-and-operations.md#incognito-research)
issued only for validated output. A
successful response identifies the exact immutable document version, page, character range, text,
and hash, and its viewer target points back through the protected original-document route.
