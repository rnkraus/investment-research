# Investment Research Archive

English · [Deutsch](README.de.md)

Research company reports with answers you can trace to the original page. Import PDFs or
paste text, search your archive, and ask questions across saved sources.

**Local single-user app in active development.**

## Tech stack

| Area | Technologies and role |
| --- | --- |
| Frontend | Next.js, React, TypeScript, and Tailwind CSS for the research workspace and PDF viewer |
| Backend | Python, FastAPI, and Pydantic for request validation and shared API contracts |
| Data and ingestion | PostgreSQL, SQLAlchemy, and Alembic for archive records and migrations. SeaweedFS stores originals. Celery and Redis handle background processing. |
| RAG | PostgreSQL Weighted OR, OpenAI embeddings, Pinecone, and reciprocal rank fusion. GPT-6.2 Sol is the default for answer generation and evidence checking. |
| Observability | OpenTelemetry with optional LangSmith export for request timing and model usage |
| Testing and runtime | pytest, Playwright, and GitHub Actions for automated checks. Docker Compose runs the local stack. |

## Demo: Amazon's Q3 results versus guidance

How did Amazon's reported Q3 2026 net sales and operating income compare with the guidance
it issued in its Q2 earnings release?

![Research tab showing the Amazon question, the all-documents scope, and optional source filters](docs/assets/screenshots/08-amazon-research-question.png)

The app found that net sales of **$201.9 billion** were within guidance and operating income of
**$28.1 billion** was above guidance. Each claim shows its supporting excerpts from page 4 of
the Q2 release and page 1 of the Q3 release, with links to the original PDFs.

![Validated Amazon answer with complete evidence coverage and expanded excerpts from both quarterly releases](docs/assets/screenshots/09-amazon-validated-answer.png)

Opening the net sales citation shows the exact excerpt above page 4 of Amazon's original Q2 PDF.
Both Q3 guidance ranges are visible on the page.

