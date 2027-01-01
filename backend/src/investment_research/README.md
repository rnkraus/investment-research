# Application Package

`investment_research` is the shared modular-monolith package. Entry points assemble dependencies here and invoke typed application boundaries; they do not own business state.

## Contents

| Path                 | Responsibility                                                                                                   |
| -------------------- | ---------------------------------------------------------------------------------------------------------------- |
| `main.py`            | Creates FastAPI, installs transport safeguards and error handlers, attaches the container, and registers routes. |
| `worker.py`          | Creates the Celery worker application and executes validated processing jobs with process-owned resources.       |
| `parser_app.py`      | Hosts the credential-free PDF parser on the private parser network.                                              |
| `ocr_app.py`         | Hosts the credential-free OCR service for page images. Compose starts it only with the profile `image-text`.     |
| `request_image_text.py` | Local command that counts or requests the image text of PDFs already in the archive.                          |
| `assign_sec_categories.py` | Local command that lists or saves automatic categories for SEC documents of earlier imports.        |
| `assign_sec_titles.py` | Local command that lists or saves short titles for SEC documents of earlier imports.                   |
| `bootstrap.py`       | Separate API and worker composition roots that select concrete implementations for application-owned contracts.  |
| `answer_composition.py` | Builds validated answer services for fixtures and provider model pairs using API-owned resources. |
| `settings.py`        | Loads least-privilege process configuration and preserves the existing settings import path.                     |
| `settings_models.py` | Defines immutable settings models, defaults, and validation for each process and provider role.                  |
| `api/`               | HTTP transport models, dependencies, OpenAPI generation, and routes.                                             |
| `infrastructure/`    | Technical database, logging, queue, lexical-search, parsing, and secure local object-storage adapters.           |
| `modules/`           | Business capabilities with explicit ownership and dependency boundaries.                                         |

## Startup flow

```mermaid
flowchart TD
    SETTINGS[ApiSettings] --> MAIN[create_app]
    MAIN --> LIFE[FastAPI lifespan]
    LIFE -->|startup| BOOT[build_api_container]
    BOOT --> ENGINE[SQLAlchemy engine]
    ENGINE --> SESSIONS[Session factory]
    SESSIONS --> CAPTUREUOW[Capture unit-of-work factory]
    SESSIONS --> READUOW[Document read unit-of-work factory]
    SESSIONS --> STATUSUOW[Processing read unit-of-work factory]
    SESSIONS --> RETRIEVALUOW[Research retrieval unit-of-work factory]
    SESSIONS --> ANSWERUOW[Answer validation unit-of-work factory]
    BOOT --> STORAGE[ObjectStorage adapter]
    BOOT --> CELERY[Celery application]
    CELERY --> DISPATCH[CeleryProcessingDispatcher]
    BOOT --> QUERYEMBED[Optional query OpenAIEmbeddingProvider]
    BOOT --> QUERYDENSE[Optional PineconeDenseRetriever]
    BOOT --> GENERATOR[Selected answer generator]
    BOOT --> SUPPORT[Selected statement-support evaluator]
    CAPTUREUOW --> CAPTURE[CaptureDocumentService]
    READUOW --> ORIGINAL[OpenOriginalService]
    STATUSUOW --> STATUS[GetProcessingRunService]
    RETRIEVALUOW --> RETRIEVE[RetrieveResearchService]
    RETRIEVALUOW --> LEXICAL[PostgreSQL LexicalSearch adapter]
    QUERYEMBED --> RETRIEVE
    QUERYDENSE --> RETRIEVE
    ANSWERUOW --> GENERATE[GenerateValidatedAnswerService]
    GENERATOR --> GENERATE
    SUPPORT --> GENERATE
    RETRIEVE --> ANSWERREQUEST[AnswerResearchRequestService]
    GENERATE --> ANSWERREQUEST
    STORAGE --> CAPTURE
    DISPATCH --> CAPTURE
    STORAGE --> ORIGINAL
    BOOT --> STATE[ApiContainer]
    CELERY --> STATE
    DISPATCH --> STATE
    CAPTURE --> STATE
    ORIGINAL --> STATE
    STATUS --> STATE
    ANSWERREQUEST --> STATE
    MAIN --> LIMIT[Request-body limit]
    LIMIT --> ROUTES[HTTP routes]
    MAIN --> ERRORS[Safe error handlers]
    MAIN --> OPENAPI[OpenAPI contract]
    STATE --> ROUTES
    ROUTES --> ERRORS
    LIFE -->|shutdown| CLOSE[Close API providers, Celery, and engine pool]
```

