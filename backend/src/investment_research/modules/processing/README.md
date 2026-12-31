# Processing

This module owns canonical processing intent, source-aware parsed structure, versioned chunk sets,
and lexical retrieval chunks. Celery delivery invokes the same application-owned services for
historical M0.0 PDF runs and new media-aware M1 runs.

## Contents

| File             | Responsibility                                                                                   |
| ---------------- | ------------------------------------------------------------------------------------------------ |
| `application.py` | Creates and reads runs, builds lexical output, and orchestrates one bounded processing attempt.  |
| `contracts.py`   | Defines immutable v1 page and v2 media-aware parser protocols, bounds, and exact block outputs.  |
| `domain.py`      | Defines processing lifecycle snapshots, source blocks, chunk sets, chunks, and their invariants. |
| `indexing.py`    | Orchestrates canonical claims, retries, and completion around derived dense indexing.            |
| `ports.py`       | Defines parser, verified-original-provider, repository, and processing unit-of-work contracts.   |
| `search_context.py` | Adds the report title and missing table headings as search words. No active profile uses it. |
| `pdf_table_pairs.py` | Links PDF table rows to their column labels in an earlier chunk, or refuses if in doubt. Off by default. |
| `pdf_table_values.py` | Assigns the values of continued PDF table rows to their columns, by printed position if known, and finds the row a question names. Off by default. |
| `value_positions.py` | Printed right edge of every number of a PDF page, and the comparison of columns. Never evidence. |
| `page_images.py` | Defines the contracts for finding and rendering images without readable text. Off by default. |
| `image_reading.py` | Lists the pages with unread images and reads one page in both sizes. |
| `image_text_runs.py` | Defines the run, its retries and the job that does one step per message. Off by default. |
| `image_text_persistence.py` | Maps the runs and pages of image text. Answers must not import it. |
| `image_text.py` | Accepts numbers only if both sizes agree. Shows every other number as a gap. |
| `image_evidence.py` | Defines citable table rows, their marks and the stored page image. Off by default. |
| `image_evidence_build.py` | Writes one line per table row and leaves out values that the text layer covers. |
| `image_evidence_persistence.py` | Binds each block of rows to its image. Finds the text layer it depends on. |
| `table_positions.py` | Links a number to row label and column heading by position. |
| `persistence.py` | Maps four PostgreSQL tables, generated lexical vectors, indexes, and scoped repository behavior. |

## Text in PDF images