![Original-source view with the exact net sales excerpt and page 4 of Amazon's Q2 PDF, showing both Q3 guidance ranges](docs/assets/screenshots/10-amazon-original-source.png)

## Architecture

```mermaid
flowchart TD
    Q[Question and document scope] --> L[PostgreSQL keyword search]
    Q --> D[OpenAI embeddings and Pinecone vector search]
    L --> F[RRF and targeted follow-up]
    D --> F
    F --> C[Select up to eight eligible chunks]
    C --> G[Draft claims and select source IDs]
    G --> V[Resolve original excerpts and check support in one batch]
    V --> A[Validated answer with original-source citations]
```

Keyword search defaults to Weighted OR. Reciprocal rank fusion (RRF) combines keyword and vector
ranks, and targeted follow-up can recover evidence from a named report, quarter, or nearby
passage. The model selects source IDs. The server resolves their exact passages and checks
eligibility. A separate model call checks support for all proposed claims in one batch. Where
evidence is incomplete or conflicting, the app reports that outcome.

Choose **Focus** beside up to three searchable documents to prioritize them while keeping
the rest of the eligible archive in scope. **Selected documents** restricts the search to
the checked documents. If you combine both, every focus document must be checked.
[How the allocation works](docs/02-system-design.md#focus-documents)

The same search can also end without an answer. **Sources only** lists the ranked passages as
search hits, with page, publication date, and a link to the original. **Export prompt** returns
a chat-ready Markdown prompt and, when available, the exact API request. You can copy or
download either one. Neither mode calls the answer or evidence-check model.
The archive does not verify external answers against the original documents.
[Output modes](docs/02-system-design.md#prompt-export-and-sources-only)

Celery workers handle ingestion. PostgreSQL holds the canonical records, immutable originals
live in S3-compatible storage, and Pinecone is a rebuildable index. The archive can also be
searched directly by keyword, vector similarity, or both, with filters such as company, date,
and document type.

[System design](docs/02-system-design.md) ·
[Retrieval details](backend/src/investment_research/modules/research/README.md#live-source-id-context-expansion) ·
[Transcript processing](backend/src/investment_research/modules/processing/README.md#ownership-and-provenance) ·
[Evidence segmentation case](docs/13-m1-5-rag-quality-plan.md#country-abbreviation-amendment-2026-10-13)

## Evaluation and observability

| Sequence | Test | Key question |
| --- | --- | --- |
| 01 · By Dec 8 | 200 cases | Were answers and abstentions justified? |
| 02 · Dec 14 | 50 new questions | Did search find at least one useful passage? |
| 03 · Dec 14–15 | Gold v1 · 50 more new questions | Did the final context contain all required evidence? |

### 01 · Checking answer quality · through December 8, 2026

![Sol passed 99 of 106 evidence checks on the first attempt. The full review including retests recorded 181 accepted answers and 19 correct abstentions.](eval/figures/answer-quality.svg)

**Why did the checker reject answers?** In one margin comparison, the figures were
correct but the cited rows did not establish the requested GAAP basis. Once the
selector prioritized rows explicitly labeled GAAP, the comparison passed.

The **200 reviewed cases** include 153 end-to-end app runs and 47 live model tests
using saved passages. A full run on a single revision remains open.

<details>
<summary>First attempts by model and test group</summary>

The batches used different questions and review criteria.

| Evaluation stage | First-pass result |
| --- | ---: |
| GPT-5.6 Terra for answers and evidence checks | 8/12 answerable cases met the review criteria. 3/3 expected abstentions. |
| GPT-6.2 Sol for answers, GPT-5.6 Terra for evidence checks | 45/50 accepted answers covering the requested facts |
| Sol for both roles, first live batch | 18/20 validated |
| Sol for both roles, next three live batches | 21/21, 20/20, and 16/20 validated |
| Sol for both roles, 25 additional questions | 24/25 validated |

</details>

One standard hybrid retrieval run searched **131 document versions** across the whole archive
with Luna reranking disabled. The final context covered all originally marked evidence in **82
of 90** answerable cases. With reviewed equivalent passages, coverage reached **90 of 90**.
Both scores describe the same run on a catalog used during tuning.

### 02 · Why we expanded reranking · December 14, 2026

We designed [50 new, deliberately challenging questions](eval/retrieval-challenge-v1.csv)
to stress-test retrieval without a verified answer key. Some questions used
indirect phrasing. Others required comparisons across companies or quarters.
Five asked for details we suspected the archive might lack.

A relevant passage may use different terms or address only part of a complex
question, which can lower its rank. **48 of 155 matches graded useful (31%)
ranked outside the top 20.** For six questions, every useful match fell below
that cutoff. The 31% figure describes this test set. We did not measure how
often this happens with typical user questions.

![48 of 155 useful matches ranked outside the top 20. The earlier reranker missed 45 of them. Luna Pointwise scores the full candidate pool.](eval/figures/challenge-before-after.svg)

Luna Pointwise scores each candidate individually without running another search.
We repeated the same questions without generating answers. A separate model
graded the passages each method selected.

| Questions with at least one … | Hybrid search without Luna | Earlier Luna reranker | Luna Pointwise |
| --- | ---: | ---: | ---: |
| useful passage | 31/50 | 35/50 | **38/50** |
| direct passage supporting part of the question | 17/50 | 22/50 | **26/50** |

A [follow-up source check](eval/retrieval-experiments-2026-12.md#seven-mode-source-check)
found support for 34 of the 38 positive Pointwise cases. We knew the model grades
during that review. It remained unclear which questions the archive could answer.
For the next experiment, Gold v1, we defined the reference evidence in advance.

### 03 · Gold v1 with 50 more new questions · December 14–15, 2026

For Gold v1, we wrote **50 new questions** based on previously reviewed passages.
This set was separate from the 50 questions in Experiment 02.
Of the **38 development questions**, 35 were answerable. Of the **12 holdout questions**,
ten were answerable. The other five probed potential evidence gaps. Gold v1 tested retrieval only.

All seven variants start with **Hybrid Search**. The app runs keyword and
vector searches on the original question and combines the two rankings.

| Method | What changes in retrieval? |
| --- | --- |
| **Query Decomposition (Auto)** | When the app detects multiple search goals, such as demand and supply bottlenecks, the planner can add a separate keyword search for each goal. |
| **Query Decomposition (Always)** | The planner checks every question for possible subquestions, including simple fact lookups. As in Auto, vector search uses only the original question. |
| **Query Expansion** | The planner adds up to two alternative queries. For example, a question about demand might prompt a search for customers renting compute capacity. Each new query runs through both keyword and vector search. |
| **+ Luna** | Luna Pointwise scores individual passages and reorders them by relevance without running another search. |

![Query Expansion + Luna covered 32/35 before review, 35/35 after review and 10/10 on the holdout.](eval/figures/gold-v1-overview.svg)

**Luna delivered the largest gain.** Under the original rules, reranking raised complete coverage from
25 to 30 questions. Additional searches with Luna reached 32. Automatic
decomposition left coverage unchanged both with and without Luna. Calling the
decomposition planner for every question reduced coverage from 25 to 23.

**Follow-up evidence review.** Three development contexts contained equivalent
evidence. Accepting four additional passages raised coverage for additional searches
with Luna from **32/35 to 35/35**. Reviewing the winning method first may favor it.
The middle column shows the revised scores. Holdout scoring stayed fixed.

#### Where did we lose evidence, and what changed?

**For four of the five incomplete holdout cases, search had already found the evidence.**
The passages dropped out when the app selected up to eight passages for the answer model.
The earlier Luna mode supplemented the standard selection only from the top 20 fused
results. The new Pointwise mode scores every unique candidate before the app assembles
the context. In A34, a passage at **rank 33 moved to third place** in the final context.
Pointwise recovered all four cases within the same eight-passage, 24,000-character limit.

**For the fifth question (A07), the evidence was missing from the candidate pool.**
Experimental query expansion added keyword and vector searches that brought the
passage to rank 13 in the combined results. Luna placed it second in the final
context. Query expansion is currently integrated only in the benchmark.

**Separate answer test · 5/5 correct abstentions.** The app reported insufficient
evidence for all five questions as expected. This test used hybrid search with
Luna Pointwise and GPT-6.2 Sol for generation and evidence checking. Query
expansion was off. The five outcomes are excluded from retrieval coverage.

[Experiment history, costs and results](eval/retrieval-experiments-2026-12.md)

### Observability

OpenTelemetry traces show retrieval, generation, and evidence-check duration and model usage.
The optional LangSmith export carries technical telemetry only. Local evaluation reports show
where expected evidence ranked and why individual claims were rejected.

[Retrieval results](eval/second-whole-archive-retrieval-100.md) ·
[Expanded evaluation](eval/expanded-archive-evaluation.md) ·
[Evaluation workflow](eval/README.md) ·
[Batched checker benchmark](docs/13-m1-5-rag-quality-plan.md#batched-statement-support-in-the-local-api)

## Run locally

Follow the development guide to set up Docker Compose, OpenAI and Pinecone credentials, and the
local budget. Use approved public or synthetic documents. Live provider usage may incur charges.
[Setup instructions](docs/development.md#install)

From the repository root:

```shell
docker compose --env-file .env -f compose.yaml -f compose.m1-live.yaml up --build --detach --wait
```

Open <http://127.0.0.1:3000>. Import a demo document, wait for **Searchable**, then ask a question
and open one of its citations.

[Synthetic demo](docs/14-m1-5-portfolio.md#4-safe-owner-run-local-demonstration) ·
[LangSmith setup](docs/development.md#optional-local-langsmith-tracing) ·
[Development and tests](docs/development.md#verify-changes)
