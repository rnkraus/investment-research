# Investment Research Archive — Delivery Plan

**Status:** Active v1.12 — M2 Step 1 accepted locally; bounded M3 archive discovery implemented; product order moved to [16-product-roadmap.md](./16-product-roadmap.md)
**Approach:** Lean proof of value, then local-first vertical slices, evidence before agents

**Related:** [01-product-scope.md](./01-product-scope.md), [02-system-design.md](./02-system-design.md), [03-domain-model.md](./03-domain-model.md), [04-security-and-operations.md](./04-security-and-operations.md), [07-m0-0-architecture-flows.md](./07-m0-0-architecture-flows.md), [08-m0-0-implementation-plan.md](./08-m0-0-implementation-plan.md), [09-m0-implementation-plan.md](./09-m0-implementation-plan.md), [10-m1-implementation-plan.md](./10-m1-implementation-plan.md), [12-m2-implementation-plan.md](./12-m2-implementation-plan.md), [13-m1-5-rag-quality-plan.md](./13-m1-5-rag-quality-plan.md), [16-product-roadmap.md](./16-product-roadmap.md)

## 1. Delivery strategy

Build the smallest complete research path first:

```text
Import → Process → Search → Answer → Validate → Open citation
```

Then improve reliability, retrieval quality, user experience, and operations around that path.

Working rules:

- prove the core product and evidence contract in M0.0 before building the production-shaped local stack;
- deliver end-to-end behavior instead of completing one technical layer at a time;
- keep M0.0 local-only and, from M0 onward, keep the application in Docker Compose until the core journey is reliable;
- use a small public fixture corpus before a real private archive exists;
- separate deterministic correctness tests from corpus-quality evaluation, and establish a small representative baseline before retrieval choices become release candidates;
- version prompts, models, parsers, chunks, embeddings, and retrieval configuration from the start;
- add an ADR only when a significant decision is made, not for routine implementation choices;
- do not add LangGraph until direct RAG has stable traces and a measured limitation.

## 2. Definition of done

M0.0 is governed by its narrower proof-specific constraints and exit gate. For M0 through M9, a milestone is complete only when:

- its user-visible path works end to end;
- important failure and retry behavior is implemented;
- authorization and workspace boundaries are tested;
- migrations and configuration are reproducible;
- logs, traces, and useful error states exist;
- relevant unit, integration, and acceptance tests pass;
- documentation and ADRs match the implemented behavior;
- no known critical security or evidence-integrity issue remains.

## 3. Milestone overview

| Milestone | Outcome | Main exit gate |
|---|---|---|
| M0.0 — Lean proof of value | The core archive promise is demonstrated with minimal local infrastructure | One known question produces a validated answer whose citation opens the exact fixture location |
| M0 — Engineering foundation | Reproducible local development and basic delivery checks | One command starts the stack and automated checks pass |
| M1 — Thin vertical slice | One document can produce one validated cited answer | Citation opens the exact original location |
| M1.5 — RAG quality proof | The existing local RAG path is more robust and measured for a portfolio demonstration | Reviewed cases show reproducible quality, exact citations, latency, cost, and limitations |
| M2 — Reliable ingestion | Imports, retries, versions, reprocessing, and deletion are consistent | Failure and stale-index scenarios preserve canonical state |
| M3 — Archive and discovery | Documents and companies can be browsed, filtered, and searched | Exact, lexical, and semantic discovery work together |
| M4 — Production-shaped direct RAG | Routed hybrid retrieval, reranking, conversation, and evidence rules work | Critical correctness cases and the expanded representative quality baseline pass |
| M5 — Local release hardening | Security, recovery, observability, and cost controls are exercised | All local release gates pass |
| M6 — Public portfolio demo | Sanitized read-only demo is safely hosted | Public-release security, operations, and pre-demo quality gates pass |
| M7 — Expanded corpus evaluation | Retrieval and answer changes are compared on broader real use cases | Baselines and regression gates are evidence-based |
| M8 — Structured research knowledge | Claims, topics, profiles, and impact suggestions become reviewable | Suggestions remain evidence-linked and human-controlled |
| M9 — Bounded agentic research | LangGraph handles justified multi-step cases | It measurably improves named cases within budgets |

Milestones are sequential release gates, not fixed-duration sprints. Small refactors and documentation updates happen continuously.

**Bounded sequencing supplement (2026-11-02, owner-approved):** After M2 Step 1 acceptance, a
limited local M3 company/archive slice may proceed while the remaining M2 steps stay pending.
This does not accept the full M2 or M3 exit gate or authorize shared/public operation. The first
work block is company identity/name values and typed creation/summary contracts; each later block
still requires the repository's backend, CI, frontend, and verification order.

## 4. M0.0 — Lean proof of value

M0.0 was locally accepted on 2026-09-13 as a deliberately constrained, local-only walking
skeleton. It validates the product's highest-risk promise before the full production-shaped runtime
is assembled. It is not a releasable V1 environment and does not replace any M0–M9 gate.

The target-to-M0.0 module and workflow mappings are maintained in [07-m0-0-architecture-flows.md](./07-m0-0-architecture-flows.md). The exact repository structure, contracts, implementation order, and verification gates are maintained in [08-m0-0-implementation-plan.md](./08-m0-0-implementation-plan.md).

### Build