`DocumentImageReader` asks the parser for pages with unread images. It then gets each page at
2,000 and 1,500 pixels and has both images read by the OCR service. The result is derived text.
It is not a source block, a chunk or evidence. Only checked table rows can become
[labeled evidence](../../../../../docs/adr/0029-ocr-for-images-in-pdfs.md#labeled-evidence), in
their own processing run and only with `INVESTMENT_RESEARCH_PDF_IMAGE_EVIDENCE`.

- A number counts only if both sizes read it alike at the same place. A raised sign in the line
  or an almost touching number rejects it. It then appears as `[?]`.
- A table value is linked only if its row label and column heading have no gap.
- `ReadImageTextService` does one step per message: list the pages, or read one page. The stored
  run says what comes next, so a lost message or a stopped worker loses nothing.
- An unreadable page does not stop the others. If a service does not answer, the step is tried
  three times. Two such pages in a row stop the run.
- At most 60 pages are read. Failed and skipped pages stay visible in the table.

The worker registers the job only with `INVESTMENT_RESEARCH_PDF_IMAGE_TEXT`, which is off by
default. PDFs that were in the archive before need the command
`python -m investment_research.request_image_text`. See
[ADR-0029](../../../../../docs/adr/0029-ocr-for-images-in-pdfs.md).

## PDF cost preview (P3.1A.10)

`GET /api/v1/processing-runs/by-version/{version_id}/pdf-layout-preview?expected_run={run_id}`
requires an enabled M1 profile with a configured monthly budget. Only the
current, active, searchable PDF in the caller's workspace qualifies. Verify
the artifact checksum and complete one-to-one block mapping in a read-only
snapshot. Return an unavailable response for stale or inconsistent layouts.
Bound the on-demand read to 20,000 blocks, the parser's maximum character
count and 4,000 characters per block. This limit applies to previews only.

Use the saved blocks and current document category for the shared layout.
Preserve page boundaries. The estimate uses the indexer's batch sizes,
UTF-8 reservation units, per-request rounding and maximum provider attempts.
It assumes a full pass without reuse. The remaining monthly budget includes
outstanding reservations. The projection excludes vector-store charges and
any subsequent job resubmissions. It never authorizes or schedules an update,
changes processing versions, sends source text or reserves money.

## Ownership and provenance

```mermaid
flowchart LR
    DV[DocumentVersion] --> PR[ProcessingRun]
    PR --> SB[StructureBlock<br/>source text and offsets]
    PR --> CS[ChunkSet<br/>versioned configuration]
    SB --> C[Chunk<br/>retrieval text]
    CS --> C
    C --> TSV[English tsvector]
    TSV --> GIN[GIN index]
```

`StructureBlock` preserves locator kind, order, exact text, and source offsets independently of chunking strategy. A `PDF_PAGE` block requires a physical page number and stores page-relative offsets. A `TEXT_PASSAGE` block has no page number and stores absolute character offsets into the immutable plain-text original. The database enforces these mutually exclusive shapes. `Chunk` is the retrieval unit. The M0.0 subset anchors each chunk to one block; a later reviewed schema may add an ordered association for chunks spanning several blocks without changing block or chunk identity.

The standalone colon-format transcript detector reads blocks from one processing run in
source order. It uses moderator announcements, opening introductions, participant lists, and
repeated labels with conversational openings to identify speaker changes. Opening conference-call
introductions confirm full names, treating common titles such as `Dr.` within the list as part of
the introduction. Each change records the exact label range in block-local character offsets.
Analyst and ambiguous labels carry no speaker name.

`transcript_qa.py` detects FactSet-style speaker headers after the question-and-answer
heading. It reads a name and a role line ending in `Q` or `A` after a divider or page furniture.
The detector uses the same roles and source ranges as the colon detector. It also reports
recognized page headers, footers, and dividers as exclusions so passage ranges can continue
across a page without including those lines.

`transcript_bio.py` recognizes `Q - Name {BIO ...}` and `A - Name {BIO ...}` labels in a
`Questions And Answers` section. It preserves any speech following the label on the same line.
The label supplies the answering speaker's name. Unreadable Q/A labels end the preceding turn.

`transcript_exchanges.py` pairs an analyst turn with consecutive confirmed speaker turns.
It consumes ordered label ranges and roles through the same contract for any transcript
format. The colon detector includes unconfirmed labels as cutoffs for this path. An operator,
unknown label, or new analyst turn closes the current exchange. Each question and reply
contains exact ranges into the source blocks, excluding the label and surrounding whitespace.
`transcript_context.py` projects recognized exchanges onto the canonical source blocks consulted
by the source-ID research profile. It uses the first supported layout with complete exchanges.
The projection retains answer labels and bounded question excerpts separately from the citable
answer text. Derived context is computed on read for eligible transcript documents.

```mermaid
flowchart TD
    ORIGINAL[Immutable original] --> KIND{Media-aware locator}
    KIND -->|application/pdf| PDF[PDF_PAGE<br/>page required<br/>page-relative offsets]
    KIND -->|text/plain| TEXT[TEXT_PASSAGE<br/>no page<br/>absolute source offsets]
    PDF --> BLOCK[StructureBlock]
    TEXT --> BLOCK
    BLOCK --> CHUNK[Retrieval Chunk]
```

## Lifecycle

```mermaid
flowchart LR
    CAPTURED -->|claim| PARSING[PARSING<br/>active lease]
    PARSING -->|M0 lexical-only completion| M0_READY[LEXICAL_READY<br/>terminal, no lease]
    PARSING -->|M1 commit canonical chunks| M1_READY[LEXICAL_READY<br/>active lease]
    M1_READY --> INDEXING[INDEXING<br/>active lease]
    INDEXING --> SEARCHABLE[SEARCHABLE<br/>terminal, no lease]
    PARSING -. permanent failure .-> FAILED[FAILED<br/>terminal, no lease]
    M1_READY -. permanent failure .-> FAILED
    INDEXING -. permanent failure .-> FAILED
```

State, timestamps, attempt metadata, and safe error summaries must agree. `claim_for_processing`
claims `CAPTURED` or reclaims an expired `PARSING` run. Historical M0 runs use
`mark_lexical_ready`, which clears the lease and makes `LEXICAL_READY` terminal. M1 runs use
`mark_lexical_ready_for_indexing`, retain the same lease through `begin_indexing`, and clear it only
when `mark_searchable` confirms completion. `claim_for_indexing` can reclaim an expired active
`LEXICAL_READY` or `INDEXING` run without repeating parsing. `mark_failed` applies to every active
stage. `expire_lease_for_retry` makes an owned lease immediately reclaimable, while
`mark_attempts_exhausted` closes an abandoned run after the configured attempt ceiling.

Each operation returns a new fully validated immutable snapshot; it does not mutate the earlier
state. Direct jumps, active-lease theft, stale-lease completion, restarting a terminal run, and
dense-index transitions with an M0 disabled configuration raise typed processing transition errors.
Migration `0006_m1_indexing_lifecycle` enforces the same rules in PostgreSQL while preserving
historical M1 runs that already ended at terminal `LEXICAL_READY` before indexing orchestration
existed.

`attempt_count` records successful canonical claims, not broker deliveries. `lease_id` is the
current attempt's ownership token, and `lease_expires_at` is the earliest UTC instant at which a new
attempt may reclaim the run. M0 permits three attempts and uses a 360-second lease, which exceeds
the maximum configurable 300-second processing timeout plus shutdown grace. The Celery task uses
`expire_lease_for_retry` only for classified transient infrastructure failures; permanent parser
and protocol failures become terminal `FAILED` states.

**M2 expired-execution eligibility (2026-10-22):** `ProcessingRun.can_reclaim_expired` is a
read-only snapshot rule for leased `PARSING`, active `LEXICAL_READY`, and `INDEXING` work. It
requires the execution lease to expire and an attempt to remain under the caller's existing
profile; publication age cannot substitute for expiry. Untouched `CAPTURED`, completed lexical
work (including historical M1), `SEARCHABLE`, and `FAILED` return false. The rule does not clear
leases, increment/reset attempts, create delivery intent, or authorize source access. A database
recovery operation must lock/reload the canonical run, recheck workspace and active/current source,
and preserve existing execution claims. A stale snapshot cannot authorize a newly leased attempt.
Delivery's targeted `recover_expired` database operation now uses this check under canonical
source/run locks and compares the expected execution lease ID. Delivery's bounded expired-work
scan now carries those observed tokens into separate requalification transactions. Delivery's
opt-in drain can requalify and publish prepared later-generation intent when explicitly given the
existing profile's attempt ceiling; it never increments execution counts itself. Normal runtime
activation and complete recovery gates remain pending in M2 Step 1.

`IndexProcessingRunService` owns the database boundary around derived indexing. Its first short
transaction locks the run, verifies or reclaims the lease, advances `LEXICAL_READY` to `INDEXING`,
and loads the active canonical chunks. It then closes the transaction before invoking Search's
provider-neutral `IndexActiveChunksService`. Only after every deterministic vector is visible does
a second short transaction verify the unchanged leased snapshot and commit `SEARCHABLE`.
Transient provider failures expire the owned lease and request bounded redelivery; permanent or
exhausted failures store only a safe terminal summary. An expired `LEXICAL_READY` or `INDEXING` run
reloads chunks from PostgreSQL and never reparses the original.

Parser, parser configuration, chunker, chunking configuration, lexical configuration, embedding
configuration, and dense-index configuration versions are immutable properties of a run.
`update_run` changes only lifecycle fields. The processing service supplies a bounded, sanitized
failure summary rather than storing an exception message or document content directly.

The capture-time profile snapshots the complete processing intent before asynchronous work begins:

| Profile | Lexical configuration     | Embedding configuration                 | Dense-index configuration                          |
| ------- | ------------------------- | --------------------------------------- | -------------------------------------------------- |
| M0.0    | `m0.0-english-lexical-v1` | `m0.0-embedding-disabled-v1`            | `m0.0-dense-index-disabled-v1`                     |
| M1      | `m1-english-lexical-v1`   | `openai-text-embedding-3-small-1536-v1` | `pinecone-serverless-cosine-1536-aws-us-east-1-v1` |

These values describe which versioned behavior a run requires; storing them does not itself call an
embedding or vector provider. The default M1 worker now passes the retained parsing lease to the
canonical indexing service, which consumes those snapshots through the approved OpenAI embedding
and Pinecone data-plane adapters. Migration `0005_m1_indexing_config` preserves historical lexical
intent, backfills disabled values for M0-era runs, and backfills the fixed M1 values for M1 lexical
runs.

The capture use case asks this module's `create_captured_processing_run` factory to create the
initial durable intent. The caller supplies the active versioned profile and trusted workspace
context, so the documents module does not duplicate processing configuration knowledge. API
captures now use the M1 media-aware profile; historical tests and records retain the explicit M0.0
profile. The worker asks the parser service for the parser that a run recorded. It refuses a run
whose parser is not available rather than silently substituting different parsing semantics.

M1 runs with `m1-source-block-config-v2` replace NUL characters in derived PDF blocks with
spaces before PostgreSQL persistence. This preserves page-relative character offsets and
avoids joining adjacent words. Blocks with no remaining visible text are dropped. Original PDF
bytes, pasted-text handling, and recorded earlier chunking configurations remain intact.

## Parser boundary

```mermaid
flowchart LR
    ORIGINAL[ProcessingOriginal<br/>verified stream plus media type] --> PORT[DocumentParser port]
    LIMITS[ParserLimits<br/>pages and extracted characters] --> PORT
    PROFILE[Recorded parser profile] --> PORT
    PORT --> V1[Historical ParsedDocument<br/>ordered PDF pages]
    PORT --> V2[ParsedPdfDocument or ParsedTextDocument<br/>ordered exact blocks]
    V1 --> MAPPING[build_lexical_output]
    V2 --> MAPPING
    MAPPING --> BLOCKS[StructureBlocks and one-to-one Chunks]
```

The application owns both sides of this boundary. `ParserLimits` describes fail-closed extraction
limits. Protocol v1 retains ordered PDF page text. Protocol v2 adds the canonical media type and
returns validated PDF-page or pasted-text source blocks. A concrete PDF library remains behind
the `DocumentParser` port and cannot leak library-specific page objects into domain or persistence
code. The parser does not create blocks, chunks, or evidence spans; those require application-level
versioning and provenance rules.

The isolated parser runtime reads new PDFs with the PDFium adapter in `infrastructure/parsing`. The
BSD-3-Clause-licensed `pypdf` adapter stays for waiting runs, the M0 regression profile and the way back. It opens PDFs in strict mode, rejects encrypted documents, checks the page
limit before extraction, and checks the cumulative extracted-character limit after every page. The
processing profile records the exact locked parser version. `INVESTMENT_RESEARCH_MAX_PDF_PAGES` and
`INVESTMENT_RESEARCH_MAX_EXTRACTED_CHARACTERS` configure the active bounds, while the contracts
retain absolute safety ceilings.

Individual blank pages remain in the result so later citations retain physical PDF page numbering.
The application service rejects a document with no usable text before it creates lexical output.
Process-level CPU, memory, process-count, temporary-storage, and wall-clock bounds belong to the
isolated parser and Celery runtime rather than this in-process data contract.

## Processing application flow

`ExecuteProcessingJobService` is the application boundary for a validated `ProcessingJobV1`. It
resolves the trusted context from server-controlled identity state and requires the job's workspace
identifier to match before forwarding only the run identifier to `ProcessDocumentService`. For an
M1 run returned in `LEXICAL_READY` or `INDEXING`, it then passes the same owned lease to
`IndexProcessingRunService` only when this invocation acquired that lease while parsing. A
pre-existing dense stage carries no ownership claim, so indexing must reject its active lease or
reclaim it after expiry. A foreign job and an unknown run therefore produce the same non-disclosing
unavailable result, while terminal redelivery remains a no-op.

```mermaid
flowchart LR
    JOB[Validated ProcessingJobV1] --> CONTEXT[Resolve server-controlled context]
    CONTEXT --> MATCH{Workspace matches?}
    MATCH -->|no| HIDDEN[ProcessingRunUnavailableError]
    MATCH -->|yes| PARSE[ProcessDocumentService]
    PARSE -->|M0 terminal or FAILED| DONE[Return canonical run]
    PARSE -->|M1 LEXICAL_READY or INDEXING| INDEX[IndexProcessingRunService]
    INDEX --> DONE
```

`ProcessDocumentService` accepts only a trusted `WorkspaceContext` and a processing-run identifier.
It does not receive ORM objects from the API or hold a database transaction open while pypdf works.
The repository locks a run with `SELECT ... FOR UPDATE` before each lifecycle write, preventing two
workers from claiming or completing the same snapshot concurrently.

```mermaid
flowchart LR
    INPUT[WorkspaceContext and run ID] --> START[Transaction 1<br/>lock scoped run]
    START -->|CAPTURED or expired lease| PARSING[Commit PARSING<br/>attempt + 1 and new lease]
    START -->|active lease| BUSY[Refuse concurrent duplicate]
    START -->|terminal| NOOP[Return terminal no-op]
    START -->|expired at limit| EXHAUSTED[Commit safe FAILED]
    PARSING --> ORIGINAL[Open and verify original<br/>separate read session]
    ORIGINAL --> PARSER[Bounded DocumentParser]
    PARSER --> BUILD[Build blocks and chunks]
    BUILD --> SUCCESS[Transaction 2<br/>lock run and verify lease owner]
    SUCCESS --> MODE{Dense indexing enabled?}
    MODE -->|no, historical M0| M0_READY[Commit LEXICAL_READY<br/>clear lease]
    MODE -->|yes, M1| M1_READY[Commit LEXICAL_READY<br/>retain lease]
    ORIGINAL -. failure .-> FAILURE[Fresh transaction<br/>lock run]
    PARSER -. failure .-> FAILURE
    BUILD -. failure .-> FAILURE
    SUCCESS -. rollback .-> FAILURE
    FAILURE --> FAILED[Verify lease owner<br/>commit sanitized FAILED and clear lease]
```

Only short database operations occur inside the write transactions. Parser errors are raised back
to the active execution adapter after the canonical `FAILED` state is committed. Exception text is
untrusted and is therefore mapped to bounded application-owned summaries instead of being stored
verbatim. Missing and foreign run identifiers both produce `ProcessingRunUnavailableError`. An
active duplicate raises `ProcessingRunAlreadyActiveError` without opening the original; the Celery
task acknowledges an ordinary concurrent duplicate as a no-op. When the broker marks the delivery
as a redelivery after worker loss, the same exception carries the canonical lease expiry so the
task can defer itself until that run is reclaimable. A stale worker whose lease was replaced
receives `ProcessingRunConflictError` before derived output is written.

## Processing status

`GetProcessingRunService` is the read-only application boundary used by FastAPI. It accepts the
trusted workspace context and one processing-run UUID, opens a short-lived read unit of work, and
returns the immutable domain snapshot. It does not claim a run, update state, or invoke the parser.

```mermaid
flowchart LR
    API[Status route<br/>run ID only] --> CONTEXT[Server-owned WorkspaceContext]
    CONTEXT --> SERVICE[GetProcessingRunService]
    SERVICE --> READ[ProcessingReadUnitOfWork]
    READ --> REPOSITORY[ProcessingStatusRepository.get_run_by_id]
    REPOSITORY -->|visible| RUN[ProcessingRun snapshot]
    REPOSITORY -->|unknown or foreign| MISSING[Same unavailable result]
```

The API maps a visible snapshot to `ProcessingRunResult`, which contains no workspace identifier or
processing configuration. `error_summary` is present only for `FAILED` and was sanitized by the
processing service before persistence.

`get_latest_for_versions` accepts a `ProcessingStatusQuery` with at most 100 version IDs. It opens one short read
session and asks `list_latest_runs_for_versions` for a single batch. An empty batch opens no
session. The repository filters by workspace before ranking each version's runs by `created_at`
descending and UUID descending, then returns only the first run per version. Missing, foreign,
and unknown versions produce no entry; no state is invented for them.
The document catalog applies that same ordering in its own query so the displayed status
and the status filter use the same snapshot.

`ProcessingReadUnitOfWork` exposes the narrow `ProcessingStatusRepository` port rather than the
write-capable processing repository. Both ports use the same SQLAlchemy implementation, but status
callers have no application-level claim, locking, or update methods available.

This is a latest-run status snapshot, not a claim that the version is eligible for retrieval.
The catalog and status reads use separate short sessions, so they are not an atomic cross-module
snapshot. Opening an original and researching a document still apply their own canonical checks.
No processing transitions, locks, parser work, provider requests, or schema changes occur here.

## Isolated parser adapter

The Celery worker receives `HttpDocumentParser` through the existing `DocumentParser` port. The
adapter selects the immutable protocol from the run's recorded parser profile. Historical M0.0 PDF
runs use `ParserRequestV1`/`ParserResponseV1`; M1 PDF and pasted-text runs use
`ParserRequestV2`/`ParserResponseV2`. The application service does not know whether parsing occurred
locally or across the isolated transport.

```mermaid
flowchart LR
    SERVICE[ProcessDocumentService] --> PORT[DocumentParser port]
    PORT --> HTTP[HttpDocumentParser]
    HTTP -->|v1 historical PDF| V1[Credential-free parser app]
    HTTP -->|v2 media-aware| V2[Credential-free parser app]
    V1 --> PYPDF[PypdfDocumentParser]
    V2 --> CHILD[Terminable parser child]
    CHILD --> MEDIA[MediaAwareDocumentParser]
```

Transport, protocol, document, and limit failures use application-owned exception types. This lets
the processing service persist a safe canonical failure without storing HTTP, pypdf, or untrusted
exception details. See the [parsing infrastructure README](../../infrastructure/parsing/README.md)
for the complete protocol boundary.

| Observed parser failure                 | Application category   | Canonical outcome                                                                                           |
| --------------------------------------- | ---------------------- | ----------------------------------------------------------------------------------------------------------- |
| Timeout or abrupt connection loss       | `ParserTransportError` | Expire the lease and retry; after the third claim, store `FAILED` with `Processing attempt limit exceeded`. |
| Malformed or contract-breaking response | `ParserProtocolError`  | Store `FAILED` after the first claim with `Document parsing failed safely`.                                 |

PostgreSQL integration tests exercise these categories through the real HTTP adapter. They require
the original bytes to remain unchanged, the terminal lease to be cleared, and no structure block,
chunk set, or chunk to be committed for a failed parse.

## Lexical mapping

`build_lexical_output` accepts only a run in `PARSING`. Historical v1 output still maps every
non-blank parsed page to one `PARAGRAPH` structure block and one matching chunk. The complete page
text remains untrimmed with offsets `0` through `len(text)`; blank physical pages create no records
but later page numbers do not shift.

For v2, the isolated parser has already produced exact bounded blocks. The builder copies each
locator kind, physical page number when present, block type, ordinal, text, and source range without
reinterpretation. It creates exactly one chunk per block with identical text and the same ordinal.
Pasted-text ranges are absolute codepoint offsets into the normalized immutable original; PDF
ranges are relative to the extracted text of the named physical page.

```mermaid
flowchart LR
    V1[Protocol v1<br/>pages 1, blank 2, and 3] --> BUILDER[build_lexical_output]
    V2[Protocol v2<br/>exact ordered source blocks] --> BUILDER
    RUN[PARSING ProcessingRun<br/>workspace and versions] --> BUILDER
    BUILDER --> CS[One active ChunkSet]
    BUILDER --> B1[Block 0<br/>physical page 1]
    BUILDER --> B2[Block 1<br/>physical page 3]
    B1 --> C1[Chunk 0]
    B2 --> C2[Chunk 1]
    CS --> C1
    CS --> C2
```

M0.0 and M1 currently record whitespace-separated word units in `token_count`; their distinct
versioned profiles make that deliberately simple rule and their different block policies explicit.
A later tokenizer or chunking strategy creates a new configuration and chunk set rather than
altering historical output. A document with no visible blocks fails before any lexical records are
created.

## Lexical output transaction

```mermaid
flowchart LR
    CTX[Trusted WorkspaceContext] --> REPO[ProcessingRepository]
    SB[StructureBlocks] --> REPO
    CS[ChunkSet] --> REPO
    C[Chunks] --> REPO
    REPO --> CHECK[Scope and relationship checks]
    CHECK --> SESSION[Caller-owned SQLAlchemy Session]
    SESSION -->|commit all or rollback all| PG[(PostgreSQL)]
```

Composite foreign keys repeat workspace, run, and document-version identifiers so PostgreSQL can reject cross-workspace or cross-run relationships directly. A partial unique index permits only one active chunk set per document version and lexical configuration.

`list_active_chunks` is the canonical handoff from processing persistence to the embedding
orchestrator. It requires trusted workspace context, joins the requested run to an active chunk set
with the same lexical configuration, and returns immutable chunks ordered by ordinal and chunk ID.
Unknown and foreign run identifiers both return an empty sequence. A resumed `LEXICAL_READY` or
`INDEXING` attempt can therefore rebuild the same embedding inputs from PostgreSQL without parsing
the original again or trusting vector-provider state.

PostgreSQL derives `chunks.search_vector` from `chunks.text` using the explicit English configuration and stores it as a generated column. A GIN index supports lexical candidate lookup. The application never writes the vector directly, and the configuration version records which retrieval behavior produced the active set.

### Confirmed PDF layout trial

Under `/api/v1/processing-runs/by-version/{version_id}`, read
`GET /pdf-layout-preview?expected_run={active_run_id}` for the embedding version,
estimated costs, pending run and submission availability. This read never
queues work. For a current PDF there is nothing to update.

Confirm with `POST /pdf-layout-upgrade` and
`confirmed=true`, a fresh `request_id`, `expected_run`, `preview_config`,
`embedding_config_version` and `with_retries_micro_usd` from the reviewed quote.
Reuse the request ID after ambiguous delivery. The 202 response identifies the
candidate for `GET /api/v1/processing-runs/{processing_run_id}`.
Refresh after a 409 conflict. Disabled or inaccessible upgrades return 404.
[ADR-0025](../../../../../docs/adr/0025-sec-html-chunk-mapping.md#p31a11--offline-pdf-replacement)
defines the switch and retry boundaries.

### Selected PDF updates

Under `/api/v1/processing-runs/pdf-batches`, use `POST /preview` with
`items` containing 1–20 distinct `document_version_id` and `expected_run`
pairs. The free quote reports the action, target embedding version and cost
per PDF, the aggregate retry ceiling and the shared remaining budget.
Changing the selection invalidates the quote and consent.

Confirm with a POST to the collection. It needs the same
ordered items plus `request_id`, `quote_digest`, `with_retries_micro_usd`
and `confirmed=true`. The 202 response and `GET /{request_id}` return progress
in selection order for accessible current members. Reuse the same request ID
and body after ambiguous submission. Refresh the selection on conflict.

With the action `reread` the worker reads the immutable original again with another
profile. `projected_chunks` is then `null`, and `embedding_bytes` is the most text the
confirmation pays for. A run with more text fails before any provider request. The
application offers this for PDFs that were read with an earlier profile, see the
[activation plan](../../../../../docs/18-pdfium-activation-plan.md).

One hour after a run finished without active text, the worker removes its vectors
([`vector_cleanup.py`](../search/vector_cleanup.py)). Its blocks and chunks stay.

The archive dialog can resume tracking while mounted. Closing it does not
cancel processing. Missing members must never be treated as completed work.
