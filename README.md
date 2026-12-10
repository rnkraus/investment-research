# Investment Research Archive

English · [Deutsch](README.de.md)

Research company reports with answers you can trace to the original page. Import PDFs or
paste text, search your archive, and ask questions across saved sources.

**Local single-user app in active development.**

**Tech stack** · Next.js, TypeScript, FastAPI, PostgreSQL, Pinecone, OpenAI, Celery, Redis, Docker Compose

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

One standard hybrid retrieval run searched **131 document versions** across the whole archive
with Luna reranking disabled. The final context covered all originally marked evidence in **82
of 90** answerable cases. With reviewed equivalent passages, coverage reached **90 of 90**.
Both scores describe the same run on a catalog used during tuning. The separate answer and
abstention results combine runs and targeted retests across revisions.

In one retest, the evidence checker rejected a Bloom Energy margin comparison because the
quotes omitted the GAAP basis. After retrieval prioritized explicitly labeled GAAP rows,
the answer cited both requested releases and passed the check.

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
