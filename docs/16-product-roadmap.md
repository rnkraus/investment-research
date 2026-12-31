# Investment Research Archive — Product Roadmap

**Status:** Active v1.0 — adopted by the owner on 2026-12-15
**Scope:** Order, dependencies, priorities, and acceptance criteria for product work after the
December 2026 retrieval experiments
**Related:** [Delivery plan](./05-delivery-plan.md), [system design](./02-system-design.md),
[security and operations](./04-security-and-operations.md),
[retrieval experiment log](../eval/retrieval-experiments-2026-12.md)

## 1. Purpose and authority

This document is the binding order of product work. It replaces the ordering in
[Immediate next actions](./05-delivery-plan.md#15-immediate-next-actions) and the untracked
working plan formerly kept under `outputs/plans/`.

The milestone gates in the delivery plan (M2–M9), the security requirements, accepted ADRs, and
the invariants in `AGENTS.md` remain release gates. This roadmap decides **what comes next**; it
does not waive a gate. Where a package needs a scope or architecture decision first, section 7
names it.

Personal priorities, agent briefs, and unscheduled ideas belong in the Git-ignored `local-docs/`
folder, not here.

## 2. Verified starting point (2026-12-15)

| Area | State |
| --- | --- |
| Branches | `feature/adaptive-retrieval` is merged into `main`. Retrieval, Pointwise, quota, UI, challenge matrix, and expansion benchmarks are committed. |
| Retrieval default | PostgreSQL Weighted OR plus Pinecone with RRF; 20 candidates per lane; 8 final chunks and 24,000 characters ([`config/rag.toml`](../config/rag.toml)). |
| Optional retrieval | Query decomposition (Off/Auto/Always), Luna Listwise and Luna Pointwise with a monthly workspace quota and visible fallback. |
| Query expansion | Benchmark scripts only (`backend/scripts/expansion_*.py`); not part of the product. |
| Answer path | Citable-unit answer prompt v26 with GPT-6.2 Sol; batched statement-support checking. |
| Research UX | Provider usage and estimated cost per result; local, confirmable spelling suggestions. |
| Lifecycle | M2 Steps 0–1 accepted locally; Steps 2–6 pending. M3 discovery implemented; M3 exit-gate fixture matrix pending. |
| Identity | Fixed local identity, loopback-only. No authentication. |

### Retrieval experiments are closed

No further BM25, expansion, decomposition, or neighbor experiments are scheduled. The open items
in the [experiment log](../eval/retrieval-experiments-2026-12.md#next-validation-and-local-evidence-trail)
are resolved as follows:

- Query expansion stays a benchmark capability. Integration is deferred until a product failure
  justifies it.
- The experiment left the default unchanged. [P2.5](#p25-local-desktop-acceptance)
  later changed the local browser preference.
- Answer accuracy and abstention are measured in package P4.2, not in another retrieval study.
- BM25 is dropped from the roadmap.

**Reopened in part on 2026-12-30.** The owner made retrieval for normal text questions the first
priority, because the end-to-end comparison lost 19% of the needed pages. The work covers the
[search of named companies](adr/0031-search-companies-named-in-the-question.md) and the input of
the [reranker](adr/0030-finding-and-citing-pdf-tables.md#step-4-labels-for-the-reranking). BM25, decomposition and neighbor experiments stay closed.

### Frozen Gold v1

Gold v1 (`eval/local/retrieval-gold-v1.json`, 50 cases) is frozen as the retrieval regression
reference. The file stays local because it contains archive passages. Changes create a new Gold
version, never an edited v1.

## 3. Decisions

| ID | Decision | Reason |
| --- | --- | --- |
| D1 | Refactor only code that the next features touch. No general refactoring phase. | Concrete need (shared context builder, focus documents, routing) and bounded risk. |
| D2 | Answer, prompt export, and sources-only share one context builder. | One source of truth for retrieval, reranking, eligibility, and budgets. |
| D3 | SEC EDGAR is the public demo corpus and comes before company profiles. | Public, authoritative, redistributable data; unblocks demo and evaluation. |
| D4 | The local demo and video follow SEC import directly. A hosted demo follows the M5 subset in P4.1. | Visible progress without waiting for the largest packages. |
| D5 | Company profiles start as a time-boxed narrow slice with its own evaluation. | Highest value and highest cost and uncertainty in the plan. |
| D6 | The web app calls native Python services. MCP servers are adapters over the same services for external clients. | Business logic once; no MCP hop inside the app. |
| D7 | The app gets an MCP client only for third-party servers (Phase 6). | No internal benefit before external servers are needed. |
| D8 | LangGraph is piloted against standard RAG **and** a fixed pipeline, with maintainability criteria fixed in advance. | Separates orchestration benefit from the benefit of extra searches. |
| D9 | Market data is a separate source type, never document evidence. | Prices and estimates are not original-document spans. |
| D10 | Infrastructure stays as is. Simpler startup comes from one demo command, not a second backend. | A second execution path would double testing and maintenance. |

## 4. Phases and packages

Priority: **A** = next, blocks later work; **B** = high; **C** = later.

| ID | Package | Prio | Depends on |
| --- | --- | :---: | --- |
| **Phase 1 — Technical foundation** | | | |
| P1.1 | Roadmap consolidation (this document) | A | — |
| P1.2 | Targeted refactoring of research code | A | P1.1 |
| P1.3 | Shared research context builder | A | P1.2 |
| **Phase 2 — Research workflow** | | | |
| P2.1 | Prompt export (exact API and chat-ready) | A | P1.3 |
| P2.2 | Sources only | A | P1.3 |
| P2.3 | Transcript API evaluation (deferred to external data integration) | A | — |
| P2.4 | Focus documents plus archive | B | P1.3 |
| P2.5 | Chat layout, follow-up questions and conversation context ([desktop delivered](#p25-local-desktop-acceptance)) | B | P1.3 |
| **Phase 3 — SEC data, demo, and company knowledge** | | | |
| P3.1 | SEC EDGAR client and filing import ([local text acceptance passed](17-sec-edgar-implementation-plan.md#step-10--stabilization)) | A | P1.3 |
| P3.1A | Shared document chunking and processing versions | A | P3.1 |
| P3.1B | PDF and SEC images, OCR and chart evidence | A | P3.1A |
| P3.1C | Table extraction and cell citations | A | P3.1B |
| P3.2 | Public sample corpus from SEC | A | P3.1C |
| P3.3 | Single demo command and demo video v1 | A | P2.1, P2.2, P3.2 |
| P3.4 | XBRL normalization and financial metrics | B | P3.1 |
| P3.5 | SEC MCP server (read-only) | B | P3.1, P3.4 |
| P3.6 | Company profiles — narrow slice (time-boxed) | B | P3.2 |
| P3.7 | Profile export as Markdown and PDF | C | P3.6 |
| **Phase 4 — Portfolio and validation** | | | |
| P4.1 | Hosted public demo | B | P3.3, M5 subset (section 6) |
| P4.2 | Evaluation expansion (four dimensions) | B | P3.2 |
| P4.3 | User feedback round | B | P3.3 |
| **Phase 5 — Agentic research** | | | |
| P5.1 | Native research tools and routing | B | P2.5, P3.4 |
| P5.2 | Quarter comparison as a fixed pipeline | B | P5.1 |
| P5.3 | LangGraph pilot with a three-way comparison | B | P5.2 |
| P5.4 | Earnings analysis skill | B | P5.2 or P5.3 |
| P5.5 | Archive MCP server | C | P1.3, P2.2 |
| **Phase 6 — Extended product** | | | |
| P6.1 | MCP client and Finnhub market data | C | P5.1, scope decision (section 7) |
| P6.2 | Investor-relations gap filling | C | P3.2 |
| P6.3 | Dashboard and watchlist sync | C | P3.4, M2 Steps 3–5 |
| P6.4 | Further skills | C | P5.4 |
| P6.5 | Deep research | C | P5.3 accepted |

A demo video may be recorded locally after Phase 2 with the existing archive. P3.3 replaces it
with the public SEC corpus.

## 5. Acceptance criteria

### Phase 1

**P1.2 Targeted refactoring.** Covers `retrieval.py`, `context_selection.py`,
`answer_validation.py`, `bootstrap.py`, and `research-workflow.tsx`.
- Duplicate snapshot logic (lexical search plus dense qualification) exists once.
- No function in the touched research modules exceeds about 80 lines without a documented reason.
- No `assert` guards a runtime invariant; violations raise typed errors.
- Behavior is unchanged: existing tests pass unmodified, and new characterization tests cover
  the split paths before the split.
- No new production dependency and no new abstraction layer without a second caller.

Documented exceptions to the 80-line guideline (reviewed after P1.3; splitting these
mechanically would hide their ordering or only move argument lists):

| Function | Lines | Reason |
| --- | ---: | --- |
| `retrieval.RetrieveResearchService._retrieve_dual_lane` | 105 | Sequences already named phases, tracing, and the one persistence call. |
| `context_selection.ResearchContextSelector._reserve_page_evidence` | 93 | Fixed order of page-selector reservations that defines the selector version; mostly argument lists. |
| `context_selection.ResearchContextSelector._expand_quarters` | 93 | Not touched by P1.2. Candidate for the quarter-comparison pipeline in P5.2. |
| `answer_validation.GenerateValidatedAnswerService._build_terminal_result` | 90 | Not touched by P1.2. Builds one terminal aggregate; revisit when its records change. |
| `citable_generation.CitableGenerationInputBuilder.build` | 85 | One loop of canonical eligibility checks per source; splitting would separate the check chain. |
| `bootstrap._build_live_query_providers`, `_assemble_api_container`, `build_worker_container` | 96–217 | Composition root: linear wiring without branching business logic. |

**P1.3 Shared context builder.**
- One application service produces the final context (candidates, reranking result, eligible
  chunks, budgets, fallback reasons) for every output mode.
- Answer generation consumes this context without behavior change.
- Tests prove that identical input builds an identical context, that the answer path consumes
  exactly that context, and that the context rejects any generation input that is not an
  ordered, unmodified, budget-consistent projection of its retrieval result.
- Cross-mode equivalence is a deferred integration criterion of P2.1 and P2.2, because the
  other two modes do not exist yet when P1.3 is accepted.

### Phase 2

**P2.1 Prompt export.**
- The exact API prompt contains the messages, system instructions, parameters, and schema that
  the answer call would receive, without credentials or headers.
- The chat-ready prompt contains the question, ordered passages, source identifiers, titles,
  pages, dates, citation rules, and evidence gaps.
- Preview, copy, Markdown and JSON download.
- Export makes **zero** answer-model and evidence-checker calls (tested).
- The display shows source count, estimated input tokens, retrieval costs already incurred, and
  skipped steps. Unknown costs are labeled, never estimated as zero.
- An exported prompt carries no internal verification status.
- Deferred from P1.3 (integration): for identical input, prompt export and answer mode receive
  an identical `ResearchContext` (tested).
- Acceptance record (2026-12-16): all criteria met. The exact request is compared offline with
  the body the OpenAI SDK sends; zero answer and evidence calls, identical context, and the
  absence of verification fields are covered by `test_research_output.py` and
  `test_research_output_routes.py`; preview, copy, and downloads by
  `research-output.test.mjs` and `e2e/research-output-modes.spec.ts`. Splitting
  `stream_research_events` (now 62 lines) removed its 80-line exception.

**P2.2 Sources only.**
- Same pipeline and permissions as answer mode. Rank, text, title, page, period, and origin are
  shown, with a direct link to the source location.
- Period is partially open: no canonical reporting period exists yet, so sources show the
  publication date, labeled "Published" and never as a period. A reporting period follows from
  P3.1 (filing metadata) and P3.4 (XBRL).
- Zero answer-model and evidence-checker calls (tested). The UI labels results as search hits,
  not confirmed evidence.
- Deferred from P1.3 (integration): for identical input, sources only, prompt export, and answer
  mode receive an identical `ResearchContext` (tested).
- Acceptance record (2026-12-16): met except the reporting period, which stays partially open as
  stated above. The source link opens the original version at its PDF page; pasted-text hits
  open the whole original without a range highlight, because a search hit is not a validated
  evidence span.

**P2.3 Transcript source decision.**
- Keep manual uploads. Revisit automatic import during external data integration only if a
  free API offers full transcripts and permits the intended archive use. Until redistribution
  rights are confirmed, the public demo uses filings, releases, and presentations only.

**P2.4 Focus documents plus archive.**
- One to three focus documents plus the rest of the eligible archive in one search; workspace,
  deletion, temporal, and explicit filters stay binding.
- Duplicate chunks merge and keep both origins. Focus and supplementary evidence are labeled.
- The focus/archive slot split is configurable; 5/3 is the starting value.
- Tests cover one to three documents, duplicates, invalid or deleted versions, an empty focus
  list, too many documents, and budget limits.

- Implementation record (2026-12-16). API, focus controls and all three output modes
  implemented. The default split remains five focus and three supplementary passages.
  Docker-backed integration and browser verification remain open.

**P2.5 Chat layout and follow-up questions.**
- Deliver the layout by the end of P2.5. On desktop, fill the viewport with three columns.
  Keep the document list at the far left with a visible New document button above it.
  Place filters at the far right. Each side panel scrolls independently of the center and
  of the other panel, including when a scroll reaches its boundary.
- Center two understated view buttons, Research and Search archive, at the top of the middle
  column. Keep the active view clear. Retain the existing archive search in Search archive.
- In Research, keep the composer anchored to the bottom of the middle column. Place compact
  answer-model and evidence-checker selectors and the send button directly below the input.
  Keep the scrollable area above it focused on the conversation and sources. Preserve access
  to prompt export and sources-only without adding a permanent settings panel to the chat.
- On narrow screens, make documents and filters available in separate dismissible panels.
  Keep the composer reachable with the on-screen keyboard open.
- Browser acceptance test: with long lists and a long conversation, scroll each region to
  both ends. Verify the other regions retain their positions, the view buttons and composer
  stay in place, and the final source can scroll fully into view above the composer.
- Company, period, and subject resolution from earlier turns is visible and editable or
  resettable by the user.
- Conversation history is never evidence; every new statement is cited again.

#### P2.5 local desktop acceptance

**2026-12-17 · Local desktop scope complete at `f196bb4`.** The owner deferred narrow-screen
and on-screen keyboard acceptance. Spelling suggestion improvements remain separate.

| Area | Delivered behavior | Regression coverage |
| --- | --- | --- |
| Desktop | Independent scrolling, fixed view switch and composer, final source visible in a 24-turn thread | [Workspace](../frontend/e2e/research-workspace.spec.ts), [conversations](../frontend/e2e/conversations.spec.ts) |
| Research and archive | Separate search view, document filters, prompt export and sources-only access | [Archive](../frontend/e2e/archive-search.spec.ts), [output modes](../frontend/e2e/research-output-modes.spec.ts) |
| Follow-ups | Inspect and edit the effective question, resolve context problems or turn inheritance off. Reopening or replaying a saved turn reuses its result. | [Conversations](../frontend/e2e/conversations.spec.ts), [API](../backend/tests/unit/test_conversation_routes.py) |
| Evidence | Each new answer needs fresh evidence. Saved citations reopen inline. Unverified statements retain separate warnings. Incognito citations open without saving questions or answers. | [M1 journeys](../frontend/e2e/m1-browser-journey.spec.ts), [retention rules](04-security-and-operations.md#incognito-research) |
| Cost | Turn breakdown and chat estimates include reported follow-up costs and exclude Pinecone. | [Cost tests](../frontend/tests/research-cost.test.mjs) |

The [local workspace](../frontend/src/features/archive/README.md) prefers Luna for generation
and evidence checking, Luna pointwise when enabled, and AI-assisted follow-ups. See
[API defaults and pending quality evaluation](11-m1-contracts.md#current-model-selection).

Local verification covered 4,048 backend and 197 frontend unit tests. The last local
Playwright result reported success. The suite lists 49 tests across seven files.
This record covers deterministic behavior only. Remote CI status and live model quality
are unverified. The [delivery gates](05-delivery-plan.md) remain unchanged.

### Phase 3

**P3.1 SEC EDGAR client and manual filing import.** [Implementation plan](17-sec-edgar-implementation-plan.md)
- Resolve tickers to CIKs and browse submissions for 10-K, 10-Q, 8-K, 20-F and 6-K.
- Select primary documents and individual exhibits, including EX-99.1 and EX-99.2.
- Declared user agent, rate limits, caching, and bounded retries per current SEC fair-access
  rules, verified before live use.
- Imports run through the existing document pipeline; originals keep the filing accession number,
  form type, filing date, and period.
- Prioritize versioned HTML text and exact citations under the
  [SEC text contract](adr/0024-sec-html-isolation.md#block-level-original-verification).
  Preserve physical cells as literal blocks. Financial table interpretation,
  XBRL file processing and image analysis are outside the P3.1 text gate.
  Prove an isolated import, then research and citations, then website acceptance.
- Unit tests use recorded synthetic responses; no live calls in CI.

**P3.1A Shared chunking and processing versions.**
- A.1–3 Measure PDF retrieval first. Generalize the SEC block-to-chunk mapping,
  preserving immutable text, citations and format-specific source coordinates.
- A.4–6 Keep slide and page boundaries, table units, transcript speakers and
  question context. Verify exact citations for PDF, HTML and pasted text.
- A.7–8 Show active and target parser, chunking, embedding (model, dimensions
  and configuration), index, OCR and table versions per document. Filter by
  update status and explain which stages are stale and why.
- A.9 Compare the existing PDF questions, Recall@5/10, MRR, numeric accuracy,
  citations, unsupported claims, latency, vectors and costs before activation.
  The [paired offline replay and one-shot Luna check](../eval/pdf-shared-ranking.md)
  keep the existing Weighted OR and dense RRF strategy for both formats.
  Answer quality remains an activation gate.
- A.10 Preview the shared PDF layout and embedding budget for one active
  version from saved blocks. Keep the active profile and index unchanged.
- A.11 [Confirmed single PDF update](adr/0025-sec-html-chunk-mapping.md#p31a11--offline-pdf-replacement).
  Exercise the complete replacement with simulated providers. Show the embedding
  version, require confirmation and retain the searchable generation through
  indexing and visibility checks. Keep product admission and execution disabled.
- A.12 [Selected PDF batches](adr/0025-sec-html-chunk-mapping.md#p31a12--offline-pdf-batches).
  Preview up to 20 PDFs with per-file and aggregate costs. Confirm the whole
  selection in one transaction and track independent replacement runs.
  Reuse verified chunks for embedding-only changes in a separate vector space.
  Reranker and answer prompt changes require no re-embedding. Exercise writes
  only with simulated providers until A.13.
- A.13 [PDF-only acceptance](../eval/pdf-shared-ranking.md#a13--pdf-only-acceptance).
  Retrieval improved with pasted text held fixed. Replacement, retained
  citations and recovery passed with simulated providers. Keep activation
  blocked after the [A.13.4 replay](../eval/pdf-shared-ranking.md#a134-paired-replay).
  Both layouts passed 2A34 and 2A54. The [A.13.5 offline diagnostic](../eval/pdf-shared-ranking.md#a135-offline-diagnostic)
  and [A.13.6 loss analysis](../eval/pdf-shared-ranking.md#a136-page-recall-and-reranker-stability)
  distinguish a missing page in retrieval from changed grades on identical
  passages. The [A.13.7 stability trial](../eval/pdf-shared-ranking.md#a137-luna-pointwise-stability)
  found cutoff changes on 8 of 154 candidate positions over five identical
  repeats. The earlier zero for 1A57 did not recur. Keep minimum grade 1.
  The [A.13.8 offline comparison](../eval/pdf-shared-ranking.md#a138-report-scoped-retrieval)
  gained one replacement target in the top ten. A separate distinction between
  earnings calls and follow-up calls recovered 2A70 at fusion rank 11.
  [A.13.9](../eval/pdf-shared-ranking.md#a139-earnings-call-selection-and-citation-checks)
  resolved two additional requests across 176 questions. Both layouts
  cited the target on page 19 of 2A70 after Luna ranked it first. Only
  1A80 independently changed resolution. Keep the existing search
  profile active pending broader validation.
  [A.13.10](../eval/pdf-shared-ranking.md#a1310-cash-flow-chart-review)
  verified both 2A29 proposals against the original chart and releases.
  Both layouts missed the Q1 release and left the Q2 prose uncited.
  Track the rejected replacement answer separately from factual accuracy.
  [A.13.11](../eval/pdf-shared-ranking.md#a1311-reported-and-adjusted-margins)
  confirmed that the existing answer cited adjusted margins for a reported
  comparison. The replacement cited all four requested release passages.
  [A.13.12 decision](../eval/pdf-shared-ranking.md#a1312-pdf-rollout-decision)
  keeps the existing PDF profile active. The candidate improved retrieval
  and correctly answered 1A97 but lost delivered answers on 2A29 and 2A70.
  Both layouts delivered the requested core figures on 10 of 11 quantitative
  questions. Recheck both losses in one fixed configuration and measure the
  production search path end to end before promotion. Assess question
  fulfillment separately from citation support. Require explicit activation
  and a separate migration budget.
- A.14 Implemented the [report-scoped PDF search experiment](../eval/pdf-shared-ranking.md#a14-report-selection-in-research)
  behind a disabled process option. Reuse the A.13.9 resolution and ranking
  rules for both PDF layouts. Synthetic PostgreSQL checks cover the main
  call, follow-ups, competing titles and eligibility. The rollout stays on hold.
- A.15 Deferred a special ranking preference for quarterly release prose.
  Keep the Marvell 2A29 chart as a regression case for P3.1B and P3.1C.
- A.16 Added an opt-in [question coverage check](13-m1-5-rag-quality-plan.md#batched-statement-support-in-the-local-api)
  to the existing batch support call. It can only restrict a validated answer.
- A.17 Completed the [paired comparison](../eval/pdf-shared-ranking.md#a17-paired-comparison)
  with report selection and question coverage on both sides. The candidate
  improved top-ten recall from 188 to 200 of 231 targets and delivered the
  requested figures on 10 of 11 quantitative questions versus 8 of 11.
- A.18 [Keep the current PDF profile active](../eval/pdf-shared-ranking.md#a18-rollout-decision).
  The candidate lost a complete Meta answer despite retrieving the passage.
  Both layouts rejected the Marvell comparison. Revisit with chart evidence,
  an independent answer sample and end-to-end search measurements before
  requesting activation and a separate migration budget.
- A.19 Prepared the [document embedding cache](adr/0026-document-embedding-cache.md)
  for comparisons and indexing. Reuse identical inputs within one workspace,
  document version and embedding profile. Keep both paths off by default.
  The synthetic tests cover billing, index visibility and document purge.
  No live backfill, migration or activation is part of this block.

**P3.1B Images and OCR for presentations and SEC HTML.**
- B.1 Established the [offline visual reference set](../eval/visual-evidence.md).
  The current parsers expose nine of fifteen answerable value occurrences.
  Six require image processing. One additional case must abstain.
- B.2.1 [Compared PDF rendering](../eval/visual-evidence.md#b21-pdf-rendering).
  All three engines preserved the 34 inspected PDF regions. Carry PDFium
  into B.2.2 for native text placement, with Poppler as a comparator.
- B.2.2 [Compared native text and positions](../eval/visual-evidence.md#b22-native-text-and-positions).
  Retain the current pypdf profile. PDFium with a raised-digit separator
  passed all seven financial controls, but only 18 of 23 native regions
  passed localization. Keep it as a candidate for both tasks.
- B.2.2a [Replayed 176 questions on 124 real PDFs](../eval/visual-evidence.md#b22a-paired-archive-retrieval).
  PDFium improved lexical top-ten recall but lost seven marker matches
  before ranking and left three fewer questions complete under context
  limits. Retain pypdf for native text pending review of the lost passages.
- B.2.2b–f [Reviewed numeric differences and tested hybrid retrieval](../eval/visual-evidence.md#b22f-hybrid-retrieval).
  PDFium found 193 versus 190 targets at ten, but covered all required
  passages for 140 versus 144 questions within the context limits.
  Keep pypdf for native text and PDFium as a rendering candidate.
  Use layout evidence to investigate doubled digits and missing separators.
- B.2.2g–m [Tested PDFium word spacing, hyphens and paragraphs](../eval/visual-evidence.md#b22m-parser-decision).
  The new profile recovered five exact matches and split one across
  blocks. Under the hybrid context limits, it covered 132 complete
  questions versus 144 with pypdf. Retain the current native parser.
  Keep the PDFium geometry rules experimental.
- B.2.2n [Tested PDFium with larger blocks offline](../eval/visual-evidence.md#b22n-pdfium-text-with-larger-blocks).
  At equal block size both parsers performed alike in lexical retrieval.
- B.2.2o [Compared three PDF layouts with hybrid retrieval](../eval/visual-evidence.md#b22o-three-way-hybrid-retrieval).
  Current pypdf retained complete evidence for 144 of 176 questions.
  At 3,000 characters, pypdf retained 142 and PDFium v3 retained 141.
  Keep the current native parser and block boundaries. Continue to
  evaluate PDFium for rendering and positions.
- [ADR-0027](adr/0027-pdfium-as-single-pdf-library.md) makes PDFium the single
  production PDF library. Since 2026-12-31 the code reads new PDFs with it. The rebuild, a
  check with real documents and the [reading of the archive](18-pdfium-activation-plan.md#5-work-blocks) are open.
- [ADR-0028](adr/0028-pdf-page-citation-view.md) proposes marked PDF citations on a
  page image. The renderer and the delivery through worker and Redis are off by
  default. The source viewer shows a marked page if the API delivers one.
- B.2.3 [Started OCR for images in earnings presentations](../eval/visual-evidence.md#b23-ocr-for-images-in-earnings-presentations).
  RapidOCR read 255 of 266 numbers on new pages without a misread value under fixed
  rules. [ADR-0029](adr/0029-ocr-for-images-in-pdfs.md) proposes OCR for search first and
  as labeled evidence later. Reading, storage, job,
  [search](../eval/visual-evidence.md#searching-the-text-of-images) and
  [labeled evidence](adr/0029-ocr-for-images-in-pdfs.md#labeled-evidence) are built and
  inactive. The [container](adr/0029-ocr-for-images-in-pdfs.md#container) is built and passed
  its isolation test. An answer test is open.
- [Finding table rows](../eval/visual-evidence.md#finding-table-rows).
  [ADR-0030](adr/0030-finding-and-citing-pdf-tables.md) adds search words for PDF chunks,
  headings from earlier pages as context, an adapted evidence check and labels for the
  reranking. All four are on by default since 2026-12-31. The paid
  [final check](../eval/visual-evidence.md#final-check-result) showed no loss on text questions, but
  6 of 10 amounts under a wrong earlier heading passed, and 5 of 24
  after a first fix. A fixed rule now stops other column names. 7 of 24
  other headings still pass. The owner accepted this as a known limit.
- B.2.4–B.5 Evaluate remaining local tools. Define shared
  image provenance. Extract PDF images and render pages in isolation.
  For SEC, require same-filing indexed
  assets, controlled downloads and byte/count limits. Skip logos and duplicates.
- B.6–9 Compare OCR with existing text, record quality and versions, and evaluate
  optional visual interpretation of charts and maps separately. Respect private
  upload permissions and provider budgets.
- B.10–12 Require an approved evidence contract before indexing derived text.
  Label OCR and interpretations, preserve original image, page, bounding box and
  method, and verify highlights on presentations and IREN image exhibits.

**P3.1C Shared table extraction and evidence.**
- C.1–5 Evaluate tools and map native HTML (including row and column spans),
  PDF and image tables into one versioned model with physical source anchors.
- C.6–10 Verify multi-level headers, periods, units, currencies, scales, negative
  values and footnotes. Withhold ambiguous associations.
- C.11–14 Evaluate table retrieval, viewer and cell-level citations on real
  reports. Require traceable row, column and period evidence. Structured XBRL
  and Company Facts validation remain in P3.4.

**P3.2 Public sample corpus.** A documented, reproducible list of filings for a small set of
companies, with redistribution confirmed for every document type used.

**P3.3 Demo command and video.**
- One documented command starts the stack and loads the public corpus from a clean environment.
- A video of at most three minutes shows a question, a validated answer, citation navigation,
  prompt export, and sources only.

**P3.4 XBRL normalization.** Evaluate SEC Company Facts first. Full filing-level
XBRL processing is optional where additional detail is needed. Each value
keeps original value, unit, currency, period, filing
accession number, and publication time. Tests cover at least:
- Q4 values derived as fiscal year minus nine months, labeled as derived;
- the same fact reported in several filings (latest filing wins; history kept);
- concept changes for the same metric across years;
- non-calendar fiscal years;
- restatements kept as new versions, never overwrites;
- quarterly versus year-to-date values.
Calculations are deterministic Python, never model output.

**P3.5 SEC MCP server.**
- Read-only tools over the P3.1 and P3.4 services, for example `resolve_company`,
  `get_company_filings`, `get_company_facts`, `get_metric_history`, and `search_filing`.
- Local stdio transport until authentication exists.
- A contract test shows that the MCP and native paths return the same result for the same input.
- Tool outputs are labeled as untrusted data for clients.

**P3.6 Company profiles — narrow slice.**
- Time box set at package start; proposal: three working weeks.
- Categories: products, locations, and customers, extracted from 10-K filings only.
- Anonymized disclosures (for example "Customer A, 12% of revenue") are a distinct fact type and
  are never resolved to a named company without separate evidence.
- Facts are versioned with status, validity period, first observation, last confirmation, and
  evidence links. Extractions stay proposals until reviewed.
- A labeled set and acceptance thresholds are fixed **before** the first measurement: precision
  and recall per category, correct source attribution, detection of contradicting and outdated
  facts, and cost per document.
- If the time box ends before the thresholds are met, results and gaps are recorded, and further
  work is planned again.

### Phase 4

**P4.1 Hosted public demo.** Requires the M5 subset in section 6. Read-only access, rate and
spending limits, public corpus only, restore and rollback tested.

**P4.2 Evaluation expansion.**
- 150–200 reviewed questions from the public SEC corpus, split into development and untouched
  holdout sets before any comparison.
- Four separately reported dimensions: retrieval recall, citation accuracy, answer correctness,
  and abstention accuracy.
- Bootstrap confidence intervals and paired method comparisons.
- An independent human review of a sample of model grades, with the agreement rate reported.
- A small deterministic regression set runs in CI without paid providers.

**P4.3 User feedback.** Three to five external users test the demo. Failures they find become
regression cases after review.

### Phase 5

**P5.1 Native tools and routing.** Typed inputs and outputs, allowed sources per run, time and
cost budgets, defined error states. Each tool is tested on its own.

**P5.2 and P5.3 Quarter comparison.** Three variants answer the same questions with the same
sources:
- **A** standard RAG (one search);
- **B** fixed pipeline (resolve periods, two scoped searches, merge, at most one follow-up search);
- **C** LangGraph with state, conditional follow-up search, checkpoints, and resume.

Before the first run, these are fixed: thresholds for answer quality, completeness, cost,
latency, provider calls, error behavior, and resume. Maintainability is measured with:
- files and lines changed to add one step to the workflow;
- number of steps testable in isolation;
- pass rate of interruption and resume tests, including restart after a paid step and evidence
  deleted mid-run;
- step-level trace coverage.

C is enabled in the product only if it beats B on the fixed criteria. The M9 admission criteria
in the delivery plan still apply to production use.

**P5.4 Earnings analysis skill.** Defines what a skill is technically (input contract, steps,
outputs, tests) using one complete workflow: current filing, earlier guidance, normalized
numbers, deterministic deviations, supporting and contradicting statements, cited report.

**P5.5 Archive MCP server.** Read-only search, evidence retrieval, and profiles over the shared
context builder, under the same transport and labeling rules as P3.5.

### Phase 6

Acceptance criteria are written when a package is scheduled. P6.1 shows market data as its own
source type with provider, timestamp, and data state, and respects plan and redistribution limits.

## 6. Cross-cutting requirements and dependencies

- **M2 lifecycle.** Manual SEC import (P3.1) uses the existing import path. Automatic
  synchronization (P6.3) requires M2 Steps 3–5 (versions, index intent and reconciliation,
  reprocessing). Profile re-verification after version changes in P3.6 must not assume Step 5;
  it records the dependency.
- **M5 subset for P4.1.** Authentication or an isolated read-only demo capability, secret
  storage, HTTPS, spending limits, backup and restore, and rollback. The full M5 scope is not
  required for the hosted demo.
- **Invariants.** Every package keeps workspace boundaries, eligibility checks, evidence
  validation, versioned configurations, and untrusted handling of model and tool output.
- **Verification.** Each package follows the work-block order in `AGENTS.md` (backend, CI,
  frontend, gate) and keeps live provider tests separate and opt-in.

## 7. Open decisions

| Topic | Needed before | Note |
| --- | --- | --- |
| Transcript source and rights | Before any public transcript demo | P2.3 deferred. No dependency for focus documents. |
| Runtime tools for models | P5.1 | `AGENTS.md` currently allows V1 runtime models no web-search or write-capable tools. Read-only archive and SEC tools fit this rule; external MCP tools (P6.1) need an explicit scope change in `01-product-scope.md`. |
| Market data in scope | P6.1 | Scope excludes trading and advice; market data is reference data only. Licensing for the hosted demo must be confirmed. |
| Skills touching advice | P6.4 | Skills such as investment theses or management credibility need a scope review before scheduling. |
| Profile time box | P3.6 start | Proposal: three working weeks. |

## 8. Out of scope for this roadmap

- BM25 and further retrieval experiments (section 2).
- A second, simplified backend or in-process processing mode.
- A universal investor-relations scraper.
- Automatic trading, price prediction, or investment recommendations.
