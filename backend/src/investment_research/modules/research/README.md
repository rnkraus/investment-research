# Research

This module owns immutable research requests, versioned answer lifecycles, and validated answer statements. It orchestrates Search and exposes the application-owned generation boundary; it does not own retrieval candidates, source spans, or validation records.

## Contents

| File                        | Responsibility                                                                            |
| --------------------------- | ----------------------------------------------------------------------------------------- |
| `application.py`            | Connects retrieval and answer validation and preserves existing application imports.      |
| `retrieval.py`              | Runs lexical or dual-lane retrieval and persists qualified candidates.                    |
| `context_selection.py`      | Selects qualified passages and expands context within the active retrieval limits.        |
| `company_search.py`         | Searches the companies named in a question in addition to the archive. Off by default.    |
| `query_planning.py`         | Detects explicit search goals and merges bounded, accounted lexical refinements.           |
| `reranking.py`              | Reserves quota/cost, validates one reranking attempt, and finalizes usage outside retrieval transactions. |
| `answer_validation.py`      | Accounts for generation and support, validates evidence, and saves terminal answers.      |
| `research_context.py`       | Builds the one shared research context that every output mode consumes.                   |
| `research_output.py`        | Builds prompt-export and sources-only outputs without answer or evidence-check calls.     |
| `errors.py`                 | Defines the safe provider failure shared by retrieval and answer generation.              |
| `contracts.py`              | Defines strict retrieval, generation, and validated-answer boundary values.               |
| `citable_unit_contracts.py` | Defines immutable source snapshots, exact range identities, and bounded request catalogs. |
| `citable_units.py`          | Prepares exact source units and resolves selected IDs to unvalidated evidence references. A table row read from an image is always one whole unit. |
| `citable_generation.py`     | Reloads eligible canonical blocks in a short read scope and builds detached generation input. |
| `domain.py`                 | Defines requests, temporal modes, answer states, coverage, statements, and invariants.    |
| `ports.py`                  | Defines repositories, units of work, and the answer-generator contract.                   |
| `persistence.py`            | Maps requests and answers, stages optional turns, and scopes repository access.           |
| `conversations.py`          | Defines conversations, content-free turn states, admission contracts, and title rules.    |
| `conversation_persistence.py` | Maps conversations and turns and implements scoped admission, listing, and renaming.   |
| `conversation_service.py`   | Prepares retry-safe turns, runs and finishes them, and reads, renames, and deletes chats. |
| `conversation_records.py`   | Holds the canonical records behind a turn that the history read port returns.             |
| `conversation_history.py`   | Assembles stored chat history and restorable context without any provider call.          |
| `follow_up_service.py` | Previews scoped follow-ups with workspace company mentions and rechecks them before admission. |
| `follow_up.py`              | Resolves English follow-ups to standalone search questions through narrow rules, or asks for clarification. |
| `follow_up_rewriting.py` | Selects ambiguous references for optional rewriting and defines the [provider boundary](../../infrastructure/generation/README.md#follow-up-proposals). |

## Incognito research

`POST /api/v1/research-requests` accepts `incognito: true` without `conversation`.
Retrieval redacts both durable query representations and retains an accounting anchor.
The answer service performs canonical evidence validation and returns its terminal result
in memory. Only canonical archive spans may be created during this validation.
See the [domain rules](../../../../../docs/03-domain-model.md) for retained metadata.

`POST /api/v1/conversations/incognito/resolve` resolves a client-provided previous search
against the current question without reading saved history. With `ai_assisted: true`,
this endpoint can invoke one accounted rewrite per submission key. The browser sends the
resulting search question to the incognito research endpoint with its current filters.

## Follow-up rewrite validation

A calculation question referring to a definite currency amount in a chat uses the latest
eligible search question, including a stored rewrite. A single known issuer can qualify
the new search without changing document or company filters. Unclear references go to
clarification or the optional rewrite. Explicit company mentions, fresh starts and
standalone research do not inherit an issuer from this rule.

The conversation preview is provider-free. It returns `rewrite_eligible` when the configured
resolver has a candidate. This is not a budget guarantee. On submission to
`POST /api/v1/research-requests`, only `conversation.ai_assisted: true` permits a rewrite.
Omitting the flag preserves the standard rules and existing retry fingerprints. Reuse the
same submission key and mode for a retry. The server checks replay, position and any
preview token before dispatch. A validated proposal proceeds directly to research.
Unavailable or rejected proposals leave the clarification in place and create no turn.

`rewrite_candidate` requires a local ambiguous reference and a restorable prior scope.
Company registration, subject count and local term recognition are not prerequisites.
The latest eligible search and current question may be accompanied by up to three
linked turns from [bounded history](../../../../../docs/03-domain-model.md). Only resolved
answers receive the same context. It is excluded from retrieval and evidence validation.

`AccountedFollowUpRewriter.propose` checks the serialized input limit before reserving
2,000 base input tokens plus a conservative byte allowance for chat context and
512 output tokens at the supplied Luna rates. A stable correlation ID
derives from the workspace and submission key, independent of text or model version.
The [ledger](../operations/README.md) settles reported usage before validation, even for
declined proposals. Missing usage consumes the reservation. Duplicate attempts, budget
denials and provider failures return no proposal.

`validate_rewrite` checks the fresh candidate, length, safety and non-empty changed
output. Luna decides how to phrase the search or whether to request clarification.
There is no semantic comparison of companies, periods, quantities, terms or question
types. Period extraction only supplies metadata. A structurally valid but incorrect
interpretation can reach retrieval. Users can inspect and edit the stored search question.

The returned resolution keeps the original question and the server's filters. The resolver
rechecks workspace access, turn identity, scope and active sources before admission.
Only newly retrieved, validated evidence can support an answer.

## Ownership and traceability

```mermaid
flowchart LR
    RQ[ResearchRequest<br/>exact question and context] --> RR[RetrievalRun<br/>owned by Search]
    RQ --> A[Answer<br/>versioned lifecycle]
    RR --> A
    A --> AS[AnswerStatement<br/>validated archive claim]
    AS --> ES[Evidence links<br/>added by Evidence]
```

An answer references the exact retrieval run that supplied its context. The composite database relationship includes workspace, request, and run identifiers, so a run from another request or workspace cannot be attached accidentally.

Research imports only typed domain contracts from dependencies when application orchestration requires them. It never imports another module's `persistence.py`.

## Temporal request context

```text
CURRENT               → no time cutoff
PUBLIC_KNOWLEDGE      → available_at <= cutoff
PERSONAL_ARCHIVE      → available_at <= cutoff and captured_at <= cutoff
```

The request preserves the user's exact question and explicit document filters. The Search module
separately records the normalized query and effective retrieval-filter snapshot because those are
execution details needed to reproduce a specific run. `RetrieveResearchService` performs the mode
translation once, so Search receives concrete predicates and does not depend on Research enums.

## Retrieval orchestration

```mermaid
flowchart TD
    INPUT[ResearchRetrievalInput] --> USECASE[AnswerResearchRequestService]
    USECASE --> RETRIEVE[RetrieveResearchService]
    RETRIEVE --> REQUEST[ResearchRequest]
    INPUT --> FILTERS[Effective RetrievalFilters]
    FILTERS --> QUERY[LexicalSearchQuery]
    RETRIEVE --> REQUESTTX[Commit immutable ResearchRequest]
    REQUESTTX --> EMBED[Accounted Query EmbeddingProvider]
    EMBED --> DENSE[DenseRetriever]
    DENSE --> PROVIDERHITS[Untrusted dense IDs and scores]
    REQUEST --> UOW[Short ResearchRetrievalUnitOfWork]
    QUERY --> LEXICAL[PostgreSQL LexicalSearch]
    UOW --> LEXICAL
    PROVIDERHITS --> QUALIFY[PostgreSQL DenseCandidateQualifier]
    UOW --> QUALIFY
    LEXICAL --> SELECT[Versioned selector<br/>M1 default or opt-in RRF]
    QUALIFY --> SELECT
    SELECT --> CANDIDATES[All lane RetrievalCandidates]
    CANDIDATES --> RUN[RetrievalRun plus candidates]
    CANDIDATES --> SOURCES[Selected canonical candidate sources]
    UOW -->|one commit or rollback| PG[(PostgreSQL)]
    RUN --> RESULT[ResearchRetrievalResult]
    SOURCES --> RESULT
    RESULT --> GENERATE[GenerateValidatedAnswerService]
    GENERATE --> OUTPUT[ValidatedAnswerResult]
```

The internal retrieval input optionally accepts up to three distinct `focus_document_ids`.
An explicit `document_ids` allowlist remains binding. Before provider work, both retrieval
paths resolve focus IDs against the same workspace, current version, lifecycle, processing
and metadata predicates as lexical search, without matching query terms. Temporal cutoffs
restrict eligibility of the current version; they do not restore superseded versions.
The service rechecks the document/version pairs before saving the run and stores them in
the existing JSON filter snapshot. Empty selections omit this field. Focus selection is
internal until the API work block.

With focus, the full eligible search and a document-restricted search share one query plan
and, for hybrid retrieval, one embedding. Pinecone receives pinned version IDs before top-K.
Identical explicit scopes share the archive lookup. PostgreSQL qualifies each scope separately.
Within each origin, `focus_retrieval.py` alternates focus and supplementary hits starting with
focus, filling gaps from the remaining group up to the existing lane limit. Shared hits use
their focus position. Additional focus hits found only in the archive follow focus results.
This is candidate admission, separate from final context allocation.

For focused runs, `scope_ranks` in the JSON snapshot records ordered qualified chunk IDs per
scope and origin before admission, including displaced hits. It stores no passage text or
scores. The repository extracts this metadata before validating the eligibility filters.
Only admitted candidates receive contiguous per-origin ranks for selection and persistence.

### Focus context selection

For focused requests, `RetrieveResearchService(focus_target=5)` targets five focus passages
per eight slots across all pinned documents together. Values 1–7 scale to the effective
limit with half-up rounding. A single slot prefers focus. The archive remains inclusive,
but a passage from a pinned document
always counts as focus. An unexpected version of that document fails closed.

`focus_selection.py` reserves a pair that fits the character limit when possible, fills
each group's target, then uses remaining capacity in rank order. Membership changes while
the original ranking stays auditable. Page and text expansions are checked again against
the same policy. The lexical-only path caps focused results at eight and 24,000 characters.
RRF and M1 use the active profile limits. BGE uses all validated scores. Pointwise
Luna applies its minimum score before focus allocation, including backfill.
Listwise Luna receives a bounded, balanced pool and retains only IDs the model chose. Its
output can therefore be single-scope. An unavailable Luna selection retains the baseline.

Model preflight still operates on whole canonical sources. With both groups present,
trimming protects the last member of either group until only two sources remain. At three
sources the shorter alternative in the larger group survives, with rank breaking ties.
When only one slot remains, focus wins. Context validation repeats this deterministic
removal sequence to reject displaced sources. Without focus, trimming keeps the original
ranked prefix. No additional generation or checking call is made.

The service creates all identifiers server-side, retains the exact question, and normalizes only
its search form. Without M1 query dependencies it preserves the credential-free lexical regression
path. With those dependencies it first commits the immutable research request in one short
transaction. Each query-embedding attempt then reserves budget, calls the provider outside a
transaction, and finalizes usage and cost before dense retrieval. Only classified transient
provider failures receive one bounded retry, with a separate ledger record per paid attempt.
Exhausted, permanent, or budget failures retain the request for safe correlation but persist no
retrieval run or candidates.

Inside one short transaction the service executes lexical search, reloads dense identifiers through
canonical PostgreSQL state, applies the versioned selector, and persists every admitted lane
candidate. A chunk found in both lanes retains one `LEXICAL` and one `DENSE` audit record, but only
its first selected occurrence becomes a `CanonicalCandidateSource`. Empty lanes remain a valid,
explicit retrieval result and never create invented candidates.

The optional `auto` decomposition mode checks for independently phrased search goals before
calling the existing accounted planner. A simple conjunction and question words inside quoted
text do not trigger planning. The explicit forecast-and-actual pattern uses the local quarterly
follow-up when that retrieval profile supports it. Unclear questions and runtimes without a
planner use the original query. When planning runs, the original query and up to two distinct
lexical refinements share the same filters and candidate budget. Dense retrieval embeds the
original question once. The HTTP contract advertises Automatic when the planner is available.
The existing boolean opt-in continues to call the planner directly. The retrieval span records
only the decomposition mode, route, and added-query count for opt-in decomposition.

M1 remains the normal selector. For the isolated M1.5 experiment, the same dependency bundle can
instead receive `RrfSelectionProfile`; this is internal injection, not a new API or environment
option. Qualified lanes are fused before the unchanged whole-chunk budget is applied. Each lane
record retains its original rank and score plus the chunk's shared `fused_rank`; only the selected
representative receives `selection_rank` and supplies the canonical source ID. Search verifies
fusion ranks before persistence. No provider call, accounting rule, or evidence check is bypassed.
See [Search](../search/README.md#standalone-m15-reciprocal-rank-fusion) for the fixed formula and
comparison boundary.

### Live source-ID context expansion

`RetrieveResearchService` passes qualified lexical and dense hits to `ResearchContextSelector`
with the current workspace, scoped query, and transaction's reader. The selector returns ordered
candidates, fusion ranks, the selector version, and the effective chunk limit. For optional Luna
reranking, the service computes this baseline before the provider call and repeats selection
with a fresh canonical read before saving. A change to either lane or the baseline invalidates
the reranked result.

The normal source-ID runtime uses page-context selection with a maximum of eight
chunks and the configured character ceiling. It ranks complete PDF pages and text documents
by lexical overlap and allocates up to four slots after the leading RRF selections. A dated
question with a named metric can add one passage through a local follow-up search. The follow-up
weights the metric above the date, requires the full requested date in the added passage, and
skips PDF pages already selected. For a question that asks only for a dated observation, new
page-ranked passages must qualify through this follow-up. These stages make no additional
provider calls.

For every question the runtime checks up to two neighbors on either side of the first four
selected text anchors. PostgreSQL reads the same active chunk set under the original workspace,
document, and temporal filters. Explanatory questions retain the existing relevant-pair selection.
Otherwise, a neighbor must introduce uncovered query terms or a question-relevant explanation,
quantity, or location signal. A selected neighbor two positions away can include its intervening
paragraph when both share at least two terms absent from the anchor. At most two added passages
replace trailing selections, and the first four anchors remain protected. These lexical signals
nominate context for generation; statement support is checked independently. The existing lexical and dense ranks
remain auditable; added pages and neighbors are stored as structured selections and pass canonical
source-ID and statement-support validation.

The page expansion policy also checks the immediate neighbors of PDF passages among the first
four selections. A neighbor must be on the same physical page of the active document version.
It can join the context when it contains a quantity and a two-word phrase from the question
that is missing from the selected passages of that version. At most one PDF neighbor can be
added. The first four selections and the context limits are protected. A trailing passage that
contains the only occurrence of a question phrase is protected from replacement as well.

The process-local option `table_headings` is on by default and implements step 2 of
[ADR-0030](../../../../../docs/adr/0030-finding-and-citing-pdf-tables.md). After any Luna reranking,
it adds the chunk with the column labels if the rows of a selected PDF chunk continue a table
from up to two pages before. If a selected chunk holds the labels, it adds the chunk with a later
row whose whole label stands in the question. The part for the row that the question names best comes
first. A question gets at most two such chunks, stored as
structured selections next to their partner. They displace only lower-ranked chunks that belong to no
pair, and none if the question pins documents. The selector version then ends in
`:pdf-table-heading-v4`, before an optional `:pdf-report-v1`.

The setting `INVESTMENT_RESEARCH_COMPANY_SEARCH` is off by default and implements
[ADR-0031](../../../../../docs/adr/0031-search-companies-named-in-the-question.md). It adds up to
40 candidates per lane from the companies named in the question. All archive candidates stay. A
company, author or focus document that the user chose turns it off for that question. The selector
version then ends in `:company-search-v1`.

The process-local option `passage_labels` is on by default and implements step 4 of
[ADR-0030](../../../../../docs/adr/0030-finding-and-citing-pdf-tables.md). The pointwise reranking
then also gets the document title and any table heading carried from an earlier page. The answer
model and the evidence check do not get them. The selector version contains `:luna-labels-v1`.

When the question identifies exactly two reporting quarters and the scoped archive has eligible
reports for both, a local lexical follow-up looks for evidence of the requested metric in each
period. Spelled-out ordinals may share a quarter label, as in “first and third quarters of 2026.”
Explicit company and document scope applies to the follow-up. Otherwise, the company must
resolve unambiguously to reviewed company links. A period must be recognizable from the current
document title, independently of the publication date. By default, the follow-up can add one quantitative
passage per quarter and one expressly requested sequential comparison when the passage links the
change to the selected metric amount. When a question expressly requests releases, including
references to the respective releases of the named quarters, and each
requested quarter has an eligible release identified by its title, the follow-up scans those
releases. It uses the general report scope for mixed source requests or incomplete release
coverage. It preserves the leading four selections and the eight-chunk and character limits.
Ambiguous quarters and exact observation dates retain their existing paths. This follow-up makes
no additional provider calls.

A numeric question with one explicit reporting quarter can use the same follow-up to add one
passage. An explicit company filter or a uniquely resolved company is required. After a name
lookup with no match, a single possessive company name can be tried as an explicit mention.
An expressly requested earnings call limits the follow-up to title-identified calls or transcripts
for that quarter. A descriptive question about how a company described, discussed, explained,
or characterized a topic in a specific quarter's call can retrieve a passage without a number.
Requests that also ask for a quantity still require numeric evidence. The follow-up retains
the existing source eligibility and context limits.

When a single-quarter question asks both what drove profitability and what level it reached,
the follow-up prefers a reported passage that connects the profitability percentage directly
to its stated driver. If no such passage matches, ordinary ranking applies.

For an explicit request for U.S.-dollar revenue and annual growth, passages with both the
requested currency amount and the year-over-year percentage take priority within each quarter.
For explicitly requested reported and adjusted diluted EPS, passages with both absolute values
take priority. Numeric footnotes immediately after an EPS label are allowed, and forecast clauses
do not qualify for either preference. Keyword ranking breaks ties and remains the fallback.

A single-quarter comparison of reported and adjusted gross margins prefers a passage that
contains both reported percentages and distinguishes their accounting bases. A comparison of GAAP
gross margins across quarters prefers explicitly labeled GAAP percentages, including reconciliation
rows, ahead of generic reported margin figures in each period. Forecast clauses do not qualify for
these preferences.

For an explicit comparison of reported net sales and gross margin, the follow-up reserves a
passage for each metric in each requested quarter. Net sales must be paired with a scaled
currency amount, and gross margin with a percentage. Forecasts and adjusted or non-GAAP margins
do not qualify. The metric passages are applied together only when all fit within the existing
context limits while preserving the first four selections. Otherwise, ordinary quarter ranking
applies.

For explicit requests for an annual revenue outlook and actual revenue in a separate reporting
quarter, the same report scan looks for a guidance range in the first report and a revenue row
with the requested quarter header and monetary scale in the second. When both passages qualify
and fit, the selector reserves one passage per request before filling the remaining slots. The
original question and canonical eligibility rules still apply. Other quarter requests use the
general quarter ranking above.

For two explicit clauses of the form “What did [company] report as [metric] in [quarter]?”,
the selector resolves each company independently against reviewed company metadata. An explicit
short name can match a unique word-boundary name prefix if no exact name or ticker matches. It searches
eligible reports for each requested period and can reserve one passage per company when the metric
and a scaled monetary amount occur close together. It favors actual reporting language and skips
local forecast cues. Both passages must fit before either is promoted. Manual company filters
take precedence. This path reuses the eight-chunk and character limits and makes no additional
provider calls.

An explicit quarterly release, call or results video can scope a local follow-up to the
named source period. Forecast questions retain the forecast period in the passage query.
For example, a Q3 outlook in a named Q2 release scopes the report lookup to Q2 and searches
its passages for the Q3 outlook. A comparison of two explicitly named calls requires a
qualifying passage for each source period. When a question asks for both GAAP and adjusted
forecast amounts, a nominated passage must link both amounts to the requested metric.
For a sequential outlook that opens on a PDF
page, the selector can use a qualifying continuation on the next page of the same version.
The usual hybrid retrieval and eligibility filters still apply. The selected passages take
priority within the existing chunk and character limits, with no additional provider calls.
If a reserved passage moves ahead of other fused selections, its context position is recorded
as a structured selection. Its original lexical, dense, and fusion ranks remain available for
evaluation, and the passage appears once in the final context.

For a supported single-quarter question, the selector can reserve one qualifying passage
from the first 20 fused hits if the context lacks one. It verifies the requested company and
reported quarter, and requires evidence for the requested measure or dated capacity milestone.
When the initial company lookup misses a possessive name, the follow-up can retry with the
possessive ending removed against the same candidate documents.
An explicit presentation request requires a presentation title. An existing complete match
stays in place. The original RRF ranks and both context limits continue to apply.

If a financing question asks for maturity and interest terms and the leading chunk identifies
a financing amount, the selector can add one lexical hit from the first 20 fused candidates.
The hit must come from the same document version and contain both a maturity duration and a
numerical interest rate or spread. This reuses the retrieved candidates and keeps the leading
half of the context within the existing limits.

Selection versions end in `v20` for page and company-priority context selection, and `v22` for
Luna reranking. Text-only neighbor selection remains `v2`. Canonical validation and persistence
continue to accept the historical selector versions.

The default listwise Luna reranker starts with the standard context and adds the top 20 fused
candidates, up to 24 unique chunks. If the serialized request exceeds 52,000 UTF-8 bytes, it
removes the lowest-ranked extra candidates until the request fits. The entire standard context
stays available for ranking. If the request still cannot fit, the standard context is used.

With `rerank_with_luna=true` and `luna_strategy="pointwise"`, Luna grades the full
deduplicated fused pool plus standard passages in up to four separately accounted calls
(six for company search). Each group holds up to 20 passages and 52,000 serialized
UTF-8 bytes. Groups are planned before the first call.

The API shares a pool of six workers across requests in one process, so all groups of one
question can run at the same time. Scores are joined in the original group order. The provider
configuration suffix `-parallel6` records this scheduling policy. The
[measurement](../../../../../eval/retrieval-and-reranking.md#simultaneous-grading-calls)
compares it with one and three calls. Every group still requires its own committed budget and
quota reservation. Calls already running can incur costs and finish accounting before fallback.
No partial ranking is used. Replays with ordered observers and evaluation runs with
custom budget hooks keep serial scheduling.

The optional request field `pointwise_min_score` accepts integers
from 0 to 3 only in this mode. The default 1 includes relevant background, 2 requires
at least indirect evidence, and 3 requires direct evidence or a contradiction. Zero
restores the original unfiltered v1 selector. Each positive cutoff has a distinct v2
selector version. The grading prompt and billing configuration stay the same.

Higher scores come first and ties preserve input order. Selection skips passages
that exceed the remaining character budget and respects the chunk limit. When no
graded passage qualifies or fits, the selected context is empty. If scoring is
unavailable, the pool has fewer than two candidates, planning fails or any group
fails, standard selection still applies without a cutoff.

An explicit observation date in the question is preserved in lexical query refinements and
required for added neighbor text. The v9 answer prompt applies date-precision guidance to
such questions and distinguishes observation, publication, and target dates.

### Internally injected accounted reranking

The query dependency bundle can instead receive `RrfRerankingProfile` together with
`AccountedRerankingService`; either without the other is rejected. This internal opt-in is tested,
but bootstrap, API profiles, and evaluator configuration do not enable it yet. M1 and plain RRF
keep their existing behavior.

```mermaid
flowchart LR
    Q[Query embedding and dense retrieval] --> READ[Short canonical lexical and dense read]
    READ --> SNAPSHOT[Detached lane snapshots and bounded RRF input]
    SNAPSHOT --> RESERVE[Commit quota and cost reservation]
    RESERVE --> CALL[One reranking call outside transaction]
    CALL --> CHECK[Validate complete response and finalize usage]
    CHECK --> RECHECK[Short canonical reread]
    RECHECK --> MATCH{Both snapshots unchanged?}
    MATCH -->|yes| SAVE[Atomically save all lane ranks and scores]
    MATCH -->|no| STOP[Abort retrieval persistence; retain paid usage]
    SAVE --> SOURCES[Bounded selected sources; existing evidence checks]
```

Composition must explicitly supply a reviewed provider identity, unit-price policy, positive
input-unit ceiling with zero output units, and server-owned approval scoped to the reviewed
public/synthetic corpus. This approval is not a client flag, authorization proof, or permission
to transmit private archive content. Operations independently denies reranking when the durable
monthly request policy is absent or exhausted; budget protection also applies. Synthetic test
rates are not an approved live price or proof of provider-account allowance.

The reranking call runs once, after the read session closes. It validates correlation, model,
configuration, scores, and context bounds before recording success. Empty eligible input skips
reranking reservations and calls. Failure never silently falls back to RRF or automatically
retries; unknown failed usage retains its reservation through the existing ledger policy.

Before saving the retrieval result, the service rereads both canonical lanes and requires exact
snapshot equality, including membership, order, provenance, text, and raw scores. Any change
aborts without replacing sources or repeating the paid call. A successful provider operation
remains charged even when that later check rejects persistence. All qualified lane records retain
shared fusion ranks and reranking scores; only chosen representatives supply source identities.
Subsequent source-unit preparation, support evaluation, and final evidence rechecks stay unchanged.

`AnswerResearchRequestService` is the route-facing application use case. It passes the committed
retrieval result to the selected `GenerateValidatedAnswerService` and returns only the validated
terminal result. In the provider-backed runtime, answer-generation and statement-support models
are selected independently from the allowlist before retrieval starts. Omitted API selections default to GPT-6.2
Sol. The web client explicitly selects GPT-6 Luna when available. The API also advertises GPT-6.1 Terra and GPT-6 Luna, and accepts GPT-5.6 Luna for legacy
requests. The credential-free runtime accepts the default Sol/Sol IDs and the legacy Terra/Terra
pair but uses the same deterministic service for both. Progress, context, and local rejection
diagnostics are exposed through callbacks; HTTP code delegates retrieval and generation to the
application services.

`RetrieveResearchService` is implemented in `retrieval.py`; `application.py` re-exports the
existing public names so bootstrap and API imports remain stable during this internal split.
`GenerateValidatedAnswerService` and its provider-accounting profiles are implemented in
`answer_validation.py` and re-exported from `application.py` for the same reason.

The same use case owns the public provider-failure policy. Generation and statement-support
adapters retain their distinct internal safe error categories, while the route receives only
`ResearchProviderUnavailableError` with the persisted research-request ID and a bounded
`retriable` decision. Only classified transient failures are retriable; configuration, contract,
and refusal failures are permanent. The policy never performs a hidden retry.

## Standalone M1.5 citable-unit preparation

The source-unit functions and ID-selection adapter are independently tested building blocks,
wired into the opt-in evaluation workflow and API composition. The normal M1 exact-substring
behavior remains the default. The versioned design and remaining comparison/adoption gates are in the
[M1.5 Step 2 contract](../../../../../docs/13-m1-5-rag-quality-plan.md#step-2-contract--citable-units-v1).

`CitableUnitSource` pairs one selected `CanonicalCandidateSource` with its independently loaded
`StructureBlock`. PDF and pasted text require equality with that block. For local SEC
chat the reader verifies the extraction manifest and returns the first block plus ordered
members from the same processing run. [ADR-0025](../../../../../docs/adr/0025-sec-html-chunk-mapping.md)
defines the exact mappings. The caller must qualify every candidate before building the catalog.

`build_citable_unit_catalog` requires the trusted `WorkspaceContext`, research-request UUID, and
those pairs. It preserves the existing 8-source/24,000-code-point budget, splits unchanged block
text under the English v4 heuristic, and retains at most 256 units of at most 800 code points each.
Sentence-ending punctuation and blank paragraphs create boundaries; a single PDF line break does
not, except for the bounded uppercase-heading rule described below. The final periods of standalone
`U.S.` and `U.K.` are not sentence boundaries on their own; other abbreviations can still create
short units. This explicit heuristic is not a claim of perfect
sentence recognition. Overflow is rejected rather than silently dropping evidence.

Each unit has a canonical key identifying its workspace, immutable version, block, exact range,
and policy. UUIDv5 derives a reproducible request-scoped internal ID from that key. Repeated wording
at different offsets gets distinct IDs; the same block found by both lanes is offered once with
the first candidate's provenance. For HTML, the key includes a versioned candidate and member
identity. Unit keys use block-relative coordinates. The transport preserves separators between
blocks as context. Only an exact range inside one member can resolve to a citation.

`resolve_citable_unit_ids` accepts distinct IDs for the current workspace/request up to the
configured per-statement limit (default five, maximum ten) and
returns the existing `UnvalidatedEvidenceReference` values. Text and offsets come from the
server-owned catalog, not a model-authored quote. Selection order is preserved and separated
units are not expanded into an implied combined quote. The catalog validates exact slices,
source order, non-overlap, and preservation of every visible source character. Its source text is
excluded from object representations and validation-error rendering, not from an explicit model
dump; do not log or publish catalogs.

`CitableAnswerGenerationInput` extends the existing bounded generation input with the trusted
workspace context and catalog. `from_catalog` projects its retained sources into the existing
source shape. Validation requires identical request, workspace, ordered provenance, and text;
it does not establish current canonical eligibility. The
[`OpenAICitableUnitAnswerGenerator`](../../infrastructure/generation/README.md#standalone-m15-source-unit-id-adapter)
revalidates this input and assigns short model-facing handles (`u1`, `u2`, and so on) in catalog
order. It restricts model selection to these handles, checks membership and duplicates, then maps
them back to the current catalog's internal UUIDs and calls the resolver. Handles are temporary
labels, not database keys or authorization proof; `u1` can refer to a different unit in a later
request. Exact text, ranges, scope checks, and persisted evidence remain unchanged.

These functions do not call providers, touch repositories, create `EvidenceSpan` records, or replace
the existing support evaluation and final canonical recheck. Catalogs are temporary values, never
new canonical tables or public citation identities. The new tests are automatically discovered by
the existing backend-unit CI gate; PostgreSQL CI also discovers the workflow integration tests.

### Opt-in workflow and evaluation integration

`CitableGenerationInputBuilder` uses a short `CitableSourceUnitOfWork` to reload each selected
candidate and its complete block. It reuses Evidence's workspace, active-version, processing,
configuration, and temporal eligibility rules and compares every selected source identifier,
locator, range, and text with canonical state. Missing, stale, foreign, or mismatched sources fail
closed before generation. Catalog construction and provider preparation happen after the read
session closes.

`GenerateValidatedAnswerService` receives this builder only for the experimental profile. An
empty catalog persists the existing insufficient result without generation or support calls.
The optional `AnswerGenerationPreflight` rejects metadata overflow before accounting starts.
For nonempty input the existing operation ledger, detached support evaluation, final canonical
recheck, atomic answer aggregate, and canonical span reuse remain unchanged.

```mermaid
flowchart LR
    SELECTED[Selected canonical sources] --> READ[Short PostgreSQL source and block read]
    READ --> CATALOG[Detached request-scoped catalog]
    CATALOG --> PREFLIGHT[Free schema and reservation check]
    PREFLIGHT --> ACCOUNT[Reserve generation budget]
    ACCOUNT --> MODEL[Model selects unit IDs]
    MODEL --> REFERENCES[Server resolves exact ranges]
    REFERENCES --> SUPPORT[Support check outside transaction]
    SUPPORT --> FINAL[Canonical recheck and atomic persistence]
    FINAL --> VIEW[Existing PDF or text citation reader]
```

The evaluation CLI independently selects `--answer-policy m1` (default) or
`--answer-policy citable_units`; `--retrieval-policy` independently selects M1 or RRF.
The recorded prompt version identifies the frozen answer/unit policy and resolves to a distinct
model-specific generation profile. Separately, API-owned `research_profile=m1-5-citable-units`
selects the existing RRF selector, source-unit generator, canonical document-prefix reader, and
contextual support evaluator. `bootstrap.py` owns the provider clients and passes them to
`answer_composition.py`, which builds one service for each generation and support model pair.
All pairs share the monthly budget executor and retain model-specific pricing and configuration
versions. The default service is the entry for the default model in both roles.
The provider-backed local runtime defaults to M1.5; M1 remains explicitly available for comparison
and the credential-free adapters retain it. No public request field or browser
policy switch is added; the source viewer still receives canonical evidence-span identities.
The live Compose overlay forwards this non-secret profile only to the API; the
[local run guide](../../../../../docs/development.md#default-m15-source-id-research) gives normal
startup and explicit M1 comparison commands. Local default adoption was owner-approved on
2026-10-12; it does not establish a new quality result or full M1.5 acceptance.
The current source-unit policy is `m1-5-citable-units-en-v4`. It preserves the v2 rule that separates
a short uppercase PDF heading at the start of a range from capitalized mixed-case prose on the
next line. For both PDF and pasted text, it additionally keeps `U.S.`/`U.K.` continuations in one
unit without rewriting characters or offsets. Explicit paragraphs and question/exclamation marks
still split ranges; ambiguous sentence-final country abbreviations may retain a wider exact unit.
For a PDF split leaving fewer than 160 code points, v4 moves the boundary back to
whitespace where possible to keep more context with the final fragment. The
800-code-point limit remains in force. See the
[abbreviation amendment](../../../../../docs/13-m1-5-rag-quality-plan.md#country-abbreviation-amendment-2026-10-13)
for v3 and the original PDF-heading rule in the
[precision amendment](../../../../../docs/13-m1-5-rag-quality-plan.md#pdf-citation-precision-amendment--block-1-2026-10-09).
This changes only temporary selection ranges, not canonical blocks, chunks, or historical evidence.
Quality scoring remains unchanged: a wider exact unit can still fail reviewed containment even
though canonical validation passes. The deterministic revenue regression now selects the exact
reviewed sentence without its heading. Historical v1 live results keep their precision penalty;
integration success is not live quality acceptance.

## Output modes

Answer, prompt export, and sources-only share `BuildResearchContextService`. Prompt export and
sources-only (`PrepareResearchOutputService`) recheck every final source canonically, then return
a `ResearchContextSummary` or a `ResearchPromptExport` without reserving, calling, or recording an
answer or evidence-check operation. Both contain archive text and must never be logged or traced.
[Design and limits](../../../../../docs/02-system-design.md#prompt-export-and-sources-only) ·
[Stream contract](../../../../../docs/11-m1-contracts.md)

## Answer-generation boundary

```mermaid
flowchart LR
    RESULT[ResearchRetrievalResult] --> INPUT[AnswerGenerationInput]
    INPUT --> PORT[AnswerGenerator]
    PORT --> RAW[UnvalidatedGeneratedAnswer]
    PORT -. safe provider failure .-> FAILED[PROVIDER_UNAVAILABLE]
    RAW --> SNAPSHOT[Short canonical source read]
    SNAPSHOT --> SUPPORT[Evidence validation and support evaluation outside transaction]
    SUPPORT -. support-provider failure .-> FAILED
    SUPPORT --> UOW[AnswerValidationUnitOfWork]
    UOW --> VALIDATION[Recheck current canonical evidence]
    VALIDATION -->|accepted answer| STREAMED[STREAMED plus statements and evidence]
    VALIDATION -->|insufficient archive| INSUFFICIENT[INSUFFICIENT without statements]
    VALIDATION -->|mixed support with eligible sources| STREAMED
    VALIDATION -->|ineligible source or no supported claims| REJECTED[REJECTED without generated content]
    STREAMED --> PG[(One PostgreSQL transaction)]
    INSUFFICIENT --> PG
    REJECTED --> PG
    FAILED --> EVENT[One terminal research.failed event]
```

`AnswerGenerationInput` contains the exact question and a bounded, ordered snapshot of the selected
retrieval sources. Each source keeps its retrieval-candidate, chunk, document-version, structure,
media locator, and text identity. A generated evidence reference points to a candidate and an exact
block-relative text range; it is only a proposal until the server reloads and validates canonical
data. For pasted text, the server derives the absolute original range from the canonical structure
block rather than accepting one from the generator.

The generator returns an immutable `AnswerGenerationResult` containing the schema-valid but
intentionally `Unvalidated` proposal plus content-free `ProviderUsage`. The proposal may never be
persisted as an accepted statement or emitted to a client merely because its Pydantic schema parsed
successfully. The `AnswerGenerator` port lets M0.0 use a deterministic fixture adapter and M1 use an
approved model adapter without changing this trust boundary.

For M1, `GenerateValidatedAnswerService` reserves budget in one short transaction, calls the
generator without an open database transaction, and finalizes reported usage and cost in another
short transaction. M0.0 calls its zero-cost deterministic generator directly. The service then
reads the proposed canonical sources in a short transaction and evaluates statement support after
that transaction closes. Its final answer transaction reloads eligible sources and rechecks the
same evidence rules before saving the answer. Previously recorded support decisions are reused
only for the same statement and exact evidence text; sources that became ineligible before the
final recheck cannot become published citations. If only some support judgments fail and the
canonical replay agrees, the validated subset receives PARTIAL coverage. The request callback
reports the original failed judgments for the live warnings. Saved chat answers also retain
support-only warnings in `answers.support_warnings` in the final transaction. The history
reader checks the original passage references before display. Only accepted statements
contribute to rendered answer text and follow-up history. Insufficient output uses an
application-owned message. Other rejections retain only safe rule findings.

An answer-generator failure occurs before the answer unit of work opens. A statement-support
provider call receives its own committed budget reservation and usage finalization while no answer
transaction is open. A provider failure leaves no answer aggregate to roll back. Each statement
produces a separately attributable `STATEMENT_SUPPORT` operation. Neither failure path persists or
emits partial generated content. The already committed research request, retrieval run, and
candidates remain available for later audit and a deliberate new user attempt. The HTTP boundary
exposes only `PROVIDER_UNAVAILABLE`; provider authentication, rate-limit, timeout, refusal, schema,
prompt, and source details remain internal.

## Answer lifecycle

```mermaid
stateDiagram-v2
    [*] --> REQUESTED
    REQUESTED --> RETRIEVING
    RETRIEVING --> GENERATING
    RETRIEVING --> INSUFFICIENT
    GENERATING --> VALIDATING
    GENERATING --> REJECTED
    VALIDATING --> STREAMED
    VALIDATING --> INSUFFICIENT
    VALIDATING --> REJECTED
    REJECTED --> REGENERATED
```

`REGENERATED` closes the rejected attempt; regeneration creates a new answer row with the next version number. Only `STREAMED` and `INSUFFICIENT` contain user-visible rendered text. A streamed answer has `COMPLETE`, `PARTIAL`, or `CONFLICTING` archive coverage. An insufficient answer explicitly uses `INSUFFICIENT` coverage and has no archive-derived statements.

Answer statements represent accepted archive-derived claims, not raw model output. M0.0 persists only the `ARCHIVE_DERIVED` statement type with `VALIDATED` support status. The Evidence module adds the required source links and validation records in the same caller-owned transaction before any statement is emitted.

## Transaction and isolation boundary

```mermaid
flowchart LR
    CTX[Trusted WorkspaceContext] --> REPO[ResearchRepository]
    DATA[Request, answer, or statements] --> REPO
    REPO --> CHECK[Scope, lifecycle,<br/>identity, and order checks]
    CHECK --> SESSION[Caller-owned SQLAlchemy Session]
    SESSION -->|commit all or rollback all| PG[(PostgreSQL)]
```

Every table and relationship carries `workspace_id`. Unknown and inaccessible identifiers produce
the same repository result. Repositories stage changes but never commit; the application service
owns the unit of work across Research and Evidence. For a streamed answer it flushes the staged
answer, statements, and spans before adding their foreign-key dependents. This is an ordering
boundary inside the same transaction, not an early commit, so any later failure still rolls back the
complete aggregate.

Retrieval provider calls occur before the database transaction. The transaction then atomically
persists the request, reproducible run, all qualified lane candidates, and their final selection
ranks. Answer generation also remains outside its later validation transaction.
`AnswerResearchRequestService` composes retrieval and validated generation as one complete use case.
The HTTP route consumes only `ValidatedAnswerResult` and maps it to versioned terminal stream events;
it never receives an `UnvalidatedGeneratedAnswer`. Resolving a citation identifier to an authorized
source location remains a separate Evidence application and HTTP boundary.