`main.py`, `bootstrap.py`, and `answer_composition.py` form the outer composition layer. Module domain and application files must remain independent of this layer. Application startup must never create or mutate database schemas.

The Celery worker is a second trusted process entry point with its own composition root:

```mermaid
flowchart TD
    SETTINGS[WorkerSettings] --> VALIDATE[Validate M1 indexing configuration]
    VALIDATE --> ENTRY[worker.py]
    ENTRY --> CELERY[Celery application]
    ENTRY --> EXECUTOR[WorkerProcessingJobExecutor]
    CELERY --> TASK[Validated ProcessingJobV1 task]
    TASK --> EXECUTOR
    EXECUTOR -->|lazy per worker child| BOOT[build_worker_container]
    BOOT --> DB[(PostgreSQL resources)]
    BOOT --> STORAGE[ObjectStorage adapter]
    BOOT --> PARSER[HttpDocumentParser]
    BOOT --> EMBED[OpenAIEmbeddingProvider]
    BOOT --> DENSE[PineconeDenseIndexWriter]
    BOOT --> SERVICE[ExecuteProcessingJobService]
    DB --> SERVICE
    STORAGE --> SERVICE
    PARSER --> SERVICE
    EMBED --> SERVICE
    DENSE --> SERVICE
    SERVICE --> TERMINAL[SEARCHABLE, safe retry, or FAILED]
    TERMINAL --> CLOSE[Dispose resources on worker-child shutdown]
```

The queue payload uses the versioned `ProcessingJobV1` contract rather than accepting arbitrary
database or session objects. `WorkerProcessingJobExecutor` creates the worker container only when a
child handles its first task, reuses process-owned resources safely, and disposes them when that
child shuts down.

Both the API and worker register cleanup immediately after acquiring each process-owned resource.
If startup fails, the builder releases acquired resources in reverse order. On success, the
container owns the same cleanup stack, including the S3 client when configured. Repeated calls
to `close()` do not release resources twice.

For the M1 profile, `worker.py` requires either complete indexing-provider settings or the
credential-free test acceptance index, plus the monthly provider budget, before the worker starts
consuming tasks. Container construction repeats this validation as a safeguard for direct callers.
The application service revalidates canonical workspace and run state before it opens the original,
indexes active chunks, or commits derived output.

`settings.py` selects process-specific values and builds the validated models in
`settings_models.py`. Existing callers continue to import both loaders and models from
`investment_research.settings`; the split changes no configuration keys or defaults.

