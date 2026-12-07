# M1.5 — Evidence-grounded RAG portfolio guide

**Snapshot:** 2026-11-16. The bounded local M1.5 acceptance dates to 2026-10-14.

Investment Research Archive answers questions over saved PDF and pasted-text documents with
verifiable original-source citations. The application owns retrieval, source selection,
validation, and usage accounting; models propose answers but cannot authorize evidence.
This guide explains the implemented M1.5 path, its measured limits, and an owner-run local demo.
The [M1.5 acceptance record](./13-m1-5-rag-quality-plan.md#local-acceptance-and-m2-handoff-2026-10-14)
is the source of truth for closeout scope and evidence;
the [source review](../fixtures/m1_5/closeout-review.md) records the evaluation evidence.

## 1. Implemented architecture

Ingestion stores immutable originals in S3-compatible storage (SeaweedFS locally) and canonical
document/version/processing records in PostgreSQL. Celery workers parse documents, create
versioned chunks, obtain embeddings, and populate the derived Pinecone index. Redis carries
transient queue state, not the only copy of product records. Research can use eligible saved
documents without another upload.

The default provider-backed local `m1-5-citable-units` API profile follows this bounded research path:

```mermaid
flowchart TD
    Q[Question and server-owned workspace] --> L[PostgreSQL lexical search]
    Q --> E[Query embedding]
    E --> D[Pinecone dense candidates]
    L --> C[Canonical workspace and eligibility checks]
    D --> C
    C --> R[RRF fusion and bounded context selection]
    R --> U[Exact source units with request-local IDs]
    U --> A[Typed answer proposal selecting source IDs]
    A --> S[Server resolves exact original ranges]
    S --> V[Batched statement support and canonical recheck]
    V --> P[Atomic persistence of accepted answer]
    P --> W[Validated statements and citations to website]
    W --> O[Integrity-checked PDF page or text highlight]
```

- Lexical retrieval uses PostgreSQL full-text search (`tsvector`, GIN, `ts_rank_cd`), not BM25.
- Dense retrieval uses OpenAI embeddings and a workspace-specific Pinecone namespace. External
  hits must resolve to eligible canonical chunks; vector scores are not evidence authorization.
- RRF combines rank positions from the two lanes rather than adding incompatible raw scores.
  A chunk found by both lanes is one candidate with two rank contributions.
- The source-ID profile caps context at eight chunks and 24,000 code points. Versioned source
  units carry exact canonical ranges. The model selects request-local handles such as `u1`.
- One support request contains all statements eligible for model review, each with its resolved
  quotes and a checked document prefix limited to company, report, and date attribution. The
  model returns one judgment and reason per statement. The server rechecks canonical state before
  persisting accepted statements and spans together.
- `COMPLETE`, `PARTIAL`, `CONFLICTING`, and `INSUFFICIENT` are application-owned coverage states.
  Raw model prose is not published merely because its JSON parses. Citations resolve to original
  document spans, not mutable chunks or vector IDs.

| Responsibility | Code entry point |
| --- | --- |
| Runtime profile composition | [bootstrap.py](../backend/src/investment_research/bootstrap.py) |
| Lexical retrieval | [search/postgresql.py](../backend/src/investment_research/infrastructure/search/postgresql.py) |
| Rank fusion | [search/fusion.py](../backend/src/investment_research/modules/search/fusion.py) |
| Canonical source-unit preparation | [research/citable_generation.py](../backend/src/investment_research/modules/research/citable_generation.py) |
| Structured source-ID generation | [generation/openai_citable_units.py](../backend/src/investment_research/infrastructure/generation/openai_citable_units.py) |
| Statement-support provider | [evidence/openai.py](../backend/src/investment_research/infrastructure/evidence/openai.py) |
| Answer orchestration and persistence boundary | [research/answer_validation.py](../backend/src/investment_research/modules/research/answer_validation.py) |

The [system design](./02-system-design.md) also contains later target behavior; it must not be
read as a claim that routed queries, conversation, or all lifecycle workflows exist today.

## 2. Profiles and concrete changes from M1

| Aspect | Retained M1 baseline | Current M1.5 default |
| --- | --- | --- |
| Hybrid selection | Alternating lexical/dense hits, deduplicated by chunk | Unweighted RRF with recorded lane contributions |
| Citation selection | Model supplies candidate ID and copied exact substring | Model selects source-unit IDs; server supplies exact original text and ranges |
| Repeated wording | An ambiguous copied substring fails safely | A selected unit identifies a particular canonical occurrence |
| Support attribution | Exact selected quotes | Exact quotes plus a restricted, checked same-document prefix |
| Support calls | One per statement | One batch for eligible statements, with a judgment and reason for each |
| Reranking | None | Optional Luna reranking per request, plus a separate Pinecone BGE experiment |

For example, M1 could reject Luna's proposed quote after the model changed PDF line breaks.
Source-ID selection removes the requirement for the model to reproduce those characters; it
does not guarantee that the selected evidence supports the proposed claim. A repeated EUR 12
million budget sentence likewise needs a selected occurrence, not permission to choose an
arbitrary matching string. Canonical and semantic support validation remain mandatory.

The prompt-v6 focus correction asks for only the question's requested facts while retaining
necessary uncertainty and conflict. In the reviewed rollout answer, the published statement
contains the transformer constraint without the earlier unsolicited supplier forecast. This is
a recorded example, not a controlled causal measurement of the prompt change.

M1.5 is the provider-backed local runtime default. M1 remains selectable for comparison using
the existing data and index. The website displays the reason associated with each rejected
statement. Raw failure logging is a separate local opt-in. Local default adoption was
owner-approved on 2026-10-12, followed by bounded milestone acceptance on 2026-10-14.

In the current workspace, choose the document scope above the question and select individual
documents in the collapsible sidebar. Choose answer and support models under `Model settings`.
The local website and research API default both roles to GPT-6.2 Sol with low reasoning.
GPT-5.6 Terra and GPT-6 Luna are independently selectable for either role. Optional Luna
reranking also uses GPT-6 Luna, with reasoning disabled. The API still accepts the legacy
`gpt-5.6-luna` ID to reproduce older evaluations.
`Research details` shows the selected context. A rejected answer displays failed statements and
their reasons alongside the failure notice.

## 3. Recorded evaluation, not a general accuracy claim

The owner-run observation on 2026-10-09 used the reviewed twelve-case `closeout-v2` catalog:
three fictional CC0 originals, RRF `m1-5-rrf-k60-v1`, source-unit answer prompt v6, Luna/Luna,
no reranker, and the **diagnostic support-reason variant**. The
[case-by-case review](../fixtures/m1_5/closeout-review.md#prompt-v6-live-observation-and-qualitative-source-review--2026-10-09)
retains catalog/report digests, source assessments, and owner approval. Historical reports stay
ignored and unchanged; raw provider output is not a portfolio artifact.

| Measurement | Recorded result |
| --- | --- |
| Execution failures / cleanup | 0/12; VERIFIED |
| Expected coverage state | 12/12 |
| Required factual evidence present | 10/10 answerable cases |
| Exact citation validity | 10/10 checked answers |
| Correct uncited abstention | 2/2 |
| Strict citation target match | 10/12 |
| Median / maximum question latency | 4,895 ms / 10,411 ms |
| Estimated question-phase / total OpenAI cost | USD 0.010788 / USD 0.010813 |
| Conservative retained reservation | USD 0.138298, not an actual charge |

The strict score remains 10/12: three additional genuine company/report/date attribution links
across two answers were outside the frozen factual targets. Do not turn exact quote validity
into a claim of perfect citation precision. The qualitative developer-agent review found no
unsupported material claim among 14 published statements; the owner accepted that review, not
an independent human assessment of every statement. Structured independent-support assessment
in the historical report remains pending.

Earlier small M1-versus-RRF and RRF-versus-reranker comparisons did not establish a quality
benefit justifying default adoption. Their protocols and limitations remain in the
[M1.5 plan](./13-m1-5-rag-quality-plan.md). Catalog v2 corrected one question's unsupported fiscal
period. The twelve-case figures apply to its recorded v6 configuration and synthetic corpus.
Estimated OpenAI costs use repository prices and cover the stated measured operations.

On 2026-11-15, a separate live benchmark compared Luna's individual and batched support checks
on identical synthetic statements and citations. The benchmark isolates the evidence checker.
[Benchmark results](./13-m1-5-rag-quality-plan.md#batched-statement-support-in-the-local-api)

## 4. Safe owner-run local demonstration

Use only the approved synthetic originals listed in the [review guide](../fixtures/m1_5/closeout-review.md#documents-and-scope).
Prerequisites and owner-managed credentials are in the [development guide](./development.md#install).
Use a local workspace containing only approved demo material. Do not clear an existing archive,
inspect secrets, or enable raw diagnostics to prepare a recording. Normal provider charges apply.

From the repository root, start the provider-backed stack with its M1.5 default:

```shell
docker compose --env-file .env -f compose.yaml -f compose.m1-live.yaml up --build --detach --wait
```

Remove an old explicit `INVESTMENT_RESEARCH_RESEARCH_PROFILE=m1` override or change it to
`m1-5-citable-units`. The current profile uses batched support checks and standard RRF by
default. To demonstrate request timings, usage, and evidence-check counts without exporting
document text or prompts, follow the [optional LangSmith setup](./development.md#optional-local-langsmith-tracing).

Open `http://127.0.0.1:3000` and choose the answer and support models explicitly. Record the
model pair and profile with each observation so the result can be interpreted independently
of the earlier evaluation.

1. Import the approved FY2025 PDF if absent and wait for `SEARCHABLE`. Restrict the question to
   selected documents and select only that PDF in the sidebar. Ask “What were Northstar's FY2025
   revenue and year-over-year growth?” Inspect the validated facts and open the citation at
   physical PDF page 2.
2. Paste the approved capacity update if absent and wait for `SEARCHABLE`. Select only that
   document and ask “What is the primary constraint on new customer deployments?” Expect a supported
   transformer-shortage answer; open the exact text highlight.
3. With that document still selected, ask “What is the European pilot budget?” Expect
   `INSUFFICIENT`: a budget in another document must not fill the selected document's gap.
4. For a multi-document example, first import the approved operations note, then select only
   the capacity update and operations note. Ask “What do the reports say is the primary constraint on
   new customer deployments?” Inspect both conflicting claims and their separate original
   citations. Do not resolve the disagreement from general model knowledge.
5. Record profile, model pair, question, coverage, citation-opening result, and any safe error.
   Capture only approved synthetic content; omit keys, private hosts, raw logs, and account pages.

This is a manual demonstration, not a new automated evaluation result or public deployment.
Existing searchable sources do not need re-uploading just to change the research profile.

### Credential-free reproduction checks

From `backend/`, validate the reviewed catalog and preview the standalone evaluation plan
with the individual evidence checker:

```shell
uv run --locked python -m scripts.verify_m1_5_corpus \
  --manifest ../fixtures/m1_5/evaluation-closeout-v2.json --require-reviewed
uv run --locked python -m scripts.verify_m1_5_live_baseline \
  --corpus closeout-v2 --retrieval-policy rrf --answer-policy citable_units \
  --support-policy document_attribution \
  --answer-model gpt-5.6-luna --support-model gpt-5.6-luna --max-spend-usd 0.80
```

These commands make no provider calls. The standalone evaluation uses a different checker
from the current website. Live evaluation requires execution confirmations, credentials, and
a fresh ignored report path. See the [evaluation guide](../fixtures/m1_5/README.md) for that
protocol and [the checker comparison](./development.md#compare-individual-and-batched-evidence-checks)
to preview or run a separate benchmark for the batched checker.

## 5. What this demonstrates, and what remains

A defensible portfolio description is: “Built an application-owned local RAG pipeline with
PostgreSQL lexical and Pinecone dense retrieval, RRF and optional cross-encoder reranking,
structured source-ID generation, canonical citation validation, and batched model-based evidence
checks with per-statement reasons. Added OpenTelemetry tracing with optional LangSmith export and
bounded provider-usage accounting. Recorded a twelve-question synthetic evaluation and a separate
individual-versus-batched evidence-check benchmark.”

The evaluations do not establish representative accuracy or a general improvement from reranking.
LangSmith is available for tracing the local runtime. Fixed local identity,
loopback access, bounded English source-unit heuristics, and public/synthetic-only provider use
remain constraints. Provider outages, limits, and semantic-support errors can still stop a
request safely; source IDs prevent copying mistakes, not every reasoning or retrieval error.

Backend and PostgreSQL checks, frontend checks, owner-reported runtime/build evidence, and the
successful project CI result on `main` are recorded in the
[acceptance record](./13-m1-5-rag-quality-plan.md#local-acceptance-and-m2-handoff-2026-10-14).
The owner confirmed the merged green CI and working website and approved closing the bounded
local milestone. The credential-free runtime gate and general website confirmation do not establish
representative live M1.5 quality or every model-pair result.
Structured independent-review fields in historical reports remain unchanged. The public source
repository is not a publicly hosted or authenticated application.
M2 owns ingestion/lifecycle reliability, M3 archive/discovery and broader corpus measurements,
and remaining M4 work owns routing, conversation, temporal modes, and the full direct-RAG gate.