1. Freeze the redistributable English PDF fixture, its checksum, the answerable and unanswerable questions, and their exact expected page and passage citations.
2. Scaffold the minimum pnpm/Next.js and uv/FastAPI applications, PostgreSQL development service, automated checks, and documented local commands.
3. Establish Alembic immediately and migrate the minimum canonical evidence spine rather than creating tables from application startup code.
4. Establish the Pydantic/OpenAPI HTTP and validated-stream contracts and derive the frontend TypeScript contract from them.
5. Resolve a fixed local development identity and workspace on the server, and enforce the workspace in every repository, storage, retrieval, and citation operation.
6. Capture the fixture through the production `ObjectStorage` port backed by immutable development-only local storage.
7. Create a canonical `ProcessingRun` and execute it through a separate, bounded, single-job development runner without Celery or Redis.
8. Parse structure and pages, create versioned chunks, and write a versioned PostgreSQL `tsvector` with a GIN index.
9. Run deterministic PostgreSQL lexical retrieval for the known answerable and deliberately unanswerable questions.
10. Generate a typed statement-and-evidence response through an `AnswerGenerator` port, using the deterministic adapter by default and an approved provider adapter only as an opt-in public-fixture smoke test.
11. Apply the real server-side evidence validator before emitting statement or citation events, then open the immutable original at the cited page and passage.
12. Automate the acceptance cases and record assumptions, measured effort, observed failure modes, and the exact adapter replacements required by M0.

### Constraints

- Use the repository-owned frozen synthetic PDF as the only accepted M0.0 processing and research
  fixture. Technically parsing another file does not place it inside the approved proof boundary.
- Bind services to local development access only; no public deployment or private archive data is allowed.
- Do not add Pinecone, Redis, Celery, SeaweedFS, LangSmith, reranking, conversation memory,
  lifecycle workflows, or future-feature modules.
- Treat M0.0 as a subset of the target system: reuse the production module, entity, state, and workflow names whenever their meaning is the same.
- Keep final application-owned contracts, module directions, and migrations; mark only the local storage adapter, local processing runner, and deterministic fixture generator as M0.0 implementations.
- Treat the bounded development runner as process and resource separation, not as secret,
  filesystem, or network isolation; [ADR-0004](./adr/0004-m0-0-parser-isolation-boundary.md)
  governs this exception and its mandatory M0 removal.
- Return accepted upload metadata and processing status from the API; never perform PDF parsing on the API event loop or share SQLAlchemy sessions across requests and runner executions.
- Emit progress before validation if useful, but emit no answer statement or citation until the complete typed result passes server-side validation.
- Use the smallest physical schema that preserves the selected domain semantics; do not create empty modules or tables solely because the conceptual V1 model contains them.
- A shortcut cannot become production behavior merely because the proof succeeds.

### Exit gate

- The answerable fixture produces only validated archive-derived statements and opens the exact expected source location.
- The unanswerable fixture returns explicit insufficient coverage without filling the gap from general model knowledge.
- A tampered evidence identifier, span, inactive version, or cross-workspace lookup is rejected server-side.
- A fresh PostgreSQL database can be migrated to the M0.0 head and the application does not create or alter schema at runtime.
- Formatting, linting, type checking, backend unit and integration tests, frontend contract checks, and the API acceptance path pass through documented commands.
- The proof identifies which contracts can be retained and which temporary implementations M0 must replace.
- No M0.0-only storage or execution shortcut is treated as satisfying an M0 or M1 reliability gate.

## 5. M0 — Engineering foundation

The exact M0 runtime topology, retained contracts, adapter-replacement order, work blocks, and
verification matrix are maintained in
[09-m0-implementation-plan.md](./09-m0-implementation-plan.md).

### Build

- Retain proven M0.0 contracts where they preserve the target architecture and replace all development-only storage and execution shortcuts.
- Extend the M0.0 repository structure for the production worker process, operational adapters, and broader tests without moving the established application modules.
- Add Dockerfiles and Docker Compose for Next.js, FastAPI, Celery, PostgreSQL, Redis, and SeaweedFS.
- Keep object-storage access provider-neutral in application code and apply the local-versus-public
  boundary from [ADR-0007](./adr/0007-local-s3-provider.md).
- Establish and test a least-privilege parser boundary that receives no application or provider
  credentials, sees only bounded parse input and output, and cannot use unnecessary network access.
- Add configuration validation, ignored local secrets, health checks, and structured logging.
- Continue the M0.0 Alembic history and add a repeatable local reset/seed workflow that cannot target broad filesystem paths.
- Extend the M0.0 formatting, linting, type checking, and test commands with pre-commit checks and full container CI.
- Retain the M0.0 object-storage and generation ports and add application-owned interfaces for vector retrieval, embeddings, reranking, and tracing.

### Exit gate

- A new developer can start the complete local stack from documented steps.
- Web, API, worker, database, queue, and object storage health checks pass.
- Parser-isolation tests prove secret non-disclosure, restricted filesystem access, blocked
  unnecessary network access, enforced resource limits, and a safe canonical failure state.
- CI builds the containers and runs the initial automated checks.
- Secrets and generated data are not committed.
- The M0.0 acceptance cases still pass through the production-shaped local service boundaries.

## 6. M1 — Thin vertical slice

The first complete RAG slice hardens the M0.0 product proof and intentionally supports one local
single-user document path before broad feature coverage. M1 retains the server-owned fixed local
identity and loopback-only boundary so implementation can focus on retrieval, generation, and
evidence. It is not an authenticated or publicly deployable release.

The exact M1 decisions, repository delta, backend-to-CI-to-frontend sequence, and verification
matrix are maintained in [10-m1-implementation-plan.md](./10-m1-implementation-plan.md).
The M1 acceptance evidence and its remaining live-provider coverage limits are recorded there.

### Build

1. Retain one fixed server-owned local owner context and publish the host entry point only on
   loopback.
2. Upload one text PDF or submit pasted text.
3. Store the immutable original through the S3-compatible adapter and canonical metadata in
   PostgreSQL; SeaweedFS supplies the local object store.