The separate `RerankingProviderSettings` model prepares explicitly admitted Starter-only M1.5
host evaluations. It is not a field on `ApiSettings`, `WorkerSettings`, or `ParserSettings` and
does not change process startup or the normal research profile. Its independently callable,
default-disabled loader is documented in the
[scripts guide](../../scripts/README.md#standalone-m15-reranking-configuration-preparation).

`ApiSettings` and `WorkerSettings` may load the ignored root development file. The API requires an
authenticated Redis broker URL when its container is built; host development may derive it from
`REDIS_PASSWORD` and `REDIS_PORT`. Optional M1 provider groups are role-specific and fail closed when
partially configured: `ApiSettings.query_providers` accepts only query-embedding and Pinecone-query
credentials, `ApiSettings.generation_provider` accepts only the API generation credential, and
`WorkerSettings.indexing_providers` accepts only document-embedding and Pinecone-index credentials.
The two optional API groups must either both be complete or both be absent. A complete API
configuration constructs separate query-embedding, dense-retrieval, answer-generation, and
statement-support clients, then injects them into the M1 retrieval and validated-answer services.
The answer and support clients use the same API-role credential but remain independent clients with
separate prompts, timeouts, token limits, and versioned profiles. When the API groups are absent,
the credential-free lexical and deterministic-fixture regression path remains active. The worker
group is required at M1 worker startup and is wired only to document indexing. All provider
models, dimensions, configuration versions, and limits remain frozen in application-owned code.
`ParserSettings` loads only its allowlisted process variables,
exposes no database, queue, or provider field, and rejects known application credential variables.
`runtime_location=host` restricts bind, database, object-storage, and broker targets to loopback;
`runtime_location=container` permits only the fixed internal Compose service targets required by
the topology.

API requests pass through a server-owned correlation boundary before body limits and route
handling. `RequestLoggingMiddleware` replaces any client-supplied request ID, adds the generated UUID
to the response, and emits one completion or failure event. It matches only registered route
templates and never logs raw paths, query strings, headers, or bodies. `SafeJsonFormatter` emits a
fixed field allowlist; arbitrary messages, values, exception details, and traceback text are
discarded rather than copied into logs. Safe API error envelopes carry the same request ID.

Health reporting has two layers. `/health` reads only already-created FastAPI metadata and proves
that the API process can answer HTTP; it never calls a dependency probe. `/ready` asks the
container-owned `CompositeReadinessProbe` whether every required dependency is usable. Its current
`PostgreSQLReadinessProbe` requires both a successful connection and the exact Alembic head expected
by this application version. `CeleryBrokerReadinessProbe` opens one bounded connection through the
same Celery application used for publication. When the configured provider is S3,
`S3ObjectStorageReadinessProbe` verifies access to the canonical-original bucket through the same
client and credentials used by document storage. The local filesystem mode omits only the S3 probe.
The response exposes only `ready` or `not_ready`; safe structured logs retain broad operational
failure categories without connection details.

Importing `create_app` or exporting OpenAPI does not allocate database resources. The FastAPI
lifespan creates them only when the server starts and releases them during shutdown. Sessions are
still created per unit of work; they are never shared across requests or worker executions.

For document capture, the request-body middleware rejects excessive transport payloads before
multipart parsing. The route then resolves the server-owned workspace and capture service from the
application container. The service validates the PDF and coordinates immutable storage with one
database unit of work; the route only translates the typed result or a known safe error.

For original access, the route supplies only server-resolved workspace scope and path identifiers.
The read service resolves an eligible current original through a short-lived non-committing session,
then verifies the stored bytes against canonical size and checksum before allowing the response to
stream them.

For processing status, the route supplies the server-resolved workspace and one run identifier to
`GetProcessingRunService`. A separate short-lived read session resolves the canonical snapshot; the
API returns only its public state and sanitized failure summary and cannot invoke parsing.

`RetrieveResearchService` retains the credential-free lexical regression path. The provider-backed
path persists the request and resolves the current versions of any explicitly selected documents
in a short transaction. It then embeds the query and retrieves bounded Pinecone identifiers outside
that transaction. A later transaction runs eligible PostgreSQL lexical search, qualifies dense
identifiers against canonical records, selects context, and records the run and its candidates.
Optional reranking also runs outside the canonical selection transaction. The configured
`GenerateValidatedAnswerService` reloads canonical evidence, uses the selected generator and
support evaluator, and persists the terminal result. The credential-free path uses deterministic
fixture adapters.

`AnswerResearchRequestService` composes those services into the complete application use case.
The research HTTP route receives progress, selected context, and the terminal result through that
boundary. It emits validated statements and citations as typed SSE events after validation. The
local M1.5 profile may also send rejected-claim diagnostics in a failure event. Raw generator
tokens are never streamed.

The package follows the boundaries in [`docs/02-system-design.md`](../../../docs/02-system-design.md#4-component-boundaries).
