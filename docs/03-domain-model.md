# Investment Research Archive — Domain Model

**Status:** Draft v0.1  
**Scope:** Conceptual V1 model with planned extension points  
**Related:** [01-product-scope.md](./01-product-scope.md), [02-system-design.md](./02-system-design.md)

## 1. Modeling principles

1. Every product record belongs to exactly one workspace unless explicitly defined as global reference data.
2. Original evidence and document versions are immutable; corrections create new versions.
3. Reprocessing creates new derived outputs, not new source evidence. The proposed, inactive
   [image evidence](#image-evidence-proposed) would be a labeled exception.
4. Retrieval chunks help find evidence but are not the evidence itself.
5. Every archive-derived answer statement resolves to an eligible span in an original document version.
6. Model output is an untrusted suggestion until schema and business-rule validation succeed.
7. Search indexes and AI traces are derived operational views, not canonical archive state.
8. Publication, public availability, archive ingestion, and system-recording times remain distinct.
9. Research annotations and rankings express judgments; they do not change evidence truth.

This document defines business meaning and relationships. SQL tables, ORM classes, indexes, and API payloads are designed later from this model.

## 2. Domain areas

| Area | Owns |
|---|---|
| Identity and workspace | Users, workspaces, memberships, and authorization scope |
| Companies | Companies, security listings, aliases, and watchlists |
| Archive | Documents, immutable versions, originals, metadata, associations, and lifecycle |
| Processing | Processing runs, structure blocks, chunk sets, chunks, and index state |
| Research | Conversations, requests, routes, retrieval runs, candidates, and query context |
| Answers and evidence | Answers, statements, evidence spans, citations, and validation results |
| Operations | Jobs, outbox events, index receipts, reconciliation, audit, and cost records |
| Structured knowledge — later | Actors, claims, metrics, forecasts, topics, profiles, and impact analysis |

## 3. Core V1 model

### 3.1 Identity and workspace

| Entity | Meaning | Important properties |
|---|---|---|
| `User` | Authenticated human identity | External identity-provider subject; no stored credentials |
| `Workspace` | Tenant, authorization, retention, indexing, and cost boundary | Type: private or sanitized demo |
| `WorkspaceMembership` | Time-bound access of a user to a workspace | V1 roles: owner, demo viewer |

All repository operations require an explicit `workspace_id`. Object keys, queue messages, retrieval-index partitions, audit events, traces, and costs carry the same boundary.

### 3.2 Companies and watchlist

| Entity | Meaning | Important properties |
|---|---|---|
| `Company` | Economic entity followed in the archive | Canonical name and optional display ticker |
| `SecurityListing` | Exchange-specific tradable security | Ticker, exchange, security type, optional ISIN/FIGI, validity period |
| `WatchlistEntry` | Workspace selection of a company | Active period and user attribution |

A document can have one display name set by the owner. It replaces the title on screen and in the
title search. The captured title of the version never changes and stays the reference for models and
for recognizing report periods. Without a display name, the short title of a SEC filing (section 3.3)
or the original title is shown. Migration
`0048_display_names` adds this name and the further names of a company
([ADR-0031](adr/0031-search-companies-named-in-the-question.md)).

A company is not a ticker. One company may have multiple active, historical, or exchange-specific listings.

**Implemented company foundation (2026-11-02):** The Companies module now defines an immutable
company identity with explicit workspace, creator, and UTC creation time. Display names use NFC
and collapsed whitespace, preserve case/accents/punctuation, and are bounded to 200 code points;
control, format, and surrogate characters are rejected. Casefolding derives a comparison key of
at most 600 code points without accepting that key from a create command. A create command contains
only the name; a safe summary contains company ID, display name, and creation time. Migration
`0015_company_identity` adds a canonical PostgreSQL store with workspace-scoped name uniqueness.
The repository checks trusted workspace/creator ownership, scopes every lookup, and retains the
caller's transaction boundary. Existing documents are not backfilled into companies. A downgrade
refuses to discard existing companies. The application service creates server-owned identities,
returns summaries only after commit, and hides unknown/foreign IDs behind the same absence error.
Exact name conflicts are distinct from unrelated integrity failures and uncertain commits; none
triggers an automatic creation retry. Bounded company discovery now supports literal normalized
name substrings with 20/default and 100/maximum page size. Internal continuation positions bind
workspace, query, size, and name/UUID ordering, contain no names/search text, and revalidate their
anchor against canonical scope and filters. They confer no authorization or snapshot guarantee.
The local [company HTTP interface](../backend/src/investment_research/modules/companies/README.md#local-http-interface)
exposes scoped creation and listing. Aliases, exchange listings, and watchlists remain follow-up work.

Each company can store one editable display ticker. The ticker is searchable and may be shared
by companies. Exchange-specific identity belongs to `SecurityListing`. A rename updates both the
display name and its comparison key while retaining the company ID and document links.

### 3.3 Documents and originals

| Entity | Meaning | Important properties |
|---|---|---|
| `Document` | Logical archive item visible to the user | Type, lifecycle state, current version reference |
| `DocumentVersion` | Immutable captured content edition | Version number, content hash, language, captured time, optional author or organization and username |
| `OriginalArtifact` | Immutable PDF or submitted-text original | Storage key, media type, byte size, checksum |
| `PublicationMetadata` | Source-time description of a version | Title, publication time, public-availability time, publisher text |
| `DocumentCompany` | Association between a document and company | Method, confidence, review status, reviewer |
| `DuplicateRelation` | Provenance-preserving exact duplicate link | Related versions, matching hash, detection time |

`Document` owns user-facing lifecycle. `DocumentVersion` owns immutable content. A text edit or corrected edition creates a new version; parsing or chunking changes do not.

Source-attribution edits are separate from the captured version and scoped to its workspace
and version. A saved edit can explicitly clear either display field. The archive and citation
viewer read the effective values. Edits do not change original bytes, processing runs, or
evidence spans, and permanent version deletion removes its edits.

The source field is `username` in the API and database. Migration `0023_source_username` only
renames the former `x_handle` columns; values, column types and nullability stay unchanged.
Validation remains 1–15 ASCII letters, digits or underscores with an optional leading `@`.
Display and case-insensitive filtering retain their existing behavior, including the generic
`handle` filter discriminator.

Automatic company assignments remain reviewable suggestions. A duplicate relation never silently deletes either archive item.

Migration `0016_document_companies` stores manual, reviewed links on logical documents. Each link
records the reviewer and review time. Composite foreign keys keep both ends in the same workspace.
Writes lock the active document, and permanent document deletion removes its links in the same
transaction. Existing documents start without links.

Migration `0040_sec_company_groups` remembers one reviewed local company per
workspace and SEC CIK, including reviewer and time. This company preference
is independent of the lifetime of an imported document. A verified capture
or reuse can initialize its first document assignment from that preference.
A nonzero assignment revision or any existing link prevents replacement.
SEC display titles use the current linked company and filing date without
mutating version metadata, source identity or evidence.
The catalog also exposes an optional `sec_sidebar_title` from the active
version's SEC form, distinct exhibit type and full filing date. Joint filers
must agree on this label. Otherwise the sidebar uses the regular title, as
it does for manual uploads. Display grouping never changes company links.

Migration `0052_sec_titles` adds a short title to each HTML filing, such as
"Q1 FY2027 Results", and the version of the
[fixed rules](../backend/src/investment_research/modules/sec/titles.py) that
made it. The catalog returns it as `sec_title`, without the company. A list
below a company shows it alone, with form and date below it. The open document,
its sources and the title search show ticker, filing date, short title, form and
exhibit type, such as "CDRG · 2026-11-05 · Material Agreement · 8-K". A company
without a ticker appears with its name, and a filing without a short title with
the name of its form. A name from the owner always wins. Short titles are labels
for people. The answer model, the evidence check and the grading of passages
still receive the title by form and month.

For verified SEC sources the catalog returns `sec_dates` independently of
the display name and company assignments. It contains the filing calendar day
(`filing_date`) and the timezone-aware acceptance instant (`acceptance_datetime`).
Each field is null if missing or if verified issuers disagree on its value.
Neither field substitutes for publication or public availability.

Manual PDF and pasted-text capture accept an optional `company_selection`
(JSON encoded in the PDF multipart field, an object for text). It contains
`company_ids` for local entries and optional `sec_groups` for reviewed CIK,
company ID or null, name and ticker choices. A new group, its CIK preference,
the initial links at revision one and the capture commit atomically. An empty
or omitted selection leaves revision zero. Conflicting or unavailable choices
reject capture with 409. No SEC document provenance is inferred from a company
assignment. Creating a local company manually remains a separate catalog write.

The assignment service replaces up to 20 distinct companies at a time. It checks the caller's
document version and assignment revision under an exclusive document lock. Each effective edit
advances the revision. An identical set keeps the revision and review provenance. The revision is
stored separately from the links so it survives clearing the set. Permanent purge removes both.

`GET /api/v1/documents/{document_id}/companies` returns the current version, assignment revision,
and company summaries. `PUT` replaces the set using `expected_document_version_id`,
`expected_revision`, `company_ids` and optional `sec_groups` using the same combined limit.
An empty selection clears the links while retaining CIK preferences. A stale edit returns `409`.
An unavailable document or company returns `404` without revealing workspace membership.

`PUT /api/v1/documents/companies` applies a single change to 1–100 distinct
document IDs. Each target carries its current version and the catalog's
`company_revision` as its expected revision. The server locks active documents
in ID order, checks workspace, versions and revisions, then resolves the shared
company selection once. An optional `remove_company_id` must be present on every
target. Alternatively, `remove_company_ids` removes up to 500 distinct companies
only where linked, each present on at least one target. The two removal modes
are mutually exclusive. Every bulk target must retain at least one company.
Other links survive. An already assigned destination is retained once.
Both editors require a nonempty result per document. New uploads can still
omit companies, and the single-document API retains its explicit clear operation.
Each changed document advances its revision once. The result counts changed
documents. A conflict, missing target, or per-document limit violation rolls
back the entire edit, including new SEC groups.

Local company pickers use `GET /api/v1/companies?assigned_only=true` to show
only companies linked to active documents in this workspace, before pagination.
Removing the last link hides the group without deleting its identity or CIK
preference. A name conflict during explicit creation can recover an empty group.

A document matches the company and attribution selection when it has any selected company,
author or handle. With no selections, this filter imposes no restriction. Date bounds,
workspace eligibility and explicit document restrictions still apply. Exact attribution matching uses the
current effective metadata and distinguishes authors from handles. The retrieval snapshot
retains these filters for follow-ups and evidence checks.

### 3.4 Processing and retrieval content

| Entity | Meaning | Important properties |
|---|---|---|
| `ProcessingRun` | One versioned intent to process a document version | Configuration versions, state, attempt count, current execution lease, timestamps, error summary |
| `PdfBatchMember` | One confirmed PDF replacement at a stable position in a workspace request | Request ID, position, selection digest, document version and processing run. Progress comes from the run. Purge cascades from that run. |
| `ProcessingStage` | Independently retryable step within a run | Stage type, attempt, state, input/output references |
| `StructureBlock` | Canonical parsed unit anchored to the source | Discriminated PDF-page or text-passage location, type, order, text, source offsets, optional printed positions of every number (`value_edges`) and of words beside the left side (`word_spans`), only from PDFium, never evidence |
| `ChunkSet` | Versioned chunking result for a document version | Chunker and configuration version; active flag |
| `Chunk` | Retrieval unit built from one or more blocks | Text, block references, token count, ordinal, optional [added search words](adr/0030-finding-and-citing-pdf-tables.md) that are never source text or evidence |
| `ChunkSourceRange` | One whole source block within a mapped chunk | Scoped set, chunk, block, member ordinal and half-open chunk offsets |
| `IndexReceipt` | Result of applying a chunk version to a vector index | Vector ID, embedding version, index state, timestamp |
| [Image text run](adr/0029-ocr-for-images-in-pdfs.md#storage-and-job) | Optional reading of the images in one PDF version. Off by default | Reader and renderer version, state, tries, due time, current lease |
| [Image text page](adr/0029-ocr-for-images-in-pdfs.md#storage-and-job) | Text read from the images of one page. It can be wrong and is neither source text nor evidence | Page, regions, state, text with gaps, boxes and linked table values |
| [Image evidence](#image-evidence-proposed) | Proposed. Binds one block of table rows read from an image to that image. Off by default | Image text run, page, boxes of the values, unit header, image checksum and size |
| [Document embedding cache](adr/0026-document-embedding-cache.md) | Optional rebuildable vector owned by one document version | Workspace, version, input and profile digest, checked vector payload |

[ADR-0025](adr/0025-sec-html-chunk-mapping.md) defines ordered
`ChunkSourceRange` records for the first SEC HTML chunk profile. Each
member maps a whole block to a half-open range within a single retrieval
chunk. The first block ID on the chunk is insufficient for citation
resolution. Legacy PDF and pasted-text chunks retain their single-block contract.
The [offline A.11 PDF candidate](adr/0025-sec-html-chunk-mapping.md#p31a11--offline-pdf-replacement)
uses the same range records for consecutive blocks within one physical page.
It preserves the original version, parser identity and page-relative positions.
Each replacement has its own block IDs. Historical references retain their old IDs.
Evidence spans remain relative to one immutable block for all profiles.

Structure blocks preserve source location independently of a particular chunking strategy. This allows chunks and embeddings to change without breaking historical citations.

Only one chunk set per configured retrieval profile is active for new searches. Historical answers retain references to the versions they used.

During M0, `ProcessingRun.attempt_count`, `lease_id`, and `lease_expires_at` provide the minimum
canonical ownership needed for safe at-least-once Celery delivery. A terminal run has no lease. M2
replaces this single-operation mechanism with the richer `ProcessingStage` retry and history model;
the M0 lease does not prematurely create stage records.

#### Image evidence (proposed)

[ADR-0029](adr/0029-ocr-for-images-in-pdfs.md#labeled-evidence) proposes a second kind of source.
It is built, off by default and needs owner acceptance.

- **The region of the page image is the source.** The stored text is a reading of it and always
  carries the label "Read from image".
- The rows have their own `ProcessingRun`, `ChunkSet` and blocks with the locator
  `PDF_IMAGE_REGION`. They never enter embeddings or the normal search.
- The page image is a derived object, kept with its checksum. Permanent deletion removes it.
- A row is eligible only beside the active text layer of the same document version.

In the local M1 profile a failed run remains terminal for ordinary queue delivery.
An explicit [indexing retry](17-sec-edgar-implementation-plan.md#8143--retry-processing)
can resume the same active output after a rejected embedding request. It preserves
the run identity, chunk set, original, delivery history and provider ledger. It
creates no new extraction or document version.

A [reviewed HTML retry](17-sec-edgar-implementation-plan.md#8145--retry-reviewed-sec-html)
uses a new processing run on the same active document version. The original,
failed run and immutable diagnostics remain unchanged. Only the newest run
determines processing status. No unapproved output becomes searchable.

### 3.5 Research requests and retrieval

| Entity | Meaning | Important properties |
|---|---|---|
| `Conversation` | Container for related research turns | Workspace, title and title source, active status, creation and latest activity |
| `ConversationTurn` | Ordered membership of one existing `ResearchRequest` in a conversation | Ordinal, output mode, content-free state and failure, submission key, input fingerprint |
| `ResearchRequest` | Immutable user question and effective context | Question, company/document filters, temporal mode, cutoff time |
| `ResearchRoute` | Routing decision for a request | Structured lookup, hybrid retrieval, or explicit combination; reason and version |
| `RetrievalRun` | One reproducible search execution | Query forms, filters, retrieval configuration, timing |
| `RetrievalCandidate` | Candidate from lexical, dense, or structured retrieval | Origin-local rank, raw score, final selection rank, later fused rank and reranker score |
| `ContextBundle` | Bounded evidence input sent to generation | Ordered candidate references and token budget |

Conversation context may populate explicit filters for a new request. It never becomes evidence by itself.

**Incognito research** is the exception to durable question and answer history. The in-memory
request and retrieval run contain the live query. Only copies with `[incognito]` in the
question, query and normalized query columns reach persistence. No conversation, turn, answer,
statement, statement relationship or validation report is written. Canonical source spans,
filters, candidate IDs, scores, timing and accounting records remain workspace-scoped.
These runs cannot be replayed from stored data. The browser supplies temporary history as untrusted
context. This grants no access to stored turns.
See [privacy limits](04-security-and-operations.md#7-secrets-privacy-logs-and-audit).

A turn references an immutable request instead of copying its question, prompt, or output; the
derived title is the only text taken from a question. A client submission key admits at most one
turn per workspace: the same key and input replay the recorded turn without a new run, while
changed input, an outdated expected ordinal, or a still-running turn is rejected. The turn is
staged in the same transaction as its request, before any provider call. Legacy requests remain
standalone and are never wrapped into fabricated conversations.

Follow-up resolution keeps the user's original question beside a separate standalone search
question. The deterministic resolver in `modules/research/follow_up.py` (English only) reads only
user questions, recorded search questions, outcomes, and restorable filters, never answers. It
resolves a follow-up against the immediately preceding eligible turn only through narrow, minimal
substitutions:

- a reporting period, such as "And in 2027?", "And H2?", "What about fiscal year 2027 to 2029?",
  or "And from 2027 to 2029?", including period-only references such as "How much was it in
  2027?" or "And the same metric for 2028?"; period expressions are kept verbatim;
- the preceding quarter ("the prior quarter", "the quarter before"), rolling Q1 over into Q4 of
  the previous year, but only from one explicit quarter;
- another named company ("What about <company>?") when the referent names exactly one company
  and no company filter, document selection, focus, or source attribution applies;
- an impact question ("How could that affect <target>?") whose referent has the form "What did
  <company> say about <topic> in <period>?", which keeps both periods on their own subjects;
- an independent disclosure ("And what about the <topic> disclosed by <company>?"), which stays
  standalone unless inherited sources would silently restrict it.

Company names are recognized only through the workspace's registered companies (exact
normalized name or ticker), never from capitalization; tickers shorter than three characters
need a `$` prefix. A recognized name only lets a rule copy it into the search question. It never
becomes a company filter, so third-party sources about the company stay eligible. The inactive
[search of named companies](adr/0031-search-companies-named-in-the-question.md) has its own rule,
which also accepts short names, and only adds candidates. Typographic
apostrophes, hyphens, and spaces are read as plain characters. Questions that point back through
continuation words, demonstratives such as "this" (but not "this year") or "that", "the other
one", pronouns without an earlier antecedent, a singular reference to a referent with several
subjects, removed or unfinished referents, several or unsupported periods, and filters that
cannot be restored exactly lead to a typed clarification instead of a guess. Reporting periods
named in text never set publication bounds or the cutoff. Omitted filters inherit from the
referent turn, supplied and cleared filters win, and an explicit reset inherits nothing. A company
filter change drops inherited focus, rejects an inherited document selection instead of widening
it, and never reuses earlier wording, so a follow-up that needs it asks for clarification instead.

An unnamed pair such as "Compare both companies" needs prior context. Standard mode asks
for clarification. AI-assisted mode can use linked history to identify the pair when
rewriting is eligible. A self-contained comparison such as "Compare IREN and Nebius"
does not require a previous turn.

The optional rewriter and the answer model can receive up to three consecutive answered
turns in chronological order. Each includes the original and effective question and up to
six validated statements of 600 characters each, with up to ten local reference aliases per
statement. Saved history stops at an independent question, a missing turn, unavailable
evidence or incomplete scope. A reset sends no history. Only current retrieved passages can
support claims. The answer model sees both the new wording and the effective search question.

A chat request stores the original wording. Its first retrieval run records the effective query
for the next turn, including after reload. A resolved turn sets `inherits_question` to mark a
dependency on its immediate predecessor. Document purge follows these links within the same
workspace and chat, replacing dependent turns with content-free placeholders until an independent
turn breaks the chain. Reset starts a fresh context. No additional copy of the prompt is stored.
Each turn needs fresh retrieval and validated evidence for its own answer.

### 3.6 Answers and evidence

| Entity | Meaning | Important properties |
|---|---|---|
| `Answer` | Versioned response to a research request | State, model/prompt version, coverage status, rendered text |
| `AnswerStatement` | Smallest independently supportable answer unit | Order, structured text, statement type, support status |
| `EvidenceSpan` | Stable source span in a document version | Structure-block reference, discriminated source locator, block-relative character offsets, exact text/hash |
| `StatementEvidence` | Link from a statement to supporting or conflicting evidence | Relationship type and display order |
| `AnswerValidation` | Server-side validation result | Rule, pass/fail, reason, timestamp |

An answer may be `complete`, `partial`, `insufficient`, or `conflicting`. Coverage describes the archive evidence available for the question; it does not claim real-world completeness.

Evidence relationships initially use `supports` and `conflicts`. Later structured knowledge may add `updates`, `supersedes`, or `answers` where their meanings are explicitly reviewed.

### 3.7 SEC HTML provenance, extraction and planned evidence

For an admitted HTML version, the scoped SEC source retains the index size,
successful transfer size and SHA-256, original SHA-256, policy, action and
optional half-open exclusion range in transfer bytes. The original artifact
holds the verified byte size and digest. Its size must equal the index size.
Pending reservations and PDF bindings have no HTML provenance. Reuse preserves
the first capture. Purging the source also removes these fields.

Under the [versioned text contract](adr/0024-sec-html-isolation.md#block-level-original-verification),
bind each immutable extraction to the workspace, document version, original
SHA-256, processing run, parser and normalization versions. Store the block
ID, ordinal, kind, canonical text and digest. Document offsets count Unicode
code points with one LF between blocks. A continuation (paragraph, or from v3.8 also list item or cell) records
that this LF represents a single normalized source space. The continuation
retains its own ordinal and block-relative citation bounds. Each nonempty physical cell uses
the existing TABLE kind and one-based table, row and cell ordinals. These
positions describe literal source order only. From SEC text v3.12, the manifest also stores the
columns and rows that a cell covers. [ADR-0032](adr/0032-assign-sec-table-values.md) derives labels
from them without storing these.

From SEC text v3.7, canonical block text preserves explicit superscript
digits such as `$500¹`. Compute offsets and digests on this representation.
A raised digit does not establish a link to a specific footnote. Previously
published text retains its original representation and offsets.

The internal `sec_html_extractions` record is unique per workspace and
processing run, with a composite reference including the document version.
For accepted results, `structure_blocks` stores the text, kind and range.
The ordered manifest binds each block ID and ordinal to the UTF-8 SHA-256
of its text, optional cell coordinates and paragraph continuation flag.
The run-level record also stores the original digest, parser and normalization
versions, status and content-free diagnostics. A review record has an empty
manifest and no published text even when the candidate count is positive.
Technical failures create no extraction record.

From SEC text v3.5, a partially usable run has `SUCCESS_WITH_WARNINGS`,
a `withheld_indent` or (from v3.8) `withheld_css` warning and nonempty
`withheld_ordinals`. The union of diagnostic groups covers those ordinals
in v3.8. In v3.9, `patterns_truncated` permits a subset when the detail
budget is exhausted. Only `withheld_ordinals` determines exclusion. Never
infer eligibility from missing group details. Keep superscript digits distinct
during compatibility normalization for lexical and contextual search.
The ordered ordinals identify the omitted candidate positions in ascending order. Candidate counts
and document character offsets include those positions. Only eligible
blocks receive persistent IDs and manifest entries. Never compact the
ordinals or use a manifest array index as the source ordinal. No chunk,
quotation or context window may bridge a withheld interval. Treat an
empty cell warning (`text_free_indent`) separately from omitted text.
Whole-document review and partial publication are mutually exclusive.

A blocked CSS-only review can be retried explicitly with a newer parser
when the stored run and receipt match a supported older pair, the original
still matches and no chunk set or provider operation exists. Retain the old
diagnostics and create a fresh run. The same parser, sparse text, unknown
profiles and inconsistent bindings remain ineligible. A published document
uses the separate replacement flow below.

A confirmed local SEC HTML parser upgrade binds `processing_runs.replaces_run_id`
to a searchable predecessor in the same workspace and immutable version.
The workspace and request UUID determine the new run ID. Replays must match
the version and predecessor. Allow one unfinished candidate for the current
version. Keep its lexical set inactive during indexing. Pending and failed
candidates cannot displace the active catalog status. After dense visibility
checks, recheck source, lease and predecessor, then switch the two sets and
mark the successor searchable in one transaction. Failure preserves the
old set. Historical citations retain their original run and block IDs.
Inactive vectors remain subject to canonical filtering until the repair tick
removes them. `processing_runs.vectors_removed_at` is the receipt that their
absence was confirmed. Blocks, chunks and evidence spans of the run stay.

The shared `StructureBlock` and evidence contracts recognize `HTML_BLOCK`.
The block ID identifies its immutable processing run. Evidence must match
the block's workspace, version and locator kind. The API locator contains
the block ID. The enclosing span carries the block-relative range.
Both page number and absolute plain-text offsets must be null. The
[isolated research path](17-sec-edgar-implementation-plan.md#84--isolated-mixed-research)
accepts a quotation only inside one verified member of a selected chunk.
The default runtime still restricts retrieval and citations to PDF and pasted text.

Require the exact quoted text at
the specified half-open code-point range within the cited block. Reject
invalid bounds and mismatched bindings. Never retarget a span to a newer
run or an identical passage elsewhere. Preserve [historical access rules](adr/0020-retained-answer-historical-source-access.md)
and purge derived records with their source. The extraction does not establish
browser visibility, financial relationships or exact HTML byte positions. Labels
under [ADR-0032](adr/0032-assign-sec-table-values.md) are derived data, not evidence. The period line under
[ADR-0033](adr/0033-show-period-line-of-sec-paragraphs.md) is original text of the same extraction. It
supports only the reporting period of the cited paragraph, and the span still covers this alone.

## 4. Core relationships

```mermaid
flowchart LR
    U[User] --> M[Workspace Membership]
    M --> W[Workspace]
    W --> D[Document]
    W --> C[Company]
    C --> SL[Security Listing]
    W --> WL[Watchlist Entry]
    WL --> C

    D --> DV[Document Version]
    DV --> OA[Original Artifact]
    D --> DC[Document–Company]
    DC --> C

    DV --> PR[Processing Run]
    PR --> SB[Structure Blocks]
    PR --> CS[Chunk Set]
    CS --> CH[Chunks]
    CH --> IR[Index Receipts]

    W --> CONV[Conversation]
    CONV --> RQ[Research Request]
    RQ --> RR[Retrieval Run]
    RR --> RC[Retrieval Candidates]
    RC --> CH
    RQ --> ANS[Answer]
    ANS --> ST[Answer Statements]
    ST --> SE[Statement Evidence]
    SE --> ES[Evidence Span]
    ES --> SB
```

The diagram shows ownership and traceability, not physical database cardinalities.

## 5. Lifecycles

### Document lifecycle

```text
ACTIVE → PURGE_PENDING → physical content removal
                            + COMPLETED deletion receipt
```

- The owner-approved local path has no restoration period; `PURGE_PENDING` immediately excludes content.
- Purging removes originals, vectors, canonical source content, and complete affected stored answers.
- A content-free deletion receipt outlives the document; detached cost accounting still counts toward budgets.
- [ADR-0019](./adr/0019-permanent-local-document-deletion.md) defines the retention matrix and gates.
  Backend admission, exact scoped cleanup, and atomic dependency purge are implemented. Database
  guards prevent source writes after exclusion. Versioned ID-only jobs execute cleanup through the
  worker with trusted workspace checks and bounded retries. Confirmed batch admission and scoped
  receipt reads are exposed through the HTTP contract in `docs/11-m1-contracts.md` Section 3.4.
  The website implements explicit batch confirmation and pending/completed receipt tracking.
  Manual browser/build verification and live Pinecone deletion verification remain pending.

### Conversation lifecycle

```text
turn: PENDING → COMPLETED | FAILED (content-free reason)
      any state → REMOVED (its request was purged by document deletion)
```

- A `PENDING` turn older than 30 minutes is recorded as `FAILED/INTERRUPTED` when the conversation
  is read, extended, or deleted, when its submission key is replayed, and when its run finishes late; it then no longer blocks
  follow-ups or deletion and cannot later become `COMPLETED`.
- Admission, chat deletion, and document deletion lock rows in one order: documents,
  conversations, research requests, then turns.
- Chat deletion is permanent and transactional. It removes the conversation, its turns, and only
  the requests it owns with their answers, statements, evidence links, validations, and retrieval
  history. Documents, vectors, and other conversations remain. Provider accounting is detached
  with `owner_deleted = true` and still counts toward budgets. A running turn blocks deletion.
- When document deletion purges a turn's request, the turn remains as a `REMOVED` placeholder with
  only its position, timestamps, and output mode; it has no request, fingerprint, or content and is
  never used to resolve follow-ups. A title derived from, or edited to contain words of, a removed
  first question is replaced with a neutral title; a user title without such words is kept.
- A turn finishes in the thread that runs its research, so a closed client connection does not
  leave it running. A retried submission key with equal input returns the existing turn instead
  of starting another run.
- Reading history uses stored records only: prompt exports and source lists are not retained,
  removed turns stay placeholders, and answers citing a document that is no longer active, or
  with a statement lacking a supporting citation, are withheld. History never regenerates content or calls a provider.

### Processing readiness

```text
CAPTURED → PARSING → LEXICAL_READY → INDEXING → SEARCHABLE
               ↘ FAILED              ↘ FAILED
```

Each failed stage can retry without repeating completed work unnecessarily. Optional enrichment has a separate status and cannot downgrade a searchable document.

### Answer lifecycle

```text
REQUESTED → RETRIEVING → GENERATING → VALIDATING → STREAMED
                    ↘ INSUFFICIENT      ↘ REJECTED / REGENERATED
```

Only validated statements are rendered as archive-derived claims. A failed generation attempt remains operational history, not a user-visible archive fact.

## 6. Time model

The model keeps these times separate:

| Time | Meaning |
|---|---|
| `published_at` | When the publisher states the material was published |
| `available_at` | Earliest supported time the material was publicly accessible |
| `ingested_at` | When it entered this workspace |
| `recorded_at` | When the system stored a record or decision |
| `valid_from` / `valid_to` | When a time-bound domain assertion applies |

Historical public-knowledge queries use `available_at`. Personal-archive-time queries additionally require that the document was present and eligible in the workspace by the selected cutoff.

Unknown time values remain unknown; the system does not silently substitute import time for publication or availability time.

## 7. Operations and consistency

| Entity | Meaning |
|---|---|
| `Job` | Durable business view of asynchronous work and retries |
| `OutboxEvent` | Canonical event written in the same transaction as its business change |
| `ReconciliationRun` | Comparison and repair of canonical active chunks versus indexed vectors |
| `AuditEvent` | Actor, workspace, action, target, time, and safe change metadata |
| `UsageRecord` | Provider, operation, model, tokens or units, latency, and estimated cost |

Queue delivery is at least once. Consumers therefore use deterministic identifiers and idempotency keys. Temporary queue-delivery state may disappear without losing canonical job intent.

## 8. Planned structured-knowledge extension

The following concepts are intentionally named now but are not required to complete V1:

| Concept | Purpose |
|---|---|
| `Actor`, `ActorAlias`, `Role`, `Affiliation` | Separate publisher, author, speaker, person, and organization identities |
| `ActorAssessment`, `ActorCompanyAssessment` | Versioned factual reliability, forecast reliability, expertise, stance, and relationship judgments |
| `ClaimOccurrence`, `ClaimAttribution` | A statement in a specific evidence span and its attributed speaker |
| `Proposition` | Reviewed normalized meaning shared by comparable claim occurrences |
| `MetricObservation` | Numeric value with unit, currency, period, and evidence |
| `Forecast`, `ForecastOutcome` | Prediction and later assessment as correct, incorrect, partial, or open |
| `ClaimRelation` | Reviewed support, contradiction, update, or supersession link |
| `Topic`, `TopicAlias`, `CompanyTopic` | Controlled topics and evidence-backed company relevance |
| `CompanyProfile`, `ProfileFact` | Versioned company facts with supporting evidence |
| `ImpactSuggestion`, `ImpactReview` | Watchlist effect with direction, directness, mechanism, horizon, confidence, and evidence |

Model extraction creates suggestions, never silently accepted facts or relationships. Human review, provenance, confidence, and model/configuration version remain attached to every promoted result.

## 9. Domain invariants

1. A record cannot reference content from another workspace.
2. A document version and original artifact are immutable after capture.
3. Reprocessing never changes the meaning or checksum of its source version.
4. A chunk must resolve to source blocks in exactly one document version.
5. A vector-search result is unusable until its chunk is active, authorized, and not deleted in canonical state.
6. An archive-derived answer statement has at least one validated evidence link.
7. An evidence span resolves to exact source text in the cited immutable version. A span read
   from an image would resolve to the reading and its image region (proposed).
8. Conversation history and model output are not evidence.
9. Missing evidence is represented as insufficient coverage, not a negative real-world fact.
10. Conflicting evidence remains attributable to each source.
11. Historical eligibility uses the explicitly selected temporal mode.
12. Scores, annotations, and AI suggestions retain method, version, author, and review status.

## 10. Deferred physical-design decisions

The implementation phase will decide:

- exact table boundaries and PostgreSQL data types;
- database constraints, indexes, partitioning, and row-level security policy;
- object-key and deterministic vector-ID formats;
- chunk and evidence-offset serialization;
- job payloads, retry policies, and outbox schemas;
- API request, response, event, and streaming contracts;
- which global reference values use enums versus versioned lookup tables.

Those decisions must preserve the meanings and invariants in this document rather than redefining them implicitly in code.