4. Enqueue and run parsing, structure-block creation, chunking, embedding, and indexing.
5. Display document processing state.
6. Run lexical and dense retrieval for one archive question.
7. Generate a typed answer with statement-level evidence identifiers.
8. Validate the evidence server-side.
9. Stream validated output and open the original at the cited page or passage.
10. Record the request, versions, evidence, latency, usage, and trace ID.

### Exit gate

Use a tiny redistributable fixture set containing at least:

- one English PDF document;
- one English pasted-text document;
- one answerable question;
- one deliberately unanswerable question;
- one citation with a known page and passage.

The answerable case must cite the correct original location. The unanswerable case must not be completed from general model knowledge.

After M1 acceptance, the local research form may also submit an archive-wide question without a
new upload. An empty document-ID filter means all eligible current documents in the server-derived
workspace; a newly processed document can still be selected as an explicit one-document filter.
This small usability addition does not include document browsing, bulk import, version-management
controls, or the M2 lifecycle guarantees.

**Owner-approved local usability follow-up (2026-10-11):** Pull forward a small read-only subset
of M3: list saved current documents, open their originals, and select one or more eligible sources
for research. Implement backend behavior first, then contract/CI checks, then the frontend. Keep
the fixed local identity, workspace isolation, original-integrity checks, and existing retrieval
eligibility rules. Do not add deletion, version-management controls, company discovery, new
providers, or public access. The backend implements bounded current-document metadata reads with
stable cursor pagination and `GET /api/v1/documents`, composing the latest scoped processing status
and an authorized original link for each current version. Contract/CI checks cover that read-only
surface. The website now implements the paginated list, independent PDF/text original views, and
explicit multi-document selection; focused scope never silently expands to all documents.
Frontend format, lint, type, contract, and deterministic tests pass. At M1.5 closeout on
2026-10-14, the owner confirmed the merged green CI and working local website; the existing
build/runtime evidence and successful hosted journey are recorded in the M1.5 plan. This local
catalog is inherited by M2/M3 rather than implemented again. It does not complete M3.

**Owner-approved permanent-deletion follow-up (2026-10-12):** Separately extend the local catalog
with explicit multi-document deletion, without restoration, including complete stored answers that
used a selected source. [ADR-0019](./adr/0019-permanent-local-document-deletion.md) freezes the
retention matrix, exact scoped cleanup, cost preservation, and activation gates. The schema, backend
admission/purge services, store adapters, database write guards, and bounded worker dispatch are
implemented. Confirmed HTTP admission and scoped receipt reads are available; the contract is in
`docs/11-m1-contracts.md` Section 3.4. The isolated queue gate verifies PostgreSQL/SeaweedFS cleanup.
The website implements confirmed multi-document deletion above the catalog, bounded receipt
tracking, uncertain-outcome handling, and explicit same-batch retry. Tracking lasts for the current
page; reload does not stop cleanup but does not rediscover older batches. The owner confirms
working website compatibility at M1.5 closeout; that is not a separate live Pinecone purge
verification. Live Pinecone deletion verification remains pending. M2 still owns durable outbox
delivery and periodic reconciliation.
The owner-requested waiting-source extension permits deletion of unclaimed queued sources and
selection of completed Text extracted sources; started parsing/indexing remains protected,
including expired leases. It does not add worker cancellation or orphaned-run recovery.
This approval overrides the earlier read-only follow-up's exclusion of deletion only for this
bounded local feature; broader M2/M3 work and public deployment remain out of scope.

## 6A. M1.5 — RAG quality proof

The repository owner prioritized a measurable local RAG demonstration before broadening the
document lifecycle. The implementation sequence, boundaries, and gates are in
[13-m1-5-rag-quality-plan.md](./13-m1-5-rag-quality-plan.md). First freeze a small reviewed
evaluation corpus and the current M1 baseline; then compare RRF, model-selectable citable source
units, and bounded reranking without weakening canonical source validation. Record quality,
latency, cost, safe failures, and limitations. The fixed local identity and public/synthetic-only
provider boundary remain in force.

M1.5 does not satisfy M2's delivery/version/deletion gate, M3's archive/discovery gate, or the full
M4 routing/conversation/temporal gate. A failed experiment may be documented and declined rather
than becoming the default merely because it was implemented.

**Owner-approved local default (2026-10-12):** Use the existing M1.5 RRF/source-ID/document-attribution
path by default in live Compose and host API startup with complete provider configuration, to avoid
accidentally returning to model-copied quotes. Retain explicit M1 comparison selection and unchanged
credential-free acceptance profiles. This local usability decision does not adopt reranking,
change models or budgets, establish a new quality result, or complete the M1.5 acceptance gate.

