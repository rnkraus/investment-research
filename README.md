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

Celery workers handle ingestion. PostgreSQL holds the canonical records, immutable originals
live in S3-compatible storage, and Pinecone is a rebuildable index. The archive can also be
searched directly by keyword, vector similarity, or both, with filters such as company, date,
and document type.

[System design](docs/02-system-design.md) ·
[Retrieval details](backend/src/investment_research/modules/research/README.md#live-source-id-context-expansion) ·
[Transcript processing](backend/src/investment_research/modules/processing/README.md#ownership-and-provenance) ·
[Evidence segmentation case](docs/13-m1-5-rag-quality-plan.md#country-abbreviation-amendment-2026-10-13)

## Evaluation and observability

The answer evaluation covered **200 cases** across two catalogs. These batches show the
progress from the Terra pilot to live runs with Sol.

| Evaluation stage | First-pass result |
| --- | ---: |
| GPT-5.6 Terra for answers and evidence checks | 8/12 answerable cases met the review criteria. 3/3 expected abstentions. |
| GPT-6.2 Sol for answers, GPT-5.6 Terra for evidence checks | 45/50 accepted answers covering the requested facts |
| Sol for both roles, first live batch | 18/20 validated |
| Sol for both roles, next three live batches | 21/21, 20/20, and 16/20 validated |
| Sol for both roles, 25 additional questions | 24/25 validated |

Across the five Sol/Sol live batches, **99 of 106 questions (93.4%)** passed the application's
evidence checks on the first attempt. We investigated failures, addressed the issues, and
retested the affected questions. In the latest reviewed results across revisions and retests,
**200 of 200 cases met their expected outcome**. That includes **181 accepted answers** and
**19 expected abstentions**. The latest outcomes come from 153 end-to-end app executions and
47 live model evaluations using saved retrieval contexts. A full run on a single revision
remains open.

One standard hybrid retrieval run searched **131 document versions** across the whole archive
with Luna reranking disabled. The final context covered all originally marked evidence in **82
of 90** answerable cases. With reviewed equivalent passages, coverage reached **90 of 90**.
Both scores describe the same run on a catalog used during tuning.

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
