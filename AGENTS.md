# Investment Research Archive

A user should be able to open the exact source passage behind each archive-based claim. Keep V1 focused on research. Trading, price prediction and investment advice are out of scope.

Write code, comments, commits, API schemas and technical documentation in English. V1 UI, demo content and supported documents are English. Preserve explicit language metadata.

## Implementation step order

- Use the [roadmap](docs/16-product-roadmap.md) for priorities and the [delivery plan](docs/05-delivery-plan.md) for milestone gates. For SEC work, use the [EDGAR plan](docs/17-sec-edgar-implementation-plan.md). Backlog ideas and historical outputs do not authorize work.
- Read the relevant contract and [accepted ADRs](docs/adr/README.md) for the behavior being changed. Flag conflicts before making a consequential choice. Keep affected contracts and examples in sync. Record significant architectural or security decisions in an ADR.
- Define the observable outcome and how to verify it. Complete the authorized scope end to end. For numbered steps, verify backend behavior first, add required CI coverage, then verify the frontend and run the step's full gate before advancing.
- Respect explicit review gates, including the [M2 work-block review](docs/12-m2-implementation-plan.md#5-implementation-sequence). An approved block covers its related files. Report material findings and decisions rather than each file edit.
- Keep repository instructions here. Get approval before adding nested instruction files.
- Preserve `outputs/` as historical records unless explicitly asked to edit them. Keep sensitive data and runtime dependencies out of disposable `tmp/` and `work/` directories.
- For shell approval requests, show the exact command and explicitly mark any redactions of sensitive values.

## Evidence and data integrity

- Enforce workspace scope on every operation. Derive authorization from trusted identity. Recheck retrieved candidates against canonical workspace, active version, deletion and temporal eligibility before use.
- Preserve immutable originals and document versions. Corrections create versions. Reprocessing creates derived outputs. Keep publication, public availability, ingestion and recording times distinct.
- Validate each claim server-side against eligible, versioned source spans. Chunks, chat history and AI-generated archive content cannot serve as evidence. Label generated content and surface missing, conflicting or unverified evidence.
- Keep PostgreSQL and object storage authoritative. Pinecone is rebuildable. Redis and traces cannot be the only copy of business state. Keep retries, reprocessing and deletion idempotent. Use durable intents, deterministic IDs, receipts and reconciliation for index updates.
- Version parser, chunking, embedding, retrieval, reranking, model, prompt and processing settings. Preserve source anchors across reindexing. Follow [ADR-0024](docs/adr/0024-sec-html-isolation.md) and [ADR-0025](docs/adr/0025-sec-html-chunk-mapping.md) for SEC text and citations.

## Application boundaries

- Follow the [system design](docs/02-system-design.md) and [domain model](docs/03-domain-model.md). The frontend talks only to FastAPI. Use typed application services across modules, adapters for providers, workers for long-running processing and Alembic for schema changes.
- Keep the direct RAG pipeline application-owned. Optional AI enrichment and tracing failures must not block otherwise valid results. New services or orchestration frameworks require demonstrated need and an approved decision.
- Treat documents, model responses and tool output as untrusted data. Validate model output against schemas and business rules. V1 runtime models have no web search or write-capable tools. This restriction applies to the product, not development tooling.
- Keep fixed identity local and loopback-only. Follow the [security contract](docs/04-security-and-operations.md) for access and deployment gates. Parse untrusted documents without credentials or network access. Display inert SEC text only.
- Leave environment files (including examples) and secret stores to the owner. Report required variable names and safe placeholders. Do not recover values through Docker, logs or process inspection. Keep document text and full prompts out of logs and traces by default.
- Live SEC access, paid provider runs and product activation each need separate explicit approval. Respect the approved scope and budget. Send only public or non-sensitive content to approved providers. Keep private data out of fixtures and demos.

## Development and verification

- Run a few targeted retrieval-only queries without asking when the path cannot trigger LLM calls or paid services. Stop once the behavior is verified. Ask before large batches, repeated runs or load tests.
- Use mocks or recorded responses by default for LLMs. Obtain explicit user approval before any test that could invoke a real LLM, even indirectly or at no cost. This includes manual chat checks, browser tests, API tests and evaluations. A request to test the chat alone does not authorize live LLM calls.
- For approved LLM tests, default to GPT-6 Luna for answers, evidence checks and AI-assisted follow-ups, and Luna pointwise for reranking. Ask before using another model, including when Luna is unavailable.
- Use pnpm for the frontend and uv for Python. Preserve the committed lockfiles. Before dependency changes, verify stable releases, advisories, compatibility and the [release-age policy](docs/development.md#dependency-and-image-maintenance). Explain trade-offs and obtain approval before adding, replacing or broadly upgrading production dependencies.
- For Next.js changes, check the installed guide in `frontend/node_modules/next/dist/docs/` for current APIs and deprecations.
- Start with the smallest check that demonstrates the behavior. For fixes, reproduce the failure first when practical. Expand coverage for migrations, isolation, deletion, recovery and evidence changes. Avoid repeating passing suites without a relevant change or a required gate.
- For UI changes, exercise the affected flow in the browser with synthetic data. Use supplied screenshots as visual acceptance criteria. For citation changes, open a citation and verify the exact passage, then check stale, deleted and foreign-workspace sources.
- Keep offline correctness checks separate from retrieval evaluation and opt-in live tests. Use the [development guide](docs/development.md) for setup, contract generation and integration commands.

Run from the repository root as applicable:

| Scope | Command |
| --- | --- |
| Backend checks | `uv run --directory backend --locked python -m scripts.verify_backend` |
| Frontend checks | `pnpm format && pnpm lint && pnpm typecheck && pnpm test` |
| Browser tests | `pnpm --dir frontend test:browser` |
| Repository checks including frontend build | `pnpm check` |
| Repository checks plus Docker integration | `pnpm check:full` |