**Local acceptance and M2 handoff (2026-10-14):** The owner confirmed M1.5 is merged, required CI
is green, and the website works, and approved the closeout. The
[M1.5 acceptance record](./13-m1-5-rag-quality-plan.md#local-acceptance-and-m2-handoff-2026-10-14)
links the successful project CI result on `main` and preserves the owner-reported local evidence.
Accept the bounded local portfolio proof with RRF/source IDs and normal document-attribution
support as the runtime default; reranking remains opt-in. Keep the historical twelve-case
observation, strict 10/12 citation target score, and all independent-review/model-quality limits
unchanged. M2 contract review is next; no new paid run, public application deployment, or broader
M2/M3/M4 acceptance follows from this closeout.

## 7. M2 — Reliable ingestion and lifecycle

The backend-to-CI-to-frontend step sequence, repository delta, accepted contracts, and failure
gates are in [12-m2-implementation-plan.md](./12-m2-implementation-plan.md). Contract acceptance
does not itself implement or activate runtime changes.

**Step 1 acceptance (2026-11-02):** The owner confirmed green merge checks and requested closeout
after the runtime-installer fix reached `main` at `d259fb4`. The recorded local recovery and
compatibility checks, together with owner-reported hosted CI including the complete M1 browser
journey, close the durable processing-delivery step for local operation. The detailed evidence and
limitations are in the [Step 1 closeout](./12-m2-implementation-plan.md#step-1-closeout-2026-11-02).
No new manual browser run or independent GitHub status retrieval is claimed. The dated notes below
retain the state of their original work blocks. Step 2 and the remaining M2 lifecycle gate are
not accepted or started by this closeout.

**Step 0 review (2026-10-14):** The owner approved candidate-version activation, replay versus
intentional duplicates, per-item batch results, answer-bound historical citations, and a separate
repair scheduler, followed by the initial limits and content-free replay protection after purge.
[15-m2-contracts.md](./15-m2-contracts.md), accepted ADR-0010/ADR-0020/ADR-0021, and `fixtures/m2/`
freeze technical contracts, limits, migration ownership, and expected failure cases. Step 0's
documentation gate is accepted; no M2 runtime implementation or lifecycle exit-gate completion is
claimed. The first implementation block is Step 1's scoped outbox persistence and capture transaction.

**Step 1 storage block (2026-10-14):** Durable processing intent now commits with PDF/text capture;
workspace-scoped constraints, migration `0013_processing_outbox`, unknown-commit original protection,
and content-free purge detachment are implemented and locally verified. The existing direct
publication path remains active. Automatic outbox dispatch and repair, the scheduler, and the full
Redis-outage exit gate are not complete. Verification and the next bounded work block are recorded
in the [M2 implementation plan](./12-m2-implementation-plan.md).

**Step 1 claim/receipt block (2026-10-19):** Domain transitions and short PostgreSQL transactions
now support scoped single-row claiming, bounded publication attempts, expired-claim recovery, and
fenced receipts without touching processing attempts. These primitives are not yet wired into
the runtime. The bounded broker adapter/drain, periodic repair, scheduler, and full recovery gate
remain pending; see the M2 plan for implementation and verification details.

**Step 1 bounded drain block (2026-10-19):** Added scoped readiness-before-claim orchestration and
a deadline-enforced Celery adapter with safe error categories. The isolated queue verifier explicitly
uses canonical outbox intent before its real worker-loss/recovery and purge checks. Normal application
dispatch remains unchanged; automatic repair generations, scheduler, and complete Redis-loss/M1
runtime gates are not accepted by this block. Details and local evidence are in the M2 plan.

### Build

- Multiple PDF upload and pasted-text versioning.
- File and resource limits, safe parser failures, and visible retry controls.
- Exact duplicate detection with preserved provenance.
- Idempotent processing stages with bounded retry policies.
- Versioned parser, structure, chunk, embedding, and index outputs.
- Transactional outbox, deterministic vector IDs, index receipts, and reconciliation.
- Reprocessing with atomic activation of new derived versions.
- Permanent canonical exclusion and retryable exact scoped purge under ADR-0019; no application restoration.
- Tests for duplicate messages, provider timeouts, partial indexing, stale vectors, and interrupted deletion.

### Exit gate

Replaying any job or outbox event produces the same final state. Deleted or inactive content cannot become evidence even when stale vectors still exist.

## 8. M3 — Archive and discovery

**Company foundation block (2026-11-02):** Implemented workspace-owned company identity, bounded
Unicode display-name normalization and casefolded comparison keys, and name-only creation/safe
summary contracts. Focused unit tests join the existing backend/architecture CI discovery; no new
workflow or paid test is needed. This block provides no persistence, uniqueness constraint, HTTP
route, document assignment, or frontend feature. Those are separate follow-up blocks, not implied
by the existence of the company values. The current catalog and research behavior are unchanged.

Local verification: 51 focused company/architecture checks, the complete backend gate with 2,676
unit tests and typing across 384 source files, and unchanged OpenAPI checks passed. Frontend
formatting/lint/types/contracts and 95 tests passed with pinned pnpm; the test script's nested
host pnpm initially selected an older version, so its contract and Node-test components were run
directly through the pinned tool. No Docker, browser, live provider, or hosted CI run is claimed.

**Company persistence block (2026-11-02):** Migration `0015_company_identity` adds an empty,
workspace-owned company store without assigning or rewriting existing documents. The repository
checks trusted workspace/creator ownership, scopes every read, and leaves transactions to callers.
PostgreSQL enforces normalized-name uniqueness per workspace, including concurrent creation;
names in different workspaces remain independent. A guarded downgrade refuses to discard companies.
The required runtime schema revision and model registry include this migration. Existing CI backend
and PostgreSQL gates discover the added tests without a new workflow or paid provider access.

Local verification passed: 59 focused unit/architecture checks; full backend formatting, linting,
typing across 389 files and 2,681 unit tests; 371 PostgreSQL integration tests and migration/schema
checks; all five backend image targets, repeatable migration, and API health/readiness; unchanged
OpenAPI; frontend formatting/lint/types/contracts and 95 tests. Seven SeaweedFS integration cases
were intentionally skipped by the PostgreSQL-only verifier. Frontend contract and Node-test
components again used pinned pnpm directly. No browser, live-provider, or hosted CI run is claimed.
Company application services, HTTP routes, document assignment, and UI remain separate blocks;
this does not complete the M3 step or its exit gate.

**Company application block (2026-11-02):** `CompanyService` creates server-owned identities and
returns a safe summary only after its transaction commits. Scoped lookup uses a separate read
session and treats unknown/foreign identities alike. The infrastructure unit of work translates
only the exact company-name constraint to a safe conflict; unrelated integrity failures remain
distinct. Uncertain commit outcomes never return success or trigger automatic retries. No HTTP
route, company listing, document assignment, composition-root wiring, or UI is added in this block.

Local verification passed: 15 focused service/transaction/architecture tests; complete backend
formatting, linting, typing across 394 files and 2,693 unit tests; 376 PostgreSQL integration tests,
including five new service cases and migration/schema checks; unchanged OpenAPI; frontend
formatting/lint/types/contracts and 95 tests. The PostgreSQL-only verifier skipped seven separate
SeaweedFS cases. Frontend test components used pinned pnpm directly as above. Existing CI gates
discover these tests automatically; hosted CI, backend images, browsers, and live providers were
not rerun for this service-only block. The full M3 step remains incomplete.

**Company listing block (2026-11-05):** The company service now lists bounded, workspace-scoped
summaries with a literal normalized name substring, default 20/max 100 entries, and stable
comparison-key/UUID ordering. PostgreSQL applies scope and escaped filtering before limiting.
Typed internal continuation positions bind workspace, normalized query, page size, and ordering;
they carry no names or search text. The anchor is resolved in canonical scope and must match the
filter. Mismatched, unknown, and foreign positions fail safely. Pagination is not a snapshot.
Transport encoding, HTTP routes, composition-root wiring, document assignment, and UI remain
later blocks. There is no schema, dependency, provider, or existing research/capture API change.

Local verification passed: 38 focused listing/service/architecture tests; complete backend
formatting, linting, typing across 396 files and 2,722 unit tests; 389 PostgreSQL integration tests
(including 13 new listing cases), migration cycles and schema checks; unchanged OpenAPI; frontend
formatting/lint/types/contracts and 95 tests. Seven separate SeaweedFS cases were skipped by the
PostgreSQL-only verifier. Frontend test components used pinned pnpm directly as above. Existing
CI gates discover the new tests automatically; hosted CI, backend images, browser tests, and live
providers were not rerun for this block. The full M3 step remains incomplete.

**Company HTTP block (2026-11-05):** The local API now exposes `POST /api/v1/companies` for
committed creation and `GET /api/v1/companies` for filtered pages through the production company
service. Trusted scope, canonical cursor validation, safe errors, and private/no-store responses
are enforced. The 64 KiB creation limit covers declared and streamed bodies; transport overflow
keeps its `413` status even when the framework would otherwise return a parsing error. The
OpenAPI snapshot and TypeScript types include only the additive company contracts. Document
assignment and UI remain later blocks; no migration, dependency, or provider change is needed.

Local verification passed: 65 focused HTTP/transport/OpenAPI/architecture tests, full backend
formatting/linting/typing across 400 files and 2,764 unit tests, 391 PostgreSQL integration tests
including two production-wired company API cases, migration/schema checks, exact OpenAPI export
comparison, frontend contract regeneration/verification, formatting/lint/types, and 95 frontend
tests. Seven separate SeaweedFS cases were skipped by the PostgreSQL-only verifier. Existing CI
commands discover the added tests automatically. Hosted CI, images, browsers, and live providers
were not rerun for this block. The full M3 step remains incomplete.

**Company assignment storage block:** Migration `0016_document_companies` adds workspace-scoped
manual links with review provenance. Writes use the active-document lock to serialize with deletion
admission. Permanent purge removes the affected links in the same transaction. Rollback refuses
to discard stored links. The assignment service and API follow this storage block.

**Company assignment service block:** The service reads and replaces the complete scoped company
set. The document lock serializes edits, version changes, and deletion. Revision storage in
`0017_company_link_revision` preserves stale-edit detection after the last link is cleared. The
assignment HTTP interface follows this service block.

**Company assignment HTTP block:** The local API exposes `GET` and `PUT` on
`/api/v1/documents/{document_id}/companies`. The routes use trusted workspace scope, private
responses, a bounded write body, and the revision-checked service. OpenAPI and TypeScript describe
the two operations. The browser editing controls follow this block.

**Company assignment UI block.** Document rows expose an editor for creating, finding, selecting,
and saving companies. The editor retains selections across search pages and requires a reload
after a conflicting save. The M1 browser suite discovers the assignment journey automatically.

**Company ticker block.** Migration `0018_company_ticker` adds an optional display symbol. Users
can set or clear it in the company editor and find companies by either name or ticker. Exchange
listings remain a separate model.

**Company filter block.** Choose one company by name or ticker to scope the document catalog and
new research requests. PostgreSQL applies reviewed assignments before catalog pagination and
lexical ranking, during dense candidate qualification, and when validating citations. An explicit
document selection intersects with the company filter. Dense retrieval still requests a bounded
workspace candidate set from Pinecone, so a company-specific passage can fall outside that set.

**Publication date filter block.** Optional inclusive UTC date bounds apply to the canonical
publication timestamp of current document versions. They combine with the company and explicit
document filters across catalog pagination, lexical retrieval, dense candidate qualification,
and citation validation. Unknown publication dates are excluded only when a date bound is set.

**Catalog format and status filters.** The document list can filter by original PDF or pasted
text and by the latest processing run of the current version, including versions without a run.
These list filters combine with company, publication, and source-attribution filters before
pagination. The displayed status comes from the same read as the filter. Research scope uses
company, publication, source attribution, and any explicit document selection.

**Lexical archive search block.** The archive can return ranked passages directly for keywords
and quoted phrases. Company, publication, and source-attribution filters apply. Results link to the original and
open PDFs at the matched physical page. Discovery uses PostgreSQL without creating research
requests or calling model providers.
The Keyword and Hybrid modes share the RAG keyword strategies. Weighted OR is the default,
with Simple OR and Websearch available per search.

**Archive discovery result groups.** Search displays exact display-ticker matches, title
matches, and text passages separately. Company results can set the existing company filter.
Title results open the current original. Passage results retain their physical PDF page links.

**Archive discovery acceptance.** The isolated M1 browser journey reuses the indexed synthetic
PDF to check exact ticker lookup, a partial ticker with no matches, title and keyword results,
quoted phrases, company filtering, and navigation to the matching physical PDF page.

**Semantic archive search.** The archive workspace offers an explicit semantic mode alongside
the default keyword mode. It uses the existing embedding and dense retrieval configuration,
reserves embedding cost against the shared workspace budget, and shows eligible original
passages directly. Budget exhaustion and provider unavailability are visible in the UI.

**Hybrid archive search.** An explicit hybrid mode combines lexical and canonically qualified
dense candidates through the existing equal-weight RRF implementation with `k=60`. It returns
up to 20 deduplicated passages and preserves exact company and title result groups. Both lanes
share the user-selected filters. The mode uses one query embedding and the shared workspace
budget. The website submits it only after the user starts a search. Integration and browser
tests run with synthetic provider responses through the existing CI gates.

**Archive search comparison.** The isolated runtime sends the same keyword and paraphrase to
Websearch and semantic search under identical publication bounds. It checks the rank of the
same canonical fixture passage and reports elapsed request time. The deterministic embedding aliases prove
the end-to-end search contract. Live retrieval quality and provider latency require a
separate measurement with real provider responses.

**Source attribution.** PDF and pasted-text imports accept an optional author or organization and
username. The API and database field is `username`; migration `0023_source_username` renames the
columns and preserves stored values. The archive allows the owner to correct or clear both fields
on the current version of an existing document. The catalog and resolved citations display the
version's effective attribution. A username alone supplies the visible byline. The optional scope
filter matches literal substrings in the current author or username without regard to case. The
website lists distinct active authors and usernames in bounded pages. Search by a substring or
start with `@` to find usernames, then select an exact author or username. The filter combines
with the other applicable filters in the catalog, in keyword and semantic archive search, and in
lexical and dense research retrieval.
Ticker results with this filter require an assigned current document that matches the scope.
Research stores the filter with the retrieval run and reapplies it when validating evidence.
Claim support continues to come from the original source text.

**Document category.** Owners choose one of ten categories for PDF and text imports, which start as
`Other`, and can edit the category of an active document in its details. SEC imports are
[sorted by fixed rules](development.md#document-categories). The catalog filter combines with source
format and processing status before pagination.
Category edits update the logical document and retain its original, current version, and index.

### Build

- Document list, detail, version, processing-status, and original-document views.
- Basic companies, aliases, exchange-specific tickers, and watchlist.
- Manual and reviewable suggested document–company assignments.
- Filters for company, ticker, document type, publication date, import date, and state.
- Exact identifier and phrase lookup using PostgreSQL.
- Lexical passage search and Pinecone dense search.
- Search-result explanations showing route, filters, document, page, and passage.
- Expand the M1.5 evaluation core with public or sanitized representative document forms,
  discovery cases, reviewed expected evidence, and failure categories.
- The local source-ID research path combines RRF with direct page ranking, bounded text
  neighbors, and a local weighted follow-up for explicit dated metrics. Text neighbors are
  considered for every question within two positions of the first four text anchors. The
  selector can add one informative neighbor and a qualifying intervening paragraph, with at
  most two additions and eight total chunks. Selection versions and historical compatibility
  are recorded in the research module guide. Observation dates
  stay fixed in search refinements and date-specific answer prompts.
- For a comparison of two unambiguous reporting quarters, the local research path can add
  scoped evidence per period. The report period is separate from the publication date.
  [Source-ID context expansion](../backend/src/investment_research/modules/research/README.md#live-source-id-context-expansion)
- Without an explicit company filter, an unambiguous company name or ticker in the question
  can promote already retrieved passages from reviewed company documents by up to two
  RRF positions. All eligible documents can still contribute evidence. An explicit company
  filter takes precedence.
- The local provider-backed research UI offers experimental Luna reranking as an explicit search
  mode. Listwise reranking sends at most 24 canonical passages to the configured OpenAI provider for ID-only
  selection before answer generation, including passages selected by the standard search.
  One call is accounted against the existing monthly budget and a configurable workspace cap
  of 5,000 attempts per UTC month (`retrieval.luna_monthly_request_limit` in `config/rag.toml`).
  The experimental pointwise option scores the full pool in up to four calls against the
  same limits. Search settings offer an inclusive minimum score of 3, 2, 1 (default)
  or 0 (unfiltered). Only qualifying passages compete for the existing context budgets.
  A successful ranking can leave the context empty.
  An unavailable, invalid, or over-budget ranking leaves the standard selection in use.
- If the selected hybrid context exceeds a source-unit budget, answer preparation removes
  the lowest-ranked passage and rechecks the remaining canonical sources locally before
  any answer call. The displayed context is the one sent for generation. A single passage
  that still exceeds the limit stops generation.

### Exit gate

The fixture corpus can be found through exact ticker lookup, lexical wording, semantic paraphrase, metadata filtering, and document navigation without using chat. Before the remaining M4 work begins, the expanded evaluation core and its critical metrics and thresholds are frozen so later retrieval and answer comparisons use the same versioned cases.

## 9. M4 — Production-shaped direct RAG

### Build

- Typed query context with workspace, company, document, and temporal filters.
- Routing between structured lookup, hybrid research, and their explicit combination.
- PostgreSQL lexical candidates plus Pinecone dense candidates.
- Retain or refine measured unweighted RRF and bounded multilingual cross-encoder reranking from
  M1.5; do not assume an experiment was adopted if it failed its quality/latency/cost comparison.
- Context assembly with deterministic eligibility and token budgets.
- Conversation follow-ups with explicit retained context. Build on the
  [P2.5 local desktop acceptance](16-product-roadmap.md#p25-local-desktop-acceptance)
  and verify the full M4 exit criteria independently.
- Statement-level answer generation and server-side evidence validation.
- Complete, partial, insufficient, and conflicting coverage behavior.
- Public-knowledge-time and personal-archive-time modes.
- Build on the implemented local OpenTelemetry traces, optional LangSmith export, and batched
  per-statement evidence checks. Include them in the broader direct-RAG verification gate.
- Per-operation latency, token, and estimated-cost recording.
- Extend the M1.5 and M3 measurements to separate retrieval recall, reranking, answer support,
  citation correctness, refusal of unanswerable questions, temporal behavior, latency, and cost.

### Exit gate

Approved fixture cases demonstrate:

- valid citations for every archive-derived statement;
- rejection of fabricated, stale, deleted, cross-workspace, or time-ineligible evidence;
- explicit insufficient coverage;
- visible conflicting evidence;
- correct follow-up context without treating conversation history as evidence;
- different results for public and personal archive time where expected.

The expanded representative evaluation baseline is recorded against one versioned dataset and configuration manifest, and every agreed critical threshold passes. This baseline is a release gate and a regression signal, not a claim of statistical completeness.

## 10. M5 — Local release hardening

### Build and exercise

- Select and document the OIDC provider, client library, server-side session boundary, and local
  test issuer before adding authentication dependencies.
- Add canonical users and workspace memberships, authenticate the private owner, provision the
  isolated read-only demo capability, and replace the fixed local identity outside tests.
- Cross-workspace tests at API, repository, object, queue, vector, citation, and trace boundaries.
- Malicious-file, prompt-injection, invalid-schema, and fabricated-citation fixtures.
- Dependency, secret, and container scanning.
- Backup and restore of PostgreSQL and original objects.
- Full vector-index rebuild from canonical active chunks.
- Reconciliation, stuck-job, provider-outage, and rate-limit exercises.
- Permanent-deletion and backup-expiry boundary tests.
- Useful local dashboards or reports for imports, research requests, errors, and cost.
- Short operational runbooks from `04-security-and-operations.md`.

### Exit gate

Every local release gate in `04-security-and-operations.md` passes. The complete authenticated
product journey can be demonstrated from a clean environment without manual database repair, and
the fixed local identity remains available only to explicit deterministic tests.

## 11. M6 — Public portfolio demo

Do not begin this milestone until the local product is stable.

### Decide

- Select a simple container-capable host based on cost, EU-region availability, managed data services, operational effort, and portfolio value.
- Choose whether a simpler platform or AWS provides the better learning-to-complexity trade-off at that time.
- Record the decision and alternatives in an ADR.

### Build

- Provision isolated application, worker, PostgreSQL, object-storage, queue, vector, and provider environments.
- Deploy the accepted managed-identity integration plus HTTPS, secret storage, backups, monitoring,
  alerts, and spending limits.
- Load only the sanitized demo corpus.
- Enforce read-only demo behavior and rate limits.
- Automate deployment, migrations, smoke tests, and rollback.
- Publish a concise architecture explanation, evaluation summary, and limitations.

### Exit gate

All public-demo release gates in `04-security-and-operations.md` pass, including restore, rollback, and the versioned pre-demo quality evaluation. No private archive content or credential is present in the demo environment.

## 12. M7 — Expanded evaluation with a representative corpus

M7 expands the pre-demo M3–M4 evaluation core with broader representative documents, questions, failure modes, and repeated comparisons. Deterministic fixtures remain separate correctness tests; the initial representative baseline already gates M4 and M6.

### Build

- Expand the versioned evaluation datasets with additional questions, scopes, expected evidence, acceptable answer properties, and failure categories.
- Separate retrieval, reranking, answer, citation, routing, temporal, latency, and cost measurements.
- Revalidate the direct-RAG baseline before adopting a major retrieval-method change.
- Use LangSmith experiments and application-owned result records; use RAGAS metrics selectively where they match the evaluation question.
- Compare changes on the same dataset and configuration manifest.
- Promote reliable failure cases from production traces into the regression set after privacy review.

### Expanded comparisons

- lexical-only versus dense-only versus hybrid retrieval;
- RRF with and without multilingual reranking;
- chunking and embedding versions;
- PostgreSQL lexical ranking versus true BM25 only if the corpus exposes a gap;
- context size, model, prompt, latency, and cost trade-offs.

### Exit gate

The chosen baseline has documented quality, latency, and cost. High-risk retrieval or generation changes cannot be released when they regress agreed critical metrics beyond the accepted tolerance.

## 13. M8 — Structured research knowledge

Add one evidence-backed capability at a time:

1. actors, aliases, roles, and source attribution;
2. claim occurrences and classification;
3. metrics and forecasts;
4. reviewed support, contradiction, update, and supersession relations;
5. topics and company–topic relations;
6. versioned company-profile facts;
7. watchlist impact suggestions;
8. personalized ranking and coverage findings.

Each increment requires typed extraction, provenance, confidence, review state, correction behavior, and evaluation examples. Model output remains a suggestion until explicitly accepted where acceptance is required.

## 14. M9 — Bounded agentic research

Introduce LangGraph only when:

- direct RAG is stable and measured;
- at least one named multi-step user case cannot be handled well by the direct route;
- the required tools already exist as independently tested application services;
- expected quality benefit justifies added latency, cost, and risk.

Start with one graph that plans a bounded set of archive searches, checks evidence gaps, and either synthesizes a validated answer or stops with a partial result.

Require tool allowlists, workspace enforcement, step/time/token/cost budgets, checkpoints, termination tests, traces, and agent-specific evaluation. The graph uses the existing retrieval and evidence services; it does not create a parallel RAG implementation.

## 15. Immediate next actions

> **2026-12-15:** The order of product work is now defined in the
> [product roadmap](./16-product-roadmap.md). The subsections below remain the record of the
> stability closeout and the completed research UX blocks (usage and cost summary, confirmable
> spelling suggestions). The compatibility boundaries below still apply.

### Stability closeout (2026-12-13)

[PR #94](https://github.com/rnkraus/investment-research/pull/94) merged after all seven jobs passed
on `7213273` in both push and pull-request CI. The
[pull-request run](https://github.com/rnkraus/investment-research/actions/runs/49051271908) covers
backend and frontend checks, schema migration and PostgreSQL integration, images, SeaweedFS,
queue recovery, and both isolated runtime journeys, including Chromium. This closes the CI check
for the stability work. Use the existing checks for future focused fixes. Prefer feature delivery
and its verification over another broad refactoring phase.

The queue gate exercises real worker completion after an abandoned synthetic purge. Unit tests
cover activation of periodic and manual repair in both processing profiles. A pending purge driven
end to end by each normal entry point and live Pinecone deletion are separate outstanding Step 6
checks. Keep them under the [M2 deletion gate](./12-m2-implementation-plan.md#step-6--permanent-local-deletion-and-bounded-purge).
Review dependency and container advisories separately. The M3 exit gate still needs a reviewed
fixture matrix for company assignment, combined filters, exact ticker and title lookup, lexical
passages, semantic paraphrases, and original navigation.

### Bounded research UX work

After the stability closeout, plan two local research work blocks in this order. Review each
block's verification before approving the next one. Then resume
[M2 Step 2](./12-m2-implementation-plan.md#step-2--processing-stages-attempts-and-safe-retry-controls).
The M2, M3, and M4 release gates continue to apply.

**Block 1 — Token usage and estimated cost.** Reuse the provider-operation ledger and sum
workspace-scoped attempts for one research request, including retries. Use the recorded integer
micro-USD amounts to preserve the pricing applied at execution. Keep provider-reported token
counts separate from other units. Distinguish usage-based estimates from failed calls accounted
at their reservation and operations without known usage. Extend the typed research result with
an optional summary.
Run backend and contract checks before wiring the frontend. Show a compact secondary line above
the answer with the actual generation model, recorded input and output tokens, and estimated USD
cost. Add a per-operation breakdown only when it clarifies mixed models or partial data.

**Acceptance:** Mixed models, retries, unknown usage, and recorded zero usage have distinct and
correct totals. Another workspace or request cannot contribute data. The browser only displays
the summary attached to the current result. Partial accounting and unmetered operations are
labeled, and absent data has no fabricated total. Verify the backend aggregation, generated
contract, and visible result with deterministic tests.

**Block 2 — Confirmable spelling suggestions.** Start with a deterministic local comparison
of common errors, valid words used in the wrong context, and correct financial questions. Use
reviewed vocabulary and scope-aware signals only when they produce a clear candidate. Compare
quality, latency, cost, and privacy before proposing any provider-backed extension. Define a
typed, validated suggestion contract and cover it in backend and CI tests before adding the UI.
Highlight changed words and offer **Accept correction** and **Use original**. Submit the chosen
question through the existing pipeline.

**Acceptance:** A clear typo yields one reviewable proposal. Correct or ambiguous queries and
unavailable checking can proceed with the original question. Preserve company names and tickers,
financial acronyms, numbers, currencies, percentages, reporting periods, comparisons, negations,
and restrictions. Editing the input invalidates a stale suggestion. Either decision sends exactly
one research request. The local path uses no provider budget. A later paid variant would require
separate approval and a defined ledger and cost-summary treatment, including discarded proposals.

### Compatibility and milestone boundaries

1. Preserve M2 Step 1's implemented bounded recovery, exhaustion closure, worker task, manual command,
   and separate scheduler implementation under `15-m2-contracts.md` and ADR-0010. Details and local
   acceptance are recorded in the M2 plan. Do not reset execution/provider attempts or revive
   excluded sources.
2. The broker-only scheduler is now part of normal API/Compose startup. Preserve bounded capture
   dispatch and the isolated automatic HTTP PDF/text outage/recovery gate in future compatibility
   and hosted CI checks. Step 1 is accepted for local operation as recorded on 2026-11-02.
   A running scheduler or publication receipt alone never proves document processing completed.
3. Preserve the existing catalog, multi-document selection, permanent deletion, and frontend capture
   contract. Continue backend → CI → frontend compatibility in the documented work blocks;
   later version/history/purge extensions belong to their owning M2 steps and accepted ADRs.
4. Keep the accepted local RAG profile, evaluation history, fixed local owner, and loopback-only
   boundary. Provider checks remain separately approved, bounded, and public/synthetic only;
   publishing source code does not authorize a public application deployment.
5. Record verification for the implemented M3 company assignments, metadata filters, and keyword
   and semantic discovery against the M3 exit gate. Keep the remaining M2 lifecycle work under
   its existing steps and accepted ADRs.
